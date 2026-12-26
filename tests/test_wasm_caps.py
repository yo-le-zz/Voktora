"""Courtier des plugins WebAssembly : réseau, fichiers, quotas, accords, rappels imbriqués, arrêt, entrées hostiles."""

from __future__ import annotations

import base64
import json
import os
import random
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from plugins import wasm_caps, wasm_host
from plugins.sandbox_schema import validate_sandbox

Refused = wasm_caps.CapabilityError


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path.startswith("/to/"):                       # redirection vers l'URL donnée
            self.send_response(302)
            self.send_header("Location", self.path[4:])
            self.end_headers()
        elif self.path == "/slow":
            self.send_response(200)
            self.end_headers()
            for _ in range(40):
                self.wfile.write(b"x")
                self.wfile.flush()
                time.sleep(0.1)
        else:
            body = b"A" * 5000 if self.path == "/big" else json.dumps(dict(self.headers)).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)


@pytest.fixture(scope="module")
def server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield httpd.server_address[1]
    httpd.shutdown()


def broker(tmp_path: Path, sandbox: dict, ask=None, root: Path | None = None) -> wasm_caps.Broker:
    clean, errors = validate_sandbox(sandbox)
    assert not errors, errors
    return wasm_caps.Broker("demo", clean, lambda: root, ask, tmp_path / "grants" / "demo.json")


def net(port: int, **extra) -> dict:
    return {"network": {"hosts": [f"127.0.0.1:{port}"], "https_only": False, "allow_private": True, **extra}}


def get(b: wasm_caps.Broker, url: str, **extra) -> dict:
    return b.dispatch("net.fetch", [{"url": url, **extra}])


def test_fetch_allowed_host(tmp_path, server):
    reply = get(broker(tmp_path, net(server)), f"http://127.0.0.1:{server}/")
    assert reply["status"] == 200 and reply["truncated"] is False


@pytest.mark.parametrize("host", ["127.0.0.1", "169.254.169.254", "10.0.0.1", "192.168.1.1", "0.0.0.0", "224.0.0.1",
                                  "[::1]", "[::ffff:127.0.0.1]"])
def test_non_public_addresses_need_allow_private(host):
    with pytest.raises(Refused, match="non publique"):
        wasm_caps._resolve(host.strip("[]"), 80, False)


def test_host_list_port_scheme_method_and_credentials(tmp_path, server):
    b = broker(tmp_path, net(server))
    for url in (f"http://localhost:{server}/", "http://127.0.0.1:1/", f"ftp://127.0.0.1:{server}/",
                f"http://a:b@127.0.0.1:{server}/", "http://127.0.0.1:99999999/"):
        with pytest.raises(Refused):
            get(b, url)
    with pytest.raises(Refused, match="Méthode"):
        get(b, f"http://127.0.0.1:{server}/", method="POST")
    with pytest.raises(Refused, match="https_only"):
        get(broker(tmp_path, net(server, https_only=True)), f"http://127.0.0.1:{server}/")
    assert not wasm_caps.host_matches("*.example.org", "example.org", 443)
    assert not wasm_caps.host_matches("*.example.org", "evilexample.org", 443)
    assert wasm_caps.host_matches("*.example.org", "a.example.org", 443)


def test_rebinding_connects_to_the_validated_address(tmp_path, server, monkeypatch):
    answers = iter([["127.0.0.1"], ["203.0.113.9"]])                # un second DNS répondrait autre chose
    calls = []
    monkeypatch.setattr(wasm_caps, "_resolve", lambda *a: calls.append(a) or next(answers))
    b = broker(tmp_path, {"network": {"hosts": ["rebind.test:" + str(server)], "https_only": False}})
    assert get(b, f"http://rebind.test:{server}/")["status"] == 200
    assert len(calls) == 1


