#!/usr/bin/env bash
# Installs PearTools (Settings + Setup + Cleaner + Drives + Account) for the current user and removes the older
# separate Pear Cleaner / Rename Drive apps. With sudo it also lets admin users
# mount/unmount internal drives without a password (pass --no-sudo to skip that).
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEST="$HOME/.local/share/peartools"
APPS="$HOME/.local/share/applications"

echo "==> Removing older apps (Pear Cleaner, Rename Drive)"
rm -rf "$HOME/.local/share/pear-cleaner" "$HOME/.local/share/pear-drives"
rm -f "$HOME/.local/bin/pear-cleaner" "$HOME/.local/bin/rename-drive" \
      "$APPS/xyz.pearos.Cleaner.desktop" "$APPS/xyz.pearos.RenameDrive.desktop" \
      "$HOME/.local/share/nautilus/scripts/Rename Drive"

echo "==> Installing PearTools"
mkdir -p "$DEST" "$HOME/.local/bin" "$APPS" "$HOME/.local/share/nautilus/scripts"
install -m755 "$DIR/peartools.py" "$DEST/peartools.py"
install -m644 "$DIR/cleaner_core.py" "$DIR/drives_core.py" "$DIR/fixes_core.py" "$DIR/account_core.py" "$DIR/settings_core.py" "$DIR/pear-gestures.service" "$DEST/"
install -m755 "$DIR/pear-gestures" "$DEST/pear-gestures"
install -Dm644 "$DIR/xyz.pearos.PearTools.svg" \
  "$HOME/.local/share/icons/hicolor/scalable/apps/xyz.pearos.PearTools.svg"
command -v gtk-update-icon-cache >/dev/null && \
  gtk-update-icon-cache -qtf "$HOME/.local/share/icons/hicolor" 2>/dev/null || true
ln -sf "$DEST/peartools.py" "$HOME/.local/bin/peartools"
sed "s#^Exec=peartools#Exec=$HOME/.local/bin/peartools#" "$DIR/xyz.pearos.PearTools.desktop" > "$APPS/xyz.pearos.PearTools.desktop"
# Files (Nautilus) right-click > Scripts > Rename Drive
cat > "$HOME/.local/share/nautilus/scripts/Rename Drive" <<SCRIPT
#!/bin/sh
exec "$HOME/.local/bin/peartools" --rename "\${1:-\$PWD}"
SCRIPT
chmod 755 "$HOME/.local/share/nautilus/scripts/Rename Drive"
command -v kbuildsycoca6 >/dev/null && kbuildsycoca6 >/dev/null 2>&1 || true
command -v update-desktop-database >/dev/null && update-desktop-database "$APPS" 2>/dev/null || true

if [ "${1:-}" != "--no-sudo" ]; then
  echo "==> Allowing passwordless mount/unmount of internal drives (needs sudo)"
  sudo install -Dm644 "$DIR/50-pear-udisks-mount.rules" /etc/polkit-1/rules.d/50-pear-udisks-mount.rules
fi
echo "Done. Open 'PearTools' from the app menu."
