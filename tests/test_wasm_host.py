"""Plugins WebAssembly (socle) : ABI, pont d'API soumis aux permissions, limites de calcul / mémoire / durée, droits de fichiers."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest
from plugins import manifest, wasm_host

wasmtime = pytest.importorskip("wasmtime")

PRELUDE = r'''
(module
  (import "voktora" "host_call" (func $host_call (param i32 i32) (result i64)))
  (import "voktora" "log" (func $log (param i32 i32 i32)))
  (memory (export "memory") 4 64)
  (global $heap (mut i32) (i32.const 4096))
  (func (export "voktora_alloc") (param $n i32) (result i32)
    (local $p i32)
    (local.set $p (global.get $heap))
    (global.set $heap (i32.add (global.get $heap) (i32.and (i32.add (local.get $n) (i32.const 7)) (i32.const -8))))
    (local.get $p))
  (func (export "voktora_free") (param i32 i32))
'''


def module(body: str, extra_imports: str = "") -> bytes:
    text = PRELUDE.replace("(memory", extra_imports + "(memory", 1) if extra_imports else PRELUDE
    return wasmtime.wat2wasm(text + body)


ECHO = module(r'''
  (func (export "voktora_plugin_dispatch") (param $p i32) (param $n i32) (result i64)
    (i64.or (i64.shl (i64.extend_i32_u (local.get $p)) (i64.const 32)) (i64.extend_i32_u (local.get $n)))))
''')

CALL = '{"name":"notify","args":["depuis wasm"]}'
CALLS_HOST = module(f'''
  (data (i32.const 16) "{CALL.replace('"', chr(92) + '"')}")
  (func (export "voktora_plugin_dispatch") (param i32 i32) (result i64)
    (call $log (i32.const 1) (i32.const 16) (i32.const 6))
    (call $host_call (i32.const 16) (i32.const {len(CALL)}))))
''')

SPIN = module(r'''
  (func (export "voktora_plugin_dispatch") (param i32 i32) (result i64)
    (loop $forever (br $forever))
    (i64.const 0)))
''')

HUNGRY = module(r'''
  (data (i32.const 16) "{\"grew\":false}")
  (func (export "voktora_plugin_dispatch") (param i32 i32) (result i64)
    ;; demande 20 000 pages (1,2 Go) : doit être refusé par le plafond mémoire, la valeur renvoyée est -1
    (if (i32.eq (memory.grow (i32.const 20000)) (i32.const -1))
      (then (return (i64.or (i64.shl (i64.const 16) (i64.const 32)) (i64.const 14)))))
    (i64.const 0)))
''')

PRESTAT = module(r'''
  (data (i32.const 16) "{\"errno\":\"0\"}")
  (func (export "voktora_plugin_dispatch") (param i32 i32) (result i64)
    ;; fd 3 = premier dossier préouvert ; errno 0 s'il existe, 8 (EBADF) sinon
    (i32.store8 (i32.const 26) (i32.add (i32.const 48) (call $prestat (i32.const 3) (i32.const 100))))
    (i64.or (i64.shl (i64.const 16) (i64.const 32)) (i64.const 13))))
''', '(import "wasi_snapshot_preview1" "fd_prestat_get" (func $prestat (param i32 i32) (result i32)))')

EVIL_IMPORT = wasmtime.wat2wasm('''(module (import "env" "system" (func (param i32) (result i32)))
  (memory (export "memory") 1) (func (export "voktora_alloc") (param i32) (result i32) (i32.const 8))
  (func (export "voktora_free") (param i32 i32)) (func (export "voktora_plugin_dispatch") (param i32 i32) (result i64) (i64.const 0)))''')

NO_EXPORTS = wasmtime.wat2wasm("(module (memory (export \"memory\") 1))")


class FakeInfo:
    def __init__(self, folder: Path):
        self.id, self.path, self.data_dir = "demo", folder, folder / "data"
        self.teardown: list = []
        self.logs: list[tuple[str, str]] = []

    def note_log(self, kind, text):
        self.logs.append((kind, text))


class FakeApi:
    def __init__(self):
        self.notified: list[str] = []

    def notify(self, text):
        self.notified.append(text)
        return "ok"


def host(tmp_path, wasm: bytes, sandbox=None, api=None) -> tuple[wasm_host.WasmHost, FakeInfo, FakeApi]:
    folder = tmp_path / "plugin"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "plugin.wasm").write_bytes(wasm)
    info, api = FakeInfo(folder), api or FakeApi()
    clean, errors = manifest.validate_sandbox(sandbox or {})
    assert not errors, errors
    return wasm_host.WasmHost(info, api, folder / "plugin.wasm", clean), info, api


def test_echo_round_trip_and_repeated_calls(tmp_path):
    h, _, _ = host(tmp_path, ECHO)
    for i in range(200):
        assert h.request({"op": "ping", "n": i, "texte": "é"}) == {"op": "ping", "n": i, "texte": "é"}


def test_module_reaches_voktora_only_through_the_bridge(tmp_path):
    h, info, api = host(tmp_path, CALLS_HOST)
    assert h.request({"op": "x"}) == "ok"
    assert api.notified == ["depuis wasm"] and info.logs and info.logs[0][0] == "wasm"


def test_truncated_request_from_the_module_gets_an_error_not_a_crash(tmp_path):
    cut = module('''
      (data (i32.const 16) "{\\"name\\":\\"noti")
      (func (export "voktora_plugin_dispatch") (param i32 i32) (result i64)
        (call $host_call (i32.const 16) (i32.const 14))))
    ''')
    h, _, api = host(tmp_path, cut)
    reply = h.request({})
    assert "__error" in reply and "Appel invalide" in reply["__error"] and api.notified == []


def test_bridge_blocks_private_and_unknown_methods(tmp_path):
    class Api(FakeApi):
        def _secret(self):
            return "pas ça"

    h, _, _ = host(tmp_path, CALLS_HOST, api=Api())
    reply = h._bridge.dispatch("_secret", [])
    assert "__error" in reply and "pas ça" not in reply
    assert "__error" in h._bridge.dispatch("main_window", [])


def test_infinite_loop_is_stopped_by_fuel(tmp_path):
    h, _, _ = host(tmp_path, SPIN, {"fuel": 5_000_000, "timeout_ms": 30_000})
    started = time.monotonic()
    with pytest.raises(wasm_host.WasmError, match="budget de calcul"):
        h.request({"op": "x"})
    assert time.monotonic() - started < 10


def test_infinite_loop_is_stopped_by_the_time_limit(tmp_path):
    h, _, _ = host(tmp_path, SPIN, {"fuel": 10**12, "timeout_ms": 300})
    started = time.monotonic()
    with pytest.raises(wasm_host.WasmError, match="durée maximale"):
        h.request({"op": "x"})
    assert 0.25 < time.monotonic() - started < 10


def test_host_remains_usable_after_a_trap(tmp_path):
    h, _, _ = host(tmp_path, SPIN, {"fuel": 2_000_000})
    for _ in range(3):
        with pytest.raises(wasm_host.WasmError):
            h.request({"op": "x"})


def test_memory_growth_beyond_the_cap_is_refused(tmp_path):
    h, _, _ = host(tmp_path, HUNGRY, {"memory_mb": 8})
    assert h.request({"op": "x"}) == {"grew": False}


def test_time_spent_in_the_api_is_not_counted(tmp_path):
    class Slow(FakeApi):
        def notify(self, text):
            time.sleep(0.6)                                   # p. ex. une fenêtre de confirmation
            return "lent"

    h, _, _ = host(tmp_path, CALLS_HOST, {"timeout_ms": 300}, api=Slow())
    assert h.request({"op": "x"}) == "lent"


def test_no_filesystem_without_a_grant_and_a_preopen_with_one(tmp_path):
    h, _, _ = host(tmp_path, PRESTAT)
    assert h.request({}) == {"errno": "8"}                    # EBADF : rien de préouvert
    h2, _, _ = host(tmp_path / "b", PRESTAT, {"fs": [{"dir": "data", "mode": "write"}]})
    assert h2.request({}) == {"errno": "0"}


def test_modules_cannot_import_anything_else(tmp_path):
    with pytest.raises(wasm_host.WasmError, match="Import non autorisé"):
        host(tmp_path, EVIL_IMPORT)


def test_module_must_follow_the_abi(tmp_path):
    with pytest.raises(wasm_host.WasmError, match="doit exporter"):
        host(tmp_path, NO_EXPORTS)
    with pytest.raises(wasm_host.WasmError, match="invalide"):
        host(tmp_path / "c", b"ceci n'est pas du wasm")


def test_oversized_reply_is_refused(tmp_path):
    huge = module(r'''
      (func (export "voktora_plugin_dispatch") (param i32 i32) (result i64)
        (i64.or (i64.shl (i64.const 4096) (i64.const 32)) (i64.const 8000000))))
    ''')
    h, _, _ = host(tmp_path, huge)
    with pytest.raises(wasm_host.WasmError, match="trop grand"):
        h.request({})


def test_calls_from_several_threads_are_serialized(tmp_path):
    h, _, _ = host(tmp_path, ECHO)
    results = []

    def work(i):
        for j in range(50):
            results.append(h.request({"i": i, "j": j}) == {"i": i, "j": j})

    threads = [threading.Thread(target=work, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert len(results) == 200 and all(results)


# ── manifeste ────────────────────────────────────────────────────────────────────────────────────────────────────

def base(**extra):
    return {"id": "demo", "name": "Demo", "version": "1.0.0", "author": "moi", "lang": "wasm", "entry": "plugin.wasm",
            "permissions": ["ui"], **extra}


def test_manifest_accepts_wasm_plugins_with_a_sandbox():
    parsed, errors = manifest.validate(base(sandbox={"memory_mb": 32, "fuel": 10_000_000, "timeout_ms": 2000,
                                                     "fs": [{"dir": "data", "mode": "write"}, {"dir": "assets"}]}))
    assert not errors and parsed.lang == "wasm" and parsed.sandbox["fs"][1] == {"dir": "assets", "mode": "read"}
    assert parsed.to_dict()["sandbox"]["memory_mb"] == 32
    default, _ = manifest.validate(base())
    assert default.entry == "plugin.wasm" and "sandbox" not in default.to_dict()


@pytest.mark.parametrize("sandbox", [
    {"memory_mb": 0}, {"memory_mb": 100000}, {"fuel": "beaucoup"}, {"timeout_ms": -1}, {"inconnu": 1},
    {"fs": [{"dir": "project", "mode": "read"}]}, {"fs": [{"dir": "data", "mode": "rw"}]},
    {"fs": [{"dir": "assets", "mode": "write"}]}, {"fs": [{"dir": "data"}, {"dir": "data"}]},
    {"fs": "tout"}, {"fs": [{"dir": "data"}] * 9}, "ouvert", {"memory_mb": True},
])
def test_manifest_rejects_bad_sandboxes(sandbox):
    parsed, errors = manifest.validate(base(sandbox=sandbox))
    assert parsed is None and errors


def test_manifest_wasm_entry_and_sandbox_scope():
    assert manifest.validate(base(entry="../evil.wasm"))[0] is None
    assert manifest.validate(base(entry="main.py"))[0] is None
    other = base()
    other.update({"lang": "python", "entry": "main.py", "sandbox": {"memory_mb": 8}})
    parsed, errors = manifest.validate(other)
    assert parsed is None and any("sandbox" in e for e in errors)


def test_load_through_the_runtime_contract(tmp_path):
    """`load(info, api)` : même contrat que js_host / rust_host (info.teardown, requête « load »)."""
    folder = tmp_path / "plugin"
    folder.mkdir()
    (folder / "plugin.wasm").write_bytes(ECHO)
    (folder / "plugin.json").write_text(json.dumps(base()))
    info = FakeInfo(folder)
    wasm_host.load(info, FakeApi())
    assert len(info.teardown) == 1
    info.teardown[0]()                                       # déchargement sans erreur
