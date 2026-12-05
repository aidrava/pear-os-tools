#!/usr/bin/env bash
# Installs Mac-style 3-finger swipes for KDE Plasma Wayland (no root needed).
# Requires: libinput-tools, and your user in the 'input' group (log out/in after adding).
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
command -v libinput >/dev/null || { echo "Install libinput-tools first: sudo apt install libinput-tools"; exit 1; }
id -nG | grep -qw input || echo "Warning: this session isn't in the 'input' group yet (sudo usermod -aG input \$USER, then log out/in)."
install -Dm755 "$DIR/pear-gestures" "$HOME/.local/bin/pear-gestures"
install -Dm644 "$DIR/pear-gestures.service" "$HOME/.config/systemd/user/pear-gestures.service"
# Swiping left/right needs more than one desktop
if [ "$(qdbus6 org.kde.KWin /VirtualDesktopManager org.kde.KWin.VirtualDesktopManager.count 2>/dev/null || echo 3)" -lt 2 ]; then
  for i in 2 3; do qdbus6 org.kde.KWin /VirtualDesktopManager org.kde.KWin.VirtualDesktopManager.createDesktop $((i-1)) "Desktop $i" >/dev/null; done
fi
systemctl --user daemon-reload
systemctl --user enable --now pear-gestures.service
echo "Done: 3-finger up = Overview, down = Show Desktop, left/right = switch desktops."
