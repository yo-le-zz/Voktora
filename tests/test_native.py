"""Les deux implémentations (Rust et Python pur) doivent donner les mêmes résultats."""

from __future__ import annotations

import os
import zlib

import core
import pytest
from core import native, parallel

needs_rust = pytest.mark.skipif(not native.native_available(), reason="extension voktora_native non installée")


@pytest.fixture
def tree(tmp_path):
    root = tmp_path / "src"
    (root / "a" / "b").mkdir(parents=True)
    (root / "empty").mkdir()
    (root / "one.txt").write_bytes(b"x" * 1000)
    (root / "a" / "two.bin").write_bytes(os.urandom(300_000))
    (root / "a" / "b" / "three.txt").write_bytes(b"")
    if hasattr(os, "symlink"):
        os.symlink("one.txt", root / "link_to_file")
        os.symlink("a", root / "link_to_dir")
    return root


def _snapshot(root):
    out = {}
    for base, dirs, files in os.walk(root):
        for d in dirs:
            out[os.path.relpath(os.path.join(base, d), root) + "/"] = None
        for f in files:
            path = os.path.join(base, f)
            rel = os.path.relpath(path, root)
            if os.path.islink(path):
                out[rel] = os.readlink(path)
            else:
                with open(path, "rb") as handle:
                    out[rel] = handle.read()
    return out


def test_tree_size_python_counts_links_like_before(tree):
    count, total = native.tree_size_python(tree)
    assert total == 1000 + 300_000
    assert count == 3 + 1       # 3 fichiers + 1 lien vers un fichier ; le lien vers un dossier est ignoré


@needs_rust
def test_tree_size_rust_matches_python(tree):
    assert native.tree_size(tree) == native.tree_size_python(tree)


@needs_rust
def test_copy_tree_rust_copies_everything_and_reports_progress(tree, tmp_path):
    dst = tmp_path / "dst"
    seen = []
    result = native.copy_tree_native(tree, dst, lambda n, name: seen.append(n))
    assert result is not None
    assert _snapshot(dst) == _snapshot(tree)
    assert sum(seen) == 301_000


@needs_rust
def test_copy_tree_rust_preserves_mtime_and_mode(tree, tmp_path):
    target = tree / "one.txt"
    os.utime(target, (1_600_000_000, 1_600_000_000))
    os.chmod(target, 0o750)
    dst = tmp_path / "dst"
    native.copy_tree_native(tree, dst)
    copy = dst / "one.txt"
    assert int(copy.stat().st_mtime) == 1_600_000_000
    assert copy.stat().st_mode & 0o777 == 0o750


@needs_rust
def test_copy_tree_rust_cancellation_raises(tree, tmp_path):
    with pytest.raises(core.OperationCancelled):
        native.copy_tree_native(tree, tmp_path / "dst", cancel=lambda: True)


@needs_rust
def test_copy_tree_rust_missing_source_is_an_oserror(tmp_path):
    with pytest.raises(OSError):
        native.copy_tree_native(tmp_path / "absent", tmp_path / "dst")


def test_archive_copy_and_move_work_with_either_backend(tree, tmp_path, monkeypatch):
    for index, disable in enumerate((False, True)):
        if disable:
            monkeypatch.setattr(native, "_native", None)
        dst = tmp_path / f"copy{index}"
        core.archive.copy_tree(tree, dst)
        assert _snapshot(dst) == _snapshot(tree)


def test_crc32_files_matches_zlib(tree):
    files = [tree / "one.txt", tree / "a" / "two.bin", tree / "absent"]
    expected = [zlib.crc32(files[0].read_bytes()), zlib.crc32(files[1].read_bytes()), None]
    assert native.crc32_files(files) == expected


def test_crc32_files_python_fallback_matches(tree, monkeypatch):
    monkeypatch.setattr(native, "_native", None)
    files = [tree / "one.txt", tree / "a" / "two.bin"]
    assert native.crc32_files(files) == [zlib.crc32(f.read_bytes()) for f in files]


def _square(x):
    return x * x


def test_process_map_keeps_order_and_reports_each_result():
    seen = []
    result = parallel.process_map(_square, list(range(12)), workers=2, on_result=lambda i, r: seen.append(i))
    assert result == [x * x for x in range(12)]
    assert sorted(seen) == list(range(12))


