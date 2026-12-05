#!/usr/bin/env bash
# Installs Pear Cleaner for the current user (no root needed).
# Requires: python3-gi, gir1.2-gtk-4.0, gir1.2-adw-1 (preinstalled on pearOS).
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
install -Dm755 "$DIR/pear_cleaner.py" "$HOME/.local/share/pear-cleaner/pear_cleaner.py"
mkdir -p "$HOME/.local/bin"
ln -sf "$HOME/.local/share/pear-cleaner/pear_cleaner.py" "$HOME/.local/bin/pear-cleaner"
sed "s#^Exec=.*#Exec=$HOME/.local/bin/pear-cleaner#" "$DIR/xyz.pearos.Cleaner.desktop" \
  | install -Dm644 /dev/stdin "$HOME/.local/share/applications/xyz.pearos.Cleaner.desktop"
command -v kbuildsycoca6 >/dev/null && kbuildsycoca6 >/dev/null 2>&1 || true
echo "Done. Open 'Pear Cleaner' from the app menu."
