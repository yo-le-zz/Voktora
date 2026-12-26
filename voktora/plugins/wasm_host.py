"""
Voktora — plugins.wasm_host (hôte, ABI « wasm1 »)
Plugins WEBASSEMBLY : `plugin.json` avec `"lang": "wasm"`, `"entry": "plugin.wasm"`. Exécutés dans un BAC À SABLE.

À la différence des plugins Rust natifs (aucune isolation), un module WebAssembly :
  • n'a accès qu'à SA mémoire linéaire (plafonnée) : ni au processus, ni aux fichiers, ni au réseau, ni aux programmes ;
  • ne peut pas dépasser son budget de calcul (« carburant » par appel) ni sa durée (délai par appel) ;
  • ne voit du disque que les dossiers explicitement accordés dans `sandbox.fs` (WASI) : son dossier de données privé
    (`data`, lecture/écriture) et son propre dossier (`assets`, lecture seule) ;
  • agit sur Voktora UNIQUEMENT via `host_call`, qui passe par le même pont que JavaScript et Rust (`plugins.bridge`) :
    chaque appel est donc soumis aux permissions déclarées dans `plugin.json`, comme pour tout autre plugin.

Interface binaire (ABI « wasm1 », JSON dans les deux sens) :
  le module EXPORTE   memory · voktora_alloc(len) -> ptr · voktora_free(ptr, len) · voktora_plugin_dispatch(ptr, len) -> i64
  le module IMPORTE   voktora.host_call(ptr, len) -> i64 · voktora.log(niveau, ptr, len)
  i64 = (pointeur << 32) | longueur ; la mémoire de la réponse appartient à l'appelé : l'appelant la libère par voktora_free.
  Requêtes envoyées au module : {"op": "load"|"invoke"|"unload", ...} ; requêtes du module : {"name": ..., "args": [...]}.

L'appelé devient propriétaire de la mémoire d'une requête reçue (il la libère).
Une réponse {"__plugin_error": "…"} du module signale une exception du plugin. Voir doc/WASM_PLUGINS.md.
"""

from __future__ import annotations

import contextlib
import json
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import bridge, detect, manifest, sandbox_schema, wasm_caps

ABI = "wasm1"
MAX_MESSAGE = 4 * 1024 * 1024
MAX_LOG = 2000
MAX_NESTING = 8
ASK_HANDLER: Callable[[str, str, str], bool] | None = None   # (plugin, genre, texte) -> accord ; posé par l'interface
DEFAULTS = sandbox_schema.SANDBOX_DEFAULTS
FS_DIRS = sandbox_schema.SANDBOX_FS_DIRS                              # nom accordé → nom vu par le module

try:                                                            # moteur facultatif
    import wasmtime as wt
except ImportError:                                             # pragma: no cover — dépend de l'installation
    wt = None


class WasmError(RuntimeError):
    """Chargement ou exécution impossible (message affichable)."""


_WARM: set[str] = set()


def _engine_config() -> Any:
    config = wt.Config()
    config.consume_fuel = True
    config.epoch_interruption = True
    with contextlib.suppress(Exception):                          # cache de compilation de wasmtime (dossier utilisateur)
        config.cache = True
    return config


def is_warm(runtime: str) -> bool:
    return runtime in _WARM


def warm(runtime: str) -> None:
    """Compile un moteur une fois (résultat mis en cache) : appelé hors du fil graphique."""
    from . import wasm_runtimes
    try:
        wt.Module.from_file(wt.Engine(_engine_config()), str(wasm_runtimes.engine_path(runtime)))
    except Exception as exc:                                       # noqa: BLE001
        raise WasmError(f"Moteur « {runtime} » inutilisable : {exc}") from exc
    finally:
        _WARM.add(runtime)                                         # même en échec : le chargement affichera l'erreur


def available() -> bool:
    return wt is not None


@dataclass(frozen=True)
class Limits:
    memory_mb: int = DEFAULTS["memory_mb"]
    fuel: int = DEFAULTS["fuel"]
    timeout_ms: int = DEFAULTS["timeout_ms"]


