#!/usr/bin/env bash
# Reconstruit les moteurs WebAssembly livrés dans voktora/plugins/engines/.
#   tools/build_engines.sh quickjs | python | all
# Dépendances : git, make, un compilateur C natif ; wasi-sdk est pris dans $WASI_SDK_PATH.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
ENGINES="$ROOT/voktora/plugins/engines"
WORK="${VOKTORA_ENGINE_WORK:-$ROOT/build/engines}"
QUICKJS_TAG=v0.18.0
PYTHON_TAG=v3.14.11
: "${WASI_SDK_PATH:?Définir WASI_SDK_PATH (wasi-sdk 27)}"
mkdir -p "$WORK"

quickjs() {
  [ -d "$WORK/quickjs" ] || git clone -q --depth 1 -b "$QUICKJS_TAG" https://github.com/quickjs-ng/quickjs "$WORK/quickjs"
  python3 - "$ENGINES/src/quickjs_prelude.js" "$WORK/prelude.h" <<'PY'
import sys
data = open(sys.argv[1], "rb").read()
open(sys.argv[2], "w").write("static const char PRELUDE[] = {%s,0};\n" % ",".join(str(b - 256 if b > 127 else b) for b in data))
PY
  local q="$WORK/quickjs"
  "$WASI_SDK_PATH/bin/clang" --target=wasm32-wasip1 -mexec-model=reactor -O2 -D_GNU_SOURCE -DQJS_BUILD_LIBC=0 \
    -D_WASI_EMULATED_PROCESS_CLOCKS -D_WASI_EMULATED_SIGNAL -I"$q" -I"$WORK" -I"$ENGINES/src" \
    "$ENGINES/src/quickjs_engine.c" "$q/quickjs.c" "$q/libregexp.c" "$q/libunicode.c" "$q/dtoa.c" \
    -lwasi-emulated-process-clocks -lwasi-emulated-signal -lm -Wl,-z,stack-size=1048576 -Wl,--strip-all \
    -o "$ENGINES/quickjs.wasm"
  cp "$q/LICENSE" "$ENGINES/LICENSE.quickjs"
}

python_engine() {
  local src="$WORK/cpython" cross="$WORK/cpython/cross-build/wasm32-wasip1" sdk="$WASI_SDK_PATH/bin" host
  host="${BUILD_PYTHON:-$(command -v python3.14)}"
  [ -d "$src" ] || git clone -q --depth 1 -b "$PYTHON_TAG" https://github.com/python/cpython "$src"
  mkdir -p "$cross"
  (
    cd "$cross"
    export CC="$sdk/clang --target=wasm32-wasip1" CPP="$sdk/clang-cpp --target=wasm32-wasip1" AR="$sdk/llvm-ar" \
      RANLIB="$sdk/ranlib" CONFIG_SITE=../../Tools/wasm/wasi/config.site-wasm32-wasi PKG_CONFIG=/bin/false
    [ -f Makefile ] || ../../configure -q --host=wasm32-wasip1 --build="$(../../config.guess)" \
      --with-build-python="$host" --disable-test-modules
    make -j"$(nproc)" libpython3.14.a >/dev/null
    make -j"$(nproc)" python.wasm >/dev/null          # construit aussi les bibliothèques C annexes et sysconfigdata
  )
  "$host" -c 'import sys;d=open(sys.argv[1],"rb").read();open(sys.argv[2],"w").write("static const char PRELUDE[] = {%s,0};\n"%",".join(str(b-256 if b>127 else b) for b in d))' \
    "$ENGINES/src/python_prelude.py" "$WORK/prelude.h"
  mapfile -t libs < <(find "$cross/Modules" -name '*.a' | sort)
  "$sdk/clang" --target=wasm32-wasip1 -mexec-model=reactor -O2 -I"$src/Include" -I"$cross" -I"$WORK" -I"$ENGINES/src" \
    "$ENGINES/src/python_engine.c" "$cross/libpython3.14.a" "${libs[@]}" \
    -lwasi-emulated-signal -lwasi-emulated-getpid -lwasi-emulated-process-clocks -ldl -lm \
    -Wl,-z,stack-size=5242880 -Wl,--initial-memory=41943040 -Wl,--strip-all -o "$ENGINES/python.wasm"
  mkdir -p "$ENGINES/pylib"
  "$host" "$ROOT/tools/build_stdlib_zip.py" "$src/Lib" "$ENGINES/pylib/stdlib.zip"
  cp "$src/LICENSE" "$ENGINES/LICENSE.cpython"
}

case "${1:-all}" in
  quickjs) quickjs ;;
  python) python_engine ;;
  all) quickjs; python_engine ;;
  *) echo "usage : $0 quickjs|python|all" >&2; exit 2 ;;
esac
ls -l "$ENGINES"/*.wasm