def test_next_validated_address_is_tried(tmp_path, server, monkeypatch):
    monkeypatch.setattr(wasm_caps, "_resolve", lambda *a: ["::1", "127.0.0.1"])   # le serveur n'écoute qu'en IPv4
    b = broker(tmp_path, {"network": {"hosts": [f"two.test:{server}"], "https_only": False}})
    assert get(b, f"http://two.test:{server}/")["status"] == 200


def test_redirect_is_checked_and_drops_secrets(tmp_path, server):
    b = broker(tmp_path, net(server))
    with pytest.raises(Refused, match="Hôte non autorisé"):
        get(b, f"http://127.0.0.1:{server}/to/http://localhost:{server}/")
    both = {"network": {"hosts": [f"127.0.0.1:{server}", f"localhost:{server}"], "https_only": False,
                        "allow_private": True}}
    reply = get(broker(tmp_path, both), f"http://127.0.0.1:{server}/to/http://localhost:{server}/",
                headers={"Authorization": "secret", "X-Keep": "1"})
    seen = {k.lower(): v for k, v in json.loads(base64.b64decode(reply["body_b64"])).items()}
    assert "authorization" not in seen and seen["x-keep"] == "1"


def test_response_size_and_total_deadline(tmp_path, server):
    small = broker(tmp_path, {**net(server), "quotas": {"response_bytes": 1024}})
    reply = get(small, f"http://127.0.0.1:{server}/big")
    assert reply["truncated"] and len(base64.b64decode(reply["body_b64"])) == 1024
    started = time.monotonic()
    with pytest.raises(Refused, match="délai"):
        get(broker(tmp_path, net(server)), f"http://127.0.0.1:{server}/slow", timeout=1)
    assert time.monotonic() - started < 3


def test_quotas(tmp_path, server):
    b = broker(tmp_path, {**net(server), "quotas": {"calls_per_second": 2}})
    b.dispatch("permissions.list", [])
    b.dispatch("permissions.list", [])
    with pytest.raises(Refused, match="appels par seconde"):
        b.dispatch("permissions.list", [])
    b = broker(tmp_path, {**net(server), "quotas": {"net_requests": 1}})
    get(b, f"http://127.0.0.1:{server}/")
    with pytest.raises(Refused, match="net_requests"):
        get(b, f"http://127.0.0.1:{server}/")


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "project"
    (root / "src").mkdir(parents=True)
    (root / ".git").mkdir()
    (root / ".git" / "config").write_text("[core]")
    (root / ".env").write_text("SECRET=1")
    (root / "src" / "a.py").write_text("x = 1")
    return root


def files(mode="write", paths=("src/*",), confirm=False) -> dict:
    return {"files": [{"mode": mode, "paths": list(paths), "confirm": confirm}]}


def test_read_write_list_stat(tmp_path, project):
    b = broker(tmp_path, files(), root=project)
    assert base64.b64decode(b.dispatch("fs.read", ["src/a.py"])["data_b64"]) == b"x = 1"
    assert b.dispatch("fs.write", ["src/new/b.py", "y"]) == {"written": 1}
    assert [e["path"] for e in b.dispatch("fs.list", ["src"])["entries"]] == ["src/a.py", "src/new"]
    assert b.dispatch("fs.stat", ["src/nope"]) == {"exists": False}


@pytest.mark.parametrize("path", ["../secret", "/etc/passwd", "src/../.env", ".env", ".git/config", ".GIT/config"])
def test_refused_paths(tmp_path, project, path):
    with pytest.raises(Refused):
        broker(tmp_path, files(), root=project).dispatch("fs.read", [path])


@pytest.mark.skipif(os.name == "nt", reason="liens symboliques réservés aux administrateurs")
@pytest.mark.parametrize("target", [".git/config", ".env", "../outside"])
def test_symlinks_cannot_widen_a_grant(tmp_path, project, target):
    (tmp_path / "outside").write_text("no")
    (project / "src" / "link").symlink_to(project / target)
    with pytest.raises(Refused):
        broker(tmp_path, files(), root=project).dispatch("fs.read", ["src/link"])


