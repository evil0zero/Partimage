#!/bin/sh
# Run from the checkout root. Folders may contain spaces.
set -eu
: "${DRAGON_MINGW:?Set DRAGON_MINGW to the extracted Flaming Dragon cross compiler}"
: "${WINDOWS_QT:?Set WINDOWS_QT to the Flaming Dragon static Windows Qt SDK}"
: "${QT_HOST_PATH:?Set QT_HOST_PATH to a native Qt tools installation}"
: "${QT_LICENSE_DIR:?Set QT_LICENSE_DIR to the Qt Base source LICENSES directory}"
build=$(realpath -m "${1:-build}")
cross="$build/win"
deps="$build/win-deps"
out="$build/installers"
mkdir -p "$deps" "$out"
cmake -S . -B "$cross" -G Ninja -DCMAKE_SYSTEM_NAME=Windows \
  -DCMAKE_CXX_COMPILER="$DRAGON_MINGW/bin/x86_64-w64-mingw32-g++" \
  -DCMAKE_RC_COMPILER="$DRAGON_MINGW/bin/x86_64-w64-mingw32-windres" \
  -DCMAKE_PREFIX_PATH="$WINDOWS_QT" -DQT_HOST_PATH="$QT_HOST_PATH" \
  -DCMAKE_BUILD_TYPE=Release '-DCMAKE_CXX_FLAGS_RELEASE=-O6 -DNDEBUG' \
  '-DCMAKE_EXE_LINKER_FLAGS_RELEASE=-s -static-libgcc -static-libstdc++' \
  -DPARTIMAGE_QT=ON -DBUILD_TESTING=OFF
cmake --build "$cross" --parallel 4
py=python-3.13.9-embed-amd64.zip
wim=wimlib-1.14.5-windows-x86_64-bin.zip
test -f "$deps/$py" || curl -fLsS "https://www.python.org/ftp/python/3.13.9/$py" -o "$deps/$py"
test -f "$deps/$wim" || curl -fLsS "https://wimlib.net/downloads/$wim" -o "$deps/$wim"
python3 -m pip download --only-binary=:all: --platform win_amd64 --python-version 313 --implementation cp --abi cp313 --dest "$deps" 'dissect.ntfs==3.16' 'dissect.util==3.24' 'dissect.cstruct==4.7'
manifest=$(realpath packaging/windows-deps.sha256)
(cd "$deps" && sha256sum -c "$manifest")
stage=$(mktemp -d "$build/win-stage-XXXXXX")
trap 'rm -rf "$stage"' EXIT
app="$stage/app"
mkdir -p "$app/runtime" "$app/mapped/python" "$app/notices"
cp "$cross/partimage-desktop.exe" "$cross/partimage-modern.exe" "$app/"
cp "$cross"/mapped/*.py "$cross"/mapped/*.ps1 "$app/mapped/"
unzip -q "$deps/$py" -d "$app/runtime"
unzip -q "$deps/$wim" wimlib-imagex.exe libwim-15.dll -d "$app/runtime"
unzip -q "$deps/$wim" 'COPYING*' -d "$app/notices"
while read -r hash name; do
    case "$name" in *.whl) unzip -oq "$deps/$name" -d "$app/mapped/python";; esac
done < "$manifest"
cp COPYING "$app/notices/Partimage.txt"
cp modern/fonts/LICENSE "$app/notices/fonts.txt"
cp -R "$QT_LICENSE_DIR" "$app/notices/Qt"
cp packaging/INSTALL.md "$app/"
python3 - "$app" "$stage/remove.nsh" <<'PY'
from pathlib import Path
import sys
app, output = map(Path, sys.argv[1:])
with output.open('w') as stream:
    for item in sorted(app.rglob('*'), reverse=True):
        path = str(item.relative_to(app)).replace('/', chr(92))
        print('  %s "$INSTDIR\\%s"' % ('RMDir' if item.is_dir() else 'Delete', path), file=stream)
PY
makensis -V2 "-DPAYLOAD=$app" "-DREMOVE_LIST=$stage/remove.nsh" "-DOUTPUT=$out/partimage-modern_windows-x64-setup.exe" packaging/windows.nsi
