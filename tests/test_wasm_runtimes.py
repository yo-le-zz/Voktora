"""Moteurs JavaScript et Python, signature, construction et modèles : avec les vrais modules livrés."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from plugins import manifest, wasm_build, wasm_host, wasm_runtimes, wasm_sign

pytest.importorskip("wasmtime")
ROOT = Path(__file__).resolve().parents[1]


class Info:
    def __init__(self, folder: Path, data: Path):
        self.id, self.path, self.data_dir, self.teardown, self.logs = "demo", folder, data, [], []

    def note_log(self, _kind, text):
        self.logs.append(text)


class Api:
    def __init__(self):
        self.messages: list[str] = []
        self.commands: list = []

    def notify(self, text):
        self.messages.append(text)

    def register_command(self, _name, handler, _desc=""):
        self.commands.append(handler)


def manifest_data(runtime: str, **extra) -> dict:
    return {"id": "demo", "name": "Demo", "version": "1.0.0", "author": "a", "lang": "wasm", "runtime": runtime, **extra}


def start(tmp_path: Path, runtime: str, source: str, api=None):
    folder = tmp_path / "plugin"
    folder.mkdir(exist_ok=True)
    parsed, errors = manifest.validate(manifest_data(runtime))
    assert not errors, errors
    (folder / parsed.entry).write_text(source, encoding="utf-8")
    engine, files = wasm_runtimes.prepare(parsed, folder)
    api = api or Api()
    host = wasm_host.WasmHost(Info(folder, tmp_path / "data"), api, engine, parsed.sandbox, runtime_files=files)
    host.request({"op": "load", "entry": parsed.entry})
    return host, api


SOURCES = {
    "quickjs": "voktora.registerCommand('c', () => voktora.notify('é ok'))",
    "cpython": "import voktora\ndef on_load(api):\n    api.register_command('c', lambda *a: voktora.notify('é ok'))",
}
BROKEN = {
    "quickjs": [("throw new Error('boum')", "boum"), ("while(true){}", "fuel"), ("require('../x')", "hors du plugin")],
    "cpython": [("raise ValueError('boum')", "boum"), ("while True: pass", "fuel"),
                ("open('/etc/passwd')", "FileNotFoundError"), ("open('/plugin/w', 'w')", "PermissionError"),
                ("import socket\nsocket.socket().connect(('1.1.1.1', 80))", "OSError")],
}


@pytest.mark.parametrize("runtime", ["quickjs", "cpython"])
def test_engine_loads_and_calls_back(tmp_path, runtime):
    host, api = start(tmp_path, runtime, SOURCES[runtime])
    api.commands[0]()
    assert api.messages == ["é ok"]
    host.close()


@pytest.mark.parametrize("runtime,source,expected", [(r, s, e) for r, cases in BROKEN.items() for s, e in cases])
def test_engine_contains_hostile_code(tmp_path, runtime, source, expected):
    with pytest.raises(wasm_host.WasmError, match=expected):
        start(tmp_path, runtime, source)


def test_manifest_runtime_rules():
    assert manifest.validate(manifest_data("cpython"))[0].entry == "main.py"
    for bad in (manifest_data("quickjs", entry="main.py"), manifest_data("nope"),
                manifest_data("module", entry="main.js"), {**manifest_data("quickjs"), "lang": "python"}):
        assert manifest.validate(bad)[0] is None


def test_signature(tmp_path):
    import signing
    private, public = signing.generate_keypair()
    (tmp_path / "main.js").write_text("1")
    assert wasm_sign.check(tmp_path, "demo", "1.0.0", [public], False) == ""
    with pytest.raises(signing.SignatureError):
        wasm_sign.check(tmp_path, "demo", "1.0.0", [public], True)
    wasm_sign.sign(tmp_path, "demo", "1.0.0", private)
    assert wasm_sign.check(tmp_path, "demo", "1.0.0", [public], True) == public
    with pytest.raises(signing.SignatureError):
        wasm_sign.check(tmp_path, "demo", "1.0.1", [public], True)
    (tmp_path / "extra.pyc").write_bytes(b"x")                      # fichier ajouté après signature
    with pytest.raises(signing.SignatureError):
        wasm_sign.check(tmp_path, "demo", "1.0.0", [public], True)


@pytest.mark.parametrize("kind", ["rust", "js", "python"])
def test_templates_are_valid(kind):
    parsed, errors = manifest.validate(json.loads((ROOT / "templates" / f"wasm-{kind}" / "plugin.json").read_text("utf-8")))
    assert not errors and parsed.lang == "wasm"


def _rust_target_available() -> bool:
    rustc = shutil.which("rustc")
    if not rustc or not shutil.which("cargo"):
        return False
    found = subprocess.run([rustc, "--print", "target-libdir", "--target", wasm_build.TARGET],
                           capture_output=True, text=True, check=False)
    return found.returncode == 0 and Path(found.stdout.strip()).is_dir()


@pytest.mark.skipif(not _rust_target_available(), reason="cible wasm32-unknown-unknown absente")
def test_build_and_run_the_rust_template(tmp_path):
    folder = tmp_path / "rust"
    shutil.copytree(ROOT / "templates" / "wasm-rust", folder, ignore=shutil.ignore_patterns("target", "*.wasm"))
    entry = wasm_build.build(folder)
    parsed = manifest.load(folder)
    api = Api()
    host = wasm_host.WasmHost(Info(folder, tmp_path / "data"), api, entry, parsed.sandbox)
    host.request({"op": "load"})
    api.commands[0]()
    assert api.messages == ["Plugin chargé", "Bonjour depuis Rust"]
    host.close()


@pytest.mark.parametrize("kind", ["rust", "js", "python"])
def test_wasm_plugin_installs_from_folder_and_marketplace(tmp_path, monkeypatch, kind):
    from plugins import market, runtime

    source = tmp_path / "source" / "demo"
    shutil.copytree(ROOT / "templates" / f"wasm-{kind}", source, ignore=shutil.ignore_patterns("target", "*.wasm"))
    meta = json.loads((source / "plugin.json").read_text("utf-8")) | {"id": "demo"}
    (source / "plugin.json").write_text(json.dumps(meta), encoding="utf-8")
    if kind == "rust":
        (source / "plugin.wasm").write_bytes(b"\0asm\1\0\0\0")          # binaire : doit passer tel quel
    monkeypatch.setattr(runtime, "plugins_dir", lambda: tmp_path / "installed")

    plugin_id, target = market.install_from_path(source)
    assert plugin_id == "demo"
    assert (target / meta["entry"]).read_bytes() == (source / meta["entry"]).read_bytes()

    files = {p.relative_to(source).as_posix(): p.read_bytes() for p in source.rglob("*") if p.is_file()}
    raw = meta | {"path": "plugins/demo", "tier": "official",
                  "files": {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}}
    entry = market.parse_entry(raw)
    assert entry.lang == "wasm"
    shutil.rmtree(target)
    monkeypatch.setattr(market, "_fetch", lambda url, **_: files[url.split("plugins/demo/", 1)[1]])
    installed = market.install(entry, base="https://example.org/market")
    assert (installed / meta["entry"]).read_bytes() == files[meta["entry"]]
