"""Archive de la bibliothèque standard du moteur Python : .pyc, non compressée (le moteur n'a pas zlib).

    python3.14 tools/build_stdlib_zip.py <cpython/Lib> <sortie.zip>
"""

import importlib.util
import marshal
import sys
import zipfile
from pathlib import Path

SKIP = {"test", "tests", "idlelib", "tkinter", "turtledemo", "ensurepip", "venv", "__pycache__", "lib2to3",
        "multiprocessing", "curses", "dbm", "sqlite3", "ctypes", "pydoc_data", "wsgiref", "xmlrpc", "_pyrepl", "site-packages"}


def pyc(source: Path, name: str) -> bytes:
    code = compile(source.read_bytes(), name, "exec", dont_inherit=True)
    # en-tête « unchecked hash » : reproductible, aucune date
    return importlib.util.MAGIC_NUMBER + (1).to_bytes(4, "little") + bytes(8) + marshal.dumps(code)


def main(lib: Path, out: Path) -> None:
    if sys.version_info[:2] != (3, 14):
        raise SystemExit("Python 3.14 requis (même format de bytecode que le moteur).")
    files = [(p, p.relative_to(lib)) for p in lib.rglob("*.py") if not SKIP.intersection(p.relative_to(lib).parts)]
    with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as archive:
        for source, rel in sorted(files, key=lambda item: item[1].as_posix()):
            info = zipfile.ZipInfo(rel.with_suffix(".pyc").as_posix())     # date fixe : archive reproductible
            archive.writestr(info, pyc(source, "stdlib/" + rel.as_posix()))


if __name__ == "__main__":
    main(*(Path(a) for a in sys.argv[1:3]))