def test_read_only_grant_and_confirmation(tmp_path, project):
    with pytest.raises(Refused, match="écriture"):
        broker(tmp_path, files("read"), root=project).dispatch("fs.write", ["src/a.py", "z"])
    asked = []
    b = broker(tmp_path, files(confirm=True), lambda kind, text: asked.append(text) or False, project)
    with pytest.raises(Refused, match="refusée"):
        b.dispatch("fs.write", ["src/a.py", "z"])
    assert asked and (project / "src" / "a.py").read_text() == "x = 1"
    with pytest.raises(Refused):                                   # supprimer demande toujours confirmation
        broker(tmp_path, files(), root=project).dispatch("fs.remove", ["src/a.py"])
    assert (project / "src" / "a.py").exists()


def test_optional_permission_is_asked_once_and_remembered(tmp_path, project):
    asked = []
    sandbox = {"optional": files("read")}
    b = broker(tmp_path, sandbox, lambda *a: asked.append(a) or True, project)
    with pytest.raises(Refused):
        b.dispatch("fs.read", ["src/a.py"])
    assert b.dispatch("permissions.request", ["files"]) is True
    assert b.dispatch("fs.read", ["src/a.py"])["size"] == 5
    again = broker(tmp_path, sandbox, lambda *a: asked.append(a) or False, project)
    assert again.dispatch("permissions.request", ["files"]) is True and len(asked) == 1
    again.forget_grants()
    assert again.dispatch("permissions.request", ["files"]) is False


@pytest.mark.parametrize("name,args", [("fs.read", []), ("fs.read", [1, 2, 3]), ("net.fetch", [{"timeout": "x"}]),
                                       ("permissions.request", [[]]), ("net.fetch", [None]), ("fs.destroy", [])])
def test_malformed_calls_are_refusals_not_crashes(tmp_path, project, name, args):
    with pytest.raises(Refused):
        broker(tmp_path, {**files(), "network": {"hosts": ["a.test"]}}, root=project).dispatch(name, args)


# ── hôte complet (modules WAT) ────────────────────────────────────────────────

wasmtime = pytest.importorskip("wasmtime")

PASS = """(module
  (import "voktora" "host_call" (func $h (param i32 i32) (result i64)))
  (memory (export "memory") 4 64)
  (global $heap (mut i32) (i32.const 4096))
  (func (export "voktora_alloc") (param $n i32) (result i32) (local $p i32)
    (local.set $p (global.get $heap))
    (global.set $heap (i32.add (global.get $heap) (i32.and (i32.add (local.get $n) (i32.const 7)) (i32.const -8))))
    (local.get $p))
  (func (export "voktora_free") (param i32 i32))
  (func (export "voktora_plugin_dispatch") (param $p i32) (param $n i32) (result i64) BODY))"""


class Info:
    def __init__(self, folder: Path):
        self.id, self.path, self.data_dir, self.teardown = "demo", folder, folder / "data", []

    def note_log(self, *_):
        pass


def host(tmp_path: Path, body: str, sandbox: dict | None = None, api=None) -> wasm_host.WasmHost:
    module = tmp_path / "plugin.wasm"
    module.write_bytes(wasmtime.wat2wasm(PASS.replace("BODY", body)))
    clean, errors = validate_sandbox(sandbox or {})
    assert not errors, errors
    return wasm_host.WasmHost(Info(tmp_path), api or object(), module, clean)


FORWARD = "(call $h (local.get $p) (local.get $n))"
SPIN = "(loop $l (br $l)) (i64.const 0)"


def test_call_goes_through_the_broker_and_is_counted(tmp_path):
    h = host(tmp_path, FORWARD)
    assert h.request({"name": "permissions.list", "args": []}) == {"granted": [], "available": [], "denied": []}
    assert "Accès réseau" in h.request({"name": "net.fetch", "args": [{}]})["__error"]
    assert h.stats()["calls"] == 2 and h.stats()["memory_bytes"] > 0


