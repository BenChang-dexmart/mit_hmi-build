#!/usr/bin/env bash
# Linux package: bash packaging/linux/build_deb.sh <DexmartHMI linux binary> <version> <out dir>
# Installs the program to /opt/dexmart-hmi (with driverlist/), a menu entry, /usr/bin/dexmart-hmi, and the
# SOULDE and gs_usb udev rules (applied at install: no replug, no sudo ip link). Recommends a CJK font.
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.."
bin=$1 ver=$2 out=$3
root=$(mktemp -d)
chmod 755 "$root"
trap 'rm -rf "$root"' EXIT
install -Dm755 "$bin" "$root/opt/dexmart-hmi/DexmartHMI"
install -d "$root/opt/dexmart-hmi/driverlist"
install -m644 src/dexmart/data/driverlist/*.mdi2 src/dexmart/data/driverlist/*.ddi2 "$root/opt/dexmart-hmi/driverlist/"
install -Dm644 packaging/README.txt "$root/opt/dexmart-hmi/README.txt"
sed -i "s/@VERSION@/$ver/g" "$root/opt/dexmart-hmi/README.txt"
install -Dm644 LICENSE "$root/usr/share/doc/dexmart-hmi/copyright"
install -Dm644 scripts/99-dexmart-soulde.rules "$root/lib/udev/rules.d/99-dexmart-soulde.rules"
install -Dm644 scripts/99-dexmart-gsusb-can.rules "$root/lib/udev/rules.d/99-dexmart-gsusb-can.rules"
# a wrapper, not a symlink: the program looks for driverlist/ next to its own path
install -Dm755 /dev/stdin "$root/usr/bin/dexmart-hmi" <<'SH'
#!/bin/sh
exec /opt/dexmart-hmi/DexmartHMI "$@"
SH
install -Dm644 /dev/stdin "$root/usr/share/applications/dexmart-hmi.desktop" <<'DESKTOP'
[Desktop Entry]
Type=Application
Name=Dexmart HMI
Comment=Dexmart joint module parameters, monitor and MIT control
Exec=/opt/dexmart-hmi/DexmartHMI
Icon=utilities-terminal
Terminal=false
Categories=Development;Engineering;
DESKTOP
install -d "$root/DEBIAN"
cat > "$root/DEBIAN/control" <<CONTROL
Package: dexmart-hmi
Version: $ver
Architecture: amd64
Maintainer: Dexmart <noreply@dexmart.com.tw>
Depends: libc6 (>= 2.35), udev, iproute2
Recommends: fonts-noto-cjk
Section: electronics
Priority: optional
Description: Dexmart HMI for Dexmart joint modules (PJI57/PJI78/PJI106)
 Parameters, monitor, diagnosis and MIT control over CAN (gs_usb SocketCAN or
 SOULDE USB2CAN). Installs udev rules so adapters work without sudo.
CONTROL
cat > "$root/DEBIAN/postinst" <<'POST'
#!/bin/sh
set -e
if command -v udevadm >/dev/null 2>&1; then
    udevadm control --reload || true
    # the gs_usb rule matches ACTION=="add": apply it to adapters already plugged in
    udevadm trigger --action=add --subsystem-match=net --subsystem-match=tty || true
fi
POST
cat > "$root/DEBIAN/postrm" <<'POST'
#!/bin/sh
set -e
command -v udevadm >/dev/null 2>&1 && udevadm control --reload || true
POST
chmod 755 "$root/DEBIAN/postinst" "$root/DEBIAN/postrm"
mkdir -p "$out"
dpkg-deb --root-owner-group --build "$root" "$out/dexmart-hmi_${ver}_amd64.deb"