def test_process_map_small_input_runs_serially():
    assert parallel.process_map(_square, [1, 2], workers=4) == [1, 4]


def test_process_map_cancel_raises():
    with pytest.raises(core.OperationCancelled):
        parallel.process_map(_square, list(range(8)), workers=2, cancel=lambda: True)


def test_thread_map_propagates_worker_exception():
    def boom(x):
        if x == 3:
            raise ValueError("trois")
        return x

    with pytest.raises(ValueError, match="trois"):
        parallel.thread_map(boom, list(range(6)), workers=3)


@pytest.mark.skipif(not native.native_available(), reason="extension Rust absente")
def test_search_matches_python(tmp_path, monkeypatch):
    import fleet
    (tmp_path / "sub").mkdir()
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "Alpha.txt").write_text("x\nligne ALPHA\n", encoding="utf-8")
    (tmp_path / "sub" / "b.py").write_text("alpha = 1\n", encoding="utf-8")
    (tmp_path / "node_modules" / "alpha.js").write_text("alpha", encoding="utf-8")

    def run():
        hits = fleet._name_search("p", tmp_path, "alpha", 50, None, content=True, query="alpha")
        return sorted((h.path, h.kind, h.line, h.text) for h in hits)

    rust = run()
    monkeypatch.setattr(native, "search_tree", lambda *_a, **_k: None)
    assert rust == run() and len(rust) == 3


# ── 1.2.0 : crates vk-fs et vk-hash ────────────────────────────────────────────────────────────────────────────

import hashlib  # noqa: E402


def _tree(tmp_path):
    (tmp_path / "a" / "b").mkdir(parents=True)
    (tmp_path / "x.bin").write_bytes(b"x" * 5000)
    (tmp_path / "a" / "y.txt").write_text("y")
    (tmp_path / "a" / "b" / "z.txt").write_text("z" * 3)
    if hasattr(os, "symlink"):
        os.symlink(tmp_path / "x.bin", tmp_path / "lien")
        os.symlink(tmp_path / "a", tmp_path / "lien-dossier")
    return tmp_path


def test_disk_usage_python_reference(tmp_path):
    root = _tree(tmp_path)
    total, files = native.disk_usage_python(root)
    assert files == 3 and total >= 5004          # liens ignorés ; occupation disque ≥ taille apparente


@pytest.mark.skipif(not native.native_available(), reason="extension Rust absente")
def test_disk_usage_rust_matches_python(tmp_path):
    root = _tree(tmp_path)
    assert native.disk_usage(root) == native.disk_usage_python(root)
    assert native.disk_usage(tmp_path / "absent") == (0, 0) == native.disk_usage_python(tmp_path / "absent")


@pytest.mark.parametrize("use_rust", [True, False])
def test_sha256_files_matches_hashlib(tmp_path, monkeypatch, use_rust):
    if use_rust and not native.native_available():
        pytest.skip("extension Rust absente")
    if not use_rust:
        monkeypatch.setattr(native, "_native", None)
    files = []
    for i, size in enumerate([0, 1, 1000, 3 * 1024 * 1024 + 17]):
        path = tmp_path / f"f{i}"
        path.write_bytes(bytes(range(256)) * (size // 256) + b"z" * (size % 256))
        files.append(path)
    files.append(tmp_path / "absent")
    expected = [hashlib.sha256(p.read_bytes()).hexdigest() for p in files[:-1]] + [None]
    seen = []
    assert native.sha256_files(files, progress=lambda done, total: seen.append((done, total))) == expected
    assert seen and seen[-1] == (5, 5)


@pytest.mark.parametrize("use_rust", [True, False])
def test_sha256_files_can_be_cancelled(tmp_path, monkeypatch, use_rust):
    if use_rust and not native.native_available():
        pytest.skip("extension Rust absente")
    if not use_rust:
        monkeypatch.setattr(native, "_native", None)
    path = tmp_path / "f"
    path.write_text("x")
    with pytest.raises(InterruptedError):
        native.sha256_files([path] * 100, cancel=lambda: True)
