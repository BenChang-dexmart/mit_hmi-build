#!/usr/bin/env bash
# Linux package: bash packaging/linux/build_deb.sh <DexmartHMI linux binary> <version> <out dir>
# Installs the program to /opt/dexmart-hmi (with driverlist/ and eds/), a menu entry, /usr/bin/dexmart-hmi, and the
# gs_usb udev rule (applied at install: no replug, no sudo ip link). Recommends a CJK font.
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.."
bin=$1 ver=$2 out=$3
root=$(mktemp -d)
chmod 755 "$root"
trap 'rm -rf "$root"' EXIT
install -Dm755 "$bin" "$root/opt/dexmart-hmi/DexmartHMI"
bash scripts/layout_driverlist.sh "$root/opt/dexmart-hmi/driverlist"
chmod -R u=rwX,go=rX "$root/opt/dexmart-hmi/driverlist"
install -d "$root/opt/dexmart-hmi/eds"
install -m644 src/dexmart/data/eds/*.eds "$root/opt/dexmart-hmi/eds/"
install -Dm644 packaging/README.txt "$root/opt/dexmart-hmi/README.txt"
install -Dm644 docs/manual/DexmartHMI-Manual.pdf "$root/opt/dexmart-hmi/DexmartHMI-Manual.pdf"
sed -i "s/@VERSION@/$ver/g" "$root/opt/dexmart-hmi/README.txt"
install -Dm644 packaging/LICENSE-customer.txt "$root/usr/share/doc/dexmart-hmi/copyright"
install -Dm644 packaging/THIRD-PARTY-NOTICES.txt "$root/usr/share/doc/dexmart-hmi/THIRD-PARTY-NOTICES.txt"
# README.txt and the About box point at the installation folder
install -Dm644 packaging/LICENSE-customer.txt "$root/opt/dexmart-hmi/LICENSE"
install -Dm644 packaging/THIRD-PARTY-NOTICES.txt "$root/opt/dexmart-hmi/THIRD-PARTY-NOTICES.txt"
install -Dm644 scripts/99-dexmart-gsusb-can.rules "$root/lib/udev/rules.d/99-dexmart-gsusb-can.rules"
# a wrapper, not a symlink: the program looks for driverlist/ and eds/ next to its own path
install -Dm755 /dev/stdin "$root/usr/bin/dexmart-hmi" <<'SH'
#!/bin/sh
exec /opt/dexmart-hmi/DexmartHMI "$@"
SH
install -Dm644 src/dexmart_hmi/assets/icon-256.png "$root/usr/share/icons/hicolor/256x256/apps/dexmart-hmi.png"
install -Dm644 /dev/stdin "$root/usr/share/applications/dexmart-hmi.desktop" <<'DESKTOP'
[Desktop Entry]
Type=Application
Name=Dexmart HMI
Comment=Dexmart joint module parameters, monitor and MIT control
Exec=/opt/dexmart-hmi/DexmartHMI
Icon=dexmart-hmi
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
 Parameters, monitor, diagnosis and MIT control over CAN (gs_usb SocketCAN).
 Installs a udev rule so the adapter works without sudo.
CONTROL
cat > "$root/DEBIAN/postinst" <<'POST'
#!/bin/sh
set -e
if command -v udevadm >/dev/null 2>&1; then
    udevadm control --reload || true
    # the gs_usb rule matches ACTION=="add": apply it to adapters already plugged in
    udevadm trigger --action=add --subsystem-match=net || true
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
