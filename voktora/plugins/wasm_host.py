"""
Voktora — plugins.wasm_host (socle, 1.4.0)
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

État : SOCLE. Voir doc/WASM_PLUGINS.md pour ce qui reste (langages sources, permissions plus fines, empaquetage).
"""

from __future__ import annotations

import contextlib
import json
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import bridge, manifest

ABI = "wasm1"
MAX_MESSAGE = 4 * 1024 * 1024
MAX_LOG = 2000
DEFAULTS = manifest.SANDBOX_DEFAULTS
FS_DIRS = manifest.SANDBOX_FS_DIRS                              # nom accordé → nom vu par le module

try:                                                            # moteur facultatif
    import wasmtime as wt
except ImportError:                                             # pragma: no cover — dépend de l'installation
    wt = None


class WasmError(RuntimeError):
    """Chargement ou exécution impossible (message affichable)."""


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


class WasmHost:
    def __init__(self, info: Any, api: Any, wasm_file: Path, sandbox: dict):
        if wt is None:
            raise WasmError("Le moteur WebAssembly (wasmtime) n'est pas installé : `uv sync --group wasm`.")
        self.info, self.limits = info, limits_from(sandbox)
        self._lock = threading.RLock()
        self._depth = 0
        self._timer: threading.Timer | None = None
        self._bridge = bridge.ApiBridge(api, self._callback)
        config = wt.Config()
        config.consume_fuel = True
        config.epoch_interruption = True
        self.engine = wt.Engine(config)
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
        data = Path(getattr(info, "data_dir", None) or (Path(info.path) / ".data"))
        for grant in sandbox.get("fs", []):
            host = data if grant["dir"] == "data" else Path(info.path)
            host.mkdir(parents=True, exist_ok=True)
            config.preopen_dir(str(host), "/" + FS_DIRS[grant["dir"]], fs_mutable=grant["mode"] == "write")
        logs = data / "logs"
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
        self._disarm()                                             # le temps passé dans l'API (fenêtres, E/S) n'est pas compté
        try:
            reply = self._bridge.dispatch(name, args)
        finally:
            self._arm()
        return self._put(caller, reply.encode("utf-8"))

    def _host_log(self, caller: Any, level: int, ptr: int, length: int) -> None:
        with contextlib.suppress(Exception):
            text = self._read(caller, ptr, min(length, MAX_LOG)).decode("utf-8", "replace")
            self.info.note_log("wasm" if level < 3 else "error", text)

    # ── appels vers le module ────────────────────────────────────────────────
    def _arm(self) -> None:
        self._disarm()
        self.store.set_epoch_deadline(1)
        self._timer = threading.Timer(self.limits.timeout_ms / 1000, self.engine.increment_epoch)
        self._timer.daemon = True
        self._timer.start()

    def _disarm(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def request(self, doc: dict) -> Any:
        """Envoie une requête JSON au module et renvoie la réponse décodée. Chaque appel a son carburant et son délai."""
        with self._lock:
            if self._depth:
                raise WasmError("Rappel synchrone vers le plugin non pris en charge pendant l'un de ses propres appels.")
            self._depth += 1
            try:
                self.store.set_fuel(self.limits.fuel)
                self._arm()
                data = json.dumps(doc, default=bridge.json_default).encode("utf-8")
                ptr = self._alloc(self.store, len(data))
                self.memory.write(self.store, data, ptr)
                out_ptr, out_len = _unpack(self._dispatch(self.store, ptr, len(data)))
                reply = self._read(None, out_ptr, out_len) if out_len else b""
                with contextlib.suppress(Exception):
                    self._free(self.store, out_ptr, out_len)
                return json.loads(reply) if reply else None
            except wt.Trap as exc:
                raise WasmError(self._explain(exc)) from exc
            except (ValueError, WasmError):
                raise
            except Exception as exc:                                # noqa: BLE001
                raise WasmError(f"Erreur WebAssembly : {exc}") from exc
            finally:
                self._disarm()
                self._depth -= 1

    @staticmethod
    def _explain(trap: Any) -> str:
        text = str(trap)
        if "fuel" in text:
            return "Le plugin a dépassé son budget de calcul (« fuel »)."
        if "interrupt" in text or "epoch" in text:
            return "Le plugin a dépassé sa durée maximale par appel."
        return f"Le plugin s'est arrêté sur une erreur : {text.splitlines()[0] if text else 'trap'}"

    def _callback(self, fn_id: int):
        def call(*args: Any) -> Any:
            payload = [bridge.context_to_dict(a) if hasattr(a, "project_path") else a for a in args]
            return self.request({"op": "invoke", "id": fn_id, "payload": payload})
        return call

    def close(self) -> None:
        self._disarm()
        with contextlib.suppress(Exception):
            if self._lock.acquire(timeout=1):
                try:
                    self.request({"op": "unload"})
                finally:
                    self._lock.release()


def load(info: Any, api: Any) -> None:
    """Appelé par runtime._load_into pour un plugin « wasm »."""
    parsed = manifest.load(Path(info.path))
    sandbox, errors = manifest.validate_sandbox(parsed.sandbox)
    if errors:
        raise WasmError(errors[0])
    host = WasmHost(info, api, Path(info.path) / parsed.entry, sandbox)
    info.teardown.append(host.close)
    host.request({"op": "load", "abi": ABI, "plugin": {"id": parsed.id, "version": parsed.version}})
