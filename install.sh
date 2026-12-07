#!/bin/sh
# Install for the current user without touching the system package manager.
set -eu
cd "$(dirname "$(readlink -f "$0")")"
data=${XDG_DATA_HOME:-"$HOME/.local/share"}
base=$data/vmpilot
bin=$HOME/.local/bin
desktop=$data/applications/io.github.pon4ikisdonut.VMPilot.desktop
if [ -e "$bin/vmpilot" ] && [ "$(readlink "$bin/vmpilot" || true)" != "$base/run.sh" ]; then
    echo "Existing launcher at $bin/vmpilot, leaving it intact." >&2
    exit 1
fi
if [ -d "$base" ] && [ ! -f "$base/.installed" ]; then
    echo "Existing directory at $base, leaving it intact." >&2
    exit 1
fi
install -d "$base/vmpilot" "$base/assets" "$bin" "$data/applications"
touch "$base/.installed"
install -m 644 vmpilot/*.py "$base/vmpilot/"
install -m 644 assets/*.css assets/*.svg "$base/assets/"
install -m 644 LICENSE "$base/"
install -m 755 run.sh "$base/"
ln -sfn "$base/run.sh" "$bin/vmpilot"
cat > "$desktop" <<ENTRY
[Desktop Entry]
Type=Application
Name=VMPilot
Comment=Manage local QEMU/KVM virtual machines
Comment[ru]=Управление локальными виртуальными машинами QEMU/KVM
Exec="$base/run.sh"
Icon=$base/assets/vmpilot.svg
Terminal=false
Categories=System;Emulator;
StartupNotify=true
ENTRY
echo "Installed VMPilot in $base"
