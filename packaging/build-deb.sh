#!/bin/sh
# Package the Flaming Dragon amd64 Kali build. Run from the checkout root.
set -eu
build=${1:-build}
out="$build/installers"
mkdir -p "$out"
stage=$(mktemp -d "$build/deb-stage-XXXXXX")
trap 'rm -rf "$stage"' EXIT
app="$stage/usr/lib/partimage-modern"
docs="$stage/usr/share/doc/partimage-modern"
mkdir -p "$app/mapped/python/dissect" "$docs" "$stage/DEBIAN" "$stage/usr/bin" "$stage/usr/share/applications"
install -m755 "$build/partimage-modern" "$build/partimage-desktop" "$app/"
for binary in "$app/partimage-modern" "$app/partimage-desktop"; do
    patchelf --remove-rpath --set-interpreter /lib64/ld-linux-x86-64.so.2 "$binary"
done
install -m644 modern/mapped/*.py "$app/mapped/"
for module in cstruct util ntfs; do
    cp -R "$build/mapped/python/dissect/$module" "$app/mapped/python/dissect/"
    cp -R "$build/mapped/python"/dissect_"${module}"-*.dist-info "$app/mapped/python/"
done
find "$app/mapped/python" -type d -name __pycache__ -prune -exec rm -rf {} +
# The worker resolves helper programs through PATH.
for name in partimage-modern partimage-desktop; do
    cat > "$stage/usr/bin/$name" <<EOF
#!/bin/sh
export PATH="\$PATH:/usr/sbin"
exec /usr/lib/partimage-modern/$name "\$@"
EOF
    chmod 755 "$stage/usr/bin/$name"
done
cat > "$stage/usr/share/applications/partimage-modern.desktop" <<'EOF'
[Desktop Entry]
Type=Application
Name=Partimage
Comment=Back up, verify and restore disk images
Exec=/usr/bin/partimage-desktop
Icon=drive-harddisk
Terminal=false
Categories=System;Utility;
EOF
cp COPYING "$docs/copyright"
cp modern/README.md "$docs/"
cp packaging/INSTALL.md "$docs/"
cp modern/fonts/LICENSE "$docs/fonts.copyright"
cp /usr/share/doc/libqt6core6t64/copyright "$docs/qt.copyright"
cp -R "${QT_LICENSE_DIR:?Set QT_LICENSE_DIR to the Qt Base source LICENSES directory}" "$docs/qt-licenses"
cat > "$stage/DEBIAN/control" <<'EOF'
Package: partimage-modern
Version: 0.1~preview1
Architecture: amd64
Maintainer: Partimage fork contributors <noreply@github.com>
Section: utils
Priority: optional
Depends: libc6 (>= 2.43), libstdc++6 (>= 12), libgcc-s1, libblkid1, libudev1, libxkbcommon0, libxkbcommon-x11-0, libxcb-cursor0, libxcb-icccm4, libxcb-image0, libxcb-keysyms1, libxcb-randr0, libxcb-render-util0, libxcb-shm0, libxcb-sync1, libxcb-xfixes0, libxcb-render0, libxcb-shape0, libxcb-xkb1, libxcb1, libx11-xcb1, libx11-6, libsm6, libice6, python3 (>= 3.11), wimtools, ntfs-3g, dosfstools
Description: Partimage mapped disk migration preview with Qt 6 desktop
 Includes the graphical desktop and command-line tools for offline migration.
EOF
dpkg-deb --root-owner-group --build "$stage" "$out/partimage-modern_kali-amd64.deb"