def limits_from(sandbox: dict) -> Limits:
    return Limits(**{k: v for k, v in sandbox.items() if k in DEFAULTS})


def _pack(ptr: int, length: int) -> int:
    value = (ptr << 32) | length
    return value - (1 << 64) if value >= (1 << 63) else value       # i64 signé


def _unpack(value: int) -> tuple[int, int]:
    value &= 0xFFFFFFFFFFFFFFFF
    return value >> 32, value & 0xFFFFFFFF


# Accès réseau de l'API classique : ils contourneraient la liste d'hôtes du bac à sable.
UNFILTERED_NET = frozenset({"http_get", "http_request", "http_download", "register_shop_source"})


def data_dir_of(info: Any) -> Path:
    """Dossier de données du plugin (hors de son code, pour survivre aux mises à jour)."""
    given = getattr(info, "data_dir", None)
    if given:
        return Path(given)
    from .runtime import plugin_data_dir
    return plugin_data_dir(info.id)


class WasmHost:
    def __init__(self, info: Any, api: Any, wasm_file: Path, sandbox: dict,
                 project_root: Callable[[], Path | None] | None = None, ask: Callable[[str, str], bool] | None = None,
                 runtime_files: list[tuple[Path, str]] | None = None):
        if wt is None:
            raise WasmError("Le moteur WebAssembly (wasmtime) n'est pas installé : `uv sync --group wasm`.")
        self.info, self.limits = info, limits_from(sandbox)
        self._lock = threading.RLock()
        self._depth = 0
        self._ctx: Any = None                                      # contexte wasmtime pendant un appel de l'hôte (rappels imbriqués)
        self._stopped = threading.Event()
        self.logs: deque = deque(maxlen=500)
        self._reactor = self._broken = False
        self.calls = self.traps = self.fuel_last = self.fuel_total = 0
        self.last_error = ""
        plugin_id = getattr(info, "id", "") or "plugin"
        data = data_dir_of(info)
        self._logs_dir = data.parent / "_logs" / plugin_id                # hors du bac à sable (liens symboliques)
        self.broker = wasm_caps.Broker(plugin_id, sandbox, project_root, ask,
                                       data.parent / "_grants" / f"{plugin_id}.json", stopped=self._stopped)
        self._left, self._armed_at = 0.0, 0.0                             # temps de calcul restant pour l'appel
        self._runtime_files = runtime_files or []
        self._timer: threading.Timer | None = None
        self._bridge = bridge.ApiBridge(api, self._callback)
        self.engine = wt.Engine(_engine_config())
        try:
            module = wt.Module.from_file(self.engine, str(wasm_file))
        except Exception as exc:                                    # noqa: BLE001 — wasmtime lève des types variés
            raise WasmError(f"Module WebAssembly invalide : {exc}") from exc
        self._check_imports(module)
        self.store = wt.Store(self.engine)
        self.store.set_limits(memory_size=self.limits.memory_mb << 20, instances=1, memories=1, tables=4,
                              table_elements=100_000)
        self.store.set_wasi(self._wasi(info, sandbox))
        linker = wt.Linker(self.engine)
        linker.define_wasi()
        i32, i64 = wt.ValType.i32(), wt.ValType.i64()
        linker.define_func("voktora", "host_call", wt.FuncType([i32, i32], [i64]), self._host_call, access_caller=True)
        linker.define_func("voktora", "log", wt.FuncType([i32, i32, i32], []), self._host_log, access_caller=True)
        self.store.set_fuel(self.limits.fuel)
        self.store.set_epoch_deadline(1)
        try:
            self.instance = linker.instantiate(self.store, module)
        except Exception as exc:                                    # noqa: BLE001
            raise WasmError(f"Instanciation impossible : {exc}") from exc
        exports = self.instance.exports(self.store)
        for name in ("memory", "voktora_alloc", "voktora_free", "voktora_plugin_dispatch"):
            if exports.get(name) is None:
                raise WasmError(f"Le module doit exporter « {name} » (ABI {ABI}).")
        if (initialize := exports.get("_initialize")) is not None:     # réacteur WASI (moteurs JS et Python)
            self._reactor = True
            self._left = self.limits.timeout_ms / 1000
            self._arm()
            try:
                initialize(self.store)
            except Exception as exc:                                # noqa: BLE001
                raise WasmError(f"Initialisation impossible : {exc}") from exc
            finally:
                self._disarm()
        self.memory = exports["memory"]
        self._alloc, self._free, self._dispatch = (exports["voktora_alloc"], exports["voktora_free"],
                                                   exports["voktora_plugin_dispatch"])

    # ── préparation ──────────────────────────────────────────────────────────
    @staticmethod
    def _check_imports(module: Any) -> None:
        """Refuse tout import hors WASI et `voktora` : un module ne peut pas réclamer autre chose."""
        for imp in module.imports:
            if imp.module not in ("voktora", "wasi_snapshot_preview1"):
                raise WasmError(f"Import non autorisé : {imp.module}.{imp.name}")
            if imp.module == "voktora" and imp.name not in ("host_call", "log"):
                raise WasmError(f"Import non autorisé : voktora.{imp.name}")

    def _wasi(self, info: Any, sandbox: dict) -> Any:
        config = wt.WasiConfig()                                    # rien d'hérité : ni variables, ni arguments, ni stdin
        data = data_dir_of(info) / "files"                          # ni réglages ni accords n'y figurent
        for grant in sandbox.get("fs", []):
            host = data if grant["dir"] == "data" else Path(info.path)
            host.mkdir(parents=True, exist_ok=True)
            config.preopen_dir(str(host), "/" + FS_DIRS[grant["dir"]], fs_mutable=grant["mode"] == "write")
        granted = {"/" + FS_DIRS[g["dir"]] for g in sandbox.get("fs", [])}
        for host_dir, guest in (f for f in self._runtime_files if f[1] not in granted):
            config.preopen_dir(str(host_dir), guest, fs_mutable=False)
        logs = self._logs_dir
        logs.mkdir(parents=True, exist_ok=True)
        for name, attribute in (("stdout.log", "stdout_file"), ("stderr.log", "stderr_file")):
            target = logs / name
            with contextlib.suppress(OSError):
                if target.exists() and target.stat().st_size > 1_000_000:
                    target.unlink()                                   # journal borné : pas de remplissage du disque
            setattr(config, attribute, str(target))
        return config

    # ── mémoire invitée ──────────────────────────────────────────────────────
    def _read(self, caller: Any, ptr: int, length: int) -> bytes:
        if length < 0 or length > MAX_MESSAGE:
            raise WasmError("Message trop grand.")
        memory = caller.get("memory") if caller is not None else self.memory
        return bytes(memory.read(caller or self.store, ptr, ptr + length))

    def _put(self, caller: Any, data: bytes) -> int:
        if len(data) > MAX_MESSAGE:
            raise WasmError("Réponse trop grande.")
        ctx = caller or self.store
        alloc = caller.get("voktora_alloc") if caller is not None else self._alloc
        ptr = alloc(ctx, len(data))
        if not isinstance(ptr, int) or ptr <= 0:
            raise WasmError("Le module n'a pas pu réserver de mémoire.")
        (caller.get("memory") if caller is not None else self.memory).write(ctx, data, ptr)
        return _pack(ptr, len(data))

    # ── fonctions fournies au module ─────────────────────────────────────────
    def _host_call(self, caller: Any, ptr: int, length: int) -> int:
        try:
            request = json.loads(self._read(caller, ptr, length))
            name, args = request["name"], request.get("args", [])
            if not isinstance(name, str) or not isinstance(args, list):
                raise ValueError("requête invalide")
        except (ValueError, KeyError, TypeError, WasmError) as exc:
            return self._put(caller, json.dumps({"__error": f"Appel invalide : {exc}"}).encode())
        outer, self._ctx = self._ctx, caller
        self._disarm()                                             # le temps passé dans l'API (fenêtres, E/S) n'est pas compté
        try:
            if name in wasm_caps.NAMES:
                try:
                    reply = json.dumps(self.broker.dispatch(name, args), default=bridge.json_default)
                except wasm_caps.CapabilityError as exc:
                    reply = json.dumps({"__error": str(exc)})
            else:
                try:
                    self.broker.meter.tick()
                except wasm_caps.CapabilityError as exc:
                    reply = json.dumps({"__error": str(exc)})
                else:
                    if detect.camel_to_snake(name) in UNFILTERED_NET:
                        reply = json.dumps({"__error": f"« {name} » est fermé aux plugins WebAssembly : utilisez "
                                                       "net.fetch (hôtes déclarés dans sandbox.network)."})
                    else:
                        reply = self._bridge.dispatch(name, args)
        finally:
            self._ctx = outer
            self._arm()
        return self._put(caller, reply.encode("utf-8"))

    def _host_log(self, caller: Any, level: int, ptr: int, length: int) -> None:
        with contextlib.suppress(Exception):
            text = self._read(caller, ptr, min(length, MAX_LOG)).decode("utf-8", "replace")
            self.logs.append((time.time(), "info" if level < 3 else "error", text))
            self.info.note_log("wasm" if level < 3 else "error", text)

    # ── appels vers le module ────────────────────────────────────────────────
    def _arm(self) -> None:
        self._disarm()
        if self._stopped.is_set():
            self.store.set_epoch_deadline(0)                       # arrêt demandé pendant un appel à l'hôte
            return
        self.store.set_epoch_deadline(1)
        self._armed_at = time.monotonic()
        self._timer = threading.Timer(max(self._left, 0.001), self.engine.increment_epoch)
        self._timer.daemon = True
        self._timer.start()

    def _disarm(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
            self._left -= time.monotonic() - self._armed_at

    def request(self, doc: dict) -> Any:
        """Envoie une requête JSON au module et renvoie la réponse décodée. Chaque appel a son carburant et son délai.

        Un rappel vers le plugin pendant l'un de ses propres appels (API qui appelle un callback de façon synchrone) est
        exécuté en imbriqué : il partage le carburant et le délai de l'appel englobant (profondeur limitée)."""
        if self._stopped.is_set():
            raise WasmError("Le plugin a été arrêté.")
        if self._broken:                                           # un moteur interrompu en plein calcul est incohérent
            raise WasmError(f"Moteur arrêté après une erreur fatale, rechargez le plugin. {self.last_error}")
        with self._lock:
            nested = self._depth > 0
            if nested and (self._ctx is None or self._depth >= MAX_NESTING):
                raise WasmError("Rappels imbriqués trop profonds.")
            ctx = self._ctx if nested else self.store
            self._depth += 1
            try:
                if not nested:
                    self.store.set_fuel(self.limits.fuel)
                    self._left = self.limits.timeout_ms / 1000
                    self.calls += 1
                data = json.dumps(doc, default=bridge.json_default).encode("utf-8")
                ptr = self._alloc(ctx, len(data))
                self.memory.write(ctx, data, ptr)
                self._arm()                                        # y compris pour un rappel imbriqué
                try:
                    out_ptr, out_len = _unpack(self._dispatch(ctx, ptr, len(data)))
                finally:
                    self._disarm()
                reply = self._read(ctx if nested else None, out_ptr, out_len) if out_len else b""
                with contextlib.suppress(Exception):
                    self._free(ctx, out_ptr, out_len)
                value = json.loads(reply) if reply else None
                if isinstance(value, dict) and set(value) == {"__plugin_error"}:  # exception levée dans le plugin
                    raise WasmError(str(value["__plugin_error"]))
                return value
            except wt.Trap as exc:
                self.traps += 1
                self._broken = self._reactor
                self.last_error = self._explain(exc)
                raise WasmError(self.last_error) from exc
            except (ValueError, WasmError) as exc:
                self.last_error = str(exc)
                raise
            except Exception as exc:                                # noqa: BLE001
                self.last_error = f"Erreur WebAssembly : {exc}"
                raise WasmError(self.last_error) from exc
            finally:
                self._depth -= 1
                if not nested:
                    self._disarm()
                    with contextlib.suppress(Exception):
                        self.fuel_last = self.limits.fuel - self.store.get_fuel()
                        self.fuel_total += self.fuel_last

    # ── supervision (interface) ──────────────────────────────────────────────
    def stats(self) -> dict:
        memory = 0
        with contextlib.suppress(Exception):
            memory = self.memory.data_len(self.store)
        return {"calls": self.calls, "traps": self.traps, "fuel_last": self.fuel_last, "fuel_total": self.fuel_total,
                "fuel_limit": self.limits.fuel, "memory_bytes": memory, "memory_limit": self.limits.memory_mb << 20,
                "timeout_ms": self.limits.timeout_ms, "last_error": self.last_error, "stopped": self._stopped.is_set(),
                **self.broker.meter.snapshot()}

    def stop(self) -> None:
        """Arrêt forcé : l'appel en cours est interrompu (délai d'époque), plus aucun appel n'est accepté."""
        self._stopped.set()
        self._disarm()
        deadline = time.monotonic() + 3
        while self._depth and time.monotonic() < deadline:       # incrémente l'époque tant qu'un appel est en cours
            self.engine.increment_epoch()
            time.sleep(0.02)

    @staticmethod
    def _explain(trap: Any) -> str:
        text = str(trap)
        if "fuel" in text:
            return "Le plugin a dépassé son budget de calcul (« fuel »)."
        if "interrupt" in text or "epoch" in text:
            return "Le plugin a dépassé sa durée maximale par appel."
        if "stack" in text:
            return "Le plugin a épuisé la pile (récursion trop profonde)."
        return f"Le plugin s'est arrêté sur une erreur : {text.splitlines()[0] if text else 'trap'}"

    def _callback(self, fn_id: int):
        def call(*args: Any) -> Any:
            payload = [bridge.context_to_dict(a) if hasattr(a, "project_path") else a for a in args]
            return self.request({"op": "invoke", "id": fn_id, "payload": payload})
        return call

    def close(self) -> None:
        if self._stopped.is_set():
            return
        self._disarm()
        with contextlib.suppress(Exception):
            if self._lock.acquire(timeout=1):
                try:
                    self.request({"op": "unload"})
                finally:
                    self._lock.release()


def _check_signature(info: Any, parsed: Any) -> None:
    import signing
    from core import get_app_config

    from . import wasm_sign
    config = get_app_config()
    market, plugins = (config.get(k) if isinstance(config.get(k), dict) else {} for k in ("marketplace", "plugins"))
    try:
        wasm_sign.check(Path(info.path), parsed.id, parsed.version, signing.trusted_keys(market.get("trusted_keys")),
                        bool(plugins.get("require_signed_wasm")))
    except (signing.SignatureError, OSError) as exc:
        raise WasmError(f"Signature du plugin refusée : {exc}") from exc


def load(info: Any, api: Any) -> None:
    """Appelé par runtime._load_into pour un plugin « wasm »."""
    parsed = manifest.load(Path(info.path))
    sandbox, errors = manifest.validate_sandbox(parsed.sandbox)
    if errors:
        raise WasmError(errors[0])
    def ask(kind: str, text: str) -> bool:
        return bool(ASK_HANDLER(info.id, kind, text)) if ASK_HANDLER else False

    _check_signature(info, parsed)
    wasm_file, runtime_files = Path(info.path) / parsed.entry, []
    if parsed.runtime != "module":
        from . import wasm_runtimes
        wasm_file, runtime_files = wasm_runtimes.prepare(parsed, Path(info.path))
    from .runtime import _current_project  # l'accord « files » vaut permission (pas « projects.read »)
    host = WasmHost(info, api, wasm_file, sandbox, _current_project, ask, runtime_files)
    info.wasm = host
    info.teardown.append(host.close)
    host.request({"op": "load", "abi": ABI, "entry": parsed.entry,
                  "plugin": {"id": parsed.id, "version": parsed.version}})