def test_grants_and_logs_are_outside_the_guest_folders(tmp_path):
    h = host(tmp_path, FORWARD, {"fs": [{"dir": "data", "mode": "write"}]})
    visible = h.info.data_dir / "files"
    assert visible.is_dir()
    assert visible not in h.broker._grants_file.parents and h.info.data_dir not in h.broker._grants_file.parents
    assert h.info.data_dir not in h._logs_dir.parents


def test_nested_callback(tmp_path):
    class Api:
        def run_now(self, callback):
            return callback()

    h = host(tmp_path, """(if (result i64) (i32.eq (i32.load8_u (i32.add (local.get $p) (i32.const 2))) (i32.const 110))
        (then (call $h (local.get $p) (local.get $n)))
        (else (i64.or (i64.shl (i64.extend_i32_u (local.get $p)) (i64.const 32)) (i64.extend_i32_u (local.get $n)))))""",
             api=Api())
    assert h.request({"name": "run_now", "args": [{"__fn": 7}]}) == {"op": "invoke", "id": 7, "payload": []}


def test_host_calls_do_not_reset_the_time_limit(tmp_path):
    request = '{"name":"permissions.list","args":[]}'
    body = f"(loop $l (drop (call $h (i32.const 16) (i32.const {len(request)}))) (br $l)) (i64.const 0)"
    text = PASS.replace("BODY", body).replace(
        "(global $heap", f'(data (i32.const 16) "{request.replace(chr(34), chr(92) + chr(34))}") (global $heap')
    module = tmp_path / "loop.wasm"
    module.write_bytes(wasmtime.wat2wasm(text))
    h = wasm_host.WasmHost(Info(tmp_path), object(), module,
                           {"timeout_ms": 300, "fuel": 10**12, "quotas": {"calls_per_second": 1}})
    started = time.monotonic()
    with pytest.raises(wasm_host.WasmError):
        h.request({"op": "x"})
    assert time.monotonic() - started < 3


def test_stop_interrupts_a_running_call(tmp_path):
    h = host(tmp_path, SPIN, {"timeout_ms": 60_000, "fuel": 10**12})
    threading.Timer(0.2, h.stop).start()
    with pytest.raises(wasm_host.WasmError):
        h.request({"op": "x"})
    with pytest.raises(wasm_host.WasmError, match="arrêté"):
        h.request({"op": "x"})


def test_fuzzed_replies_and_requests_never_escape_as_other_errors(tmp_path):
    rng = random.Random(1)
    for _ in range(40):
        ptr, length = rng.choice([0, 16, 4096, 2**31, 2**32 - 1]), rng.choice([0, 1, 100, 2**22 + 1, 2**32 - 1])
        h = host(tmp_path, f"(i64.const {wasm_host._pack(ptr, length)})")
        try:
            h.request({"op": "x"})
        except (wasm_host.WasmError, ValueError):
            pass
    forward = host(tmp_path, FORWARD)
    for _ in range(100):
        name = rng.choice([*wasm_caps.NAMES, "nope", "", "_private", 3])
        args = rng.choice([[], [None], [{}], ["..", "x"], [[[]]], "x", [{"url": "http://[", "body_b64": "!"}]])
        reply = forward.request({"name": name, "args": args})
        assert reply is None or isinstance(reply, (dict, bool))


@pytest.mark.parametrize("name", ["http_get", "httpGet", "http_request", "httpDownload", "register_shop_source"])
def test_unfiltered_network_api_is_closed_to_wasm(tmp_path, name):
    called = []

    class Api:
        def __getattr__(self, attr):
            return lambda *a: called.append(attr)

    reply = host(tmp_path, FORWARD, api=Api()).request({"name": name, "args": ["https://example.org"]})
    assert "net.fetch" in reply["__error"] and not called
