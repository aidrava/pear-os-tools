#!/usr/bin/env bash
# 1) Replace Chromium with Google Chrome (official .deb; adds Google's apt repo for updates)
# 2) libinput-tools  -> needed by the 3-finger gesture listener (pear-gestures)
# 3) libsecret-tools -> lets Pear ID store its login token in KDE Wallet
# 4) Fix ~/.config/systemd ownership (pearOS installer leaves it owned by root,
#    which breaks Screen Time and any user service)
set -euo pipefail
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
DEB="$WORK/google-chrome-stable_current_amd64.deb"

echo "==> Downloading Google Chrome"
curl -fL -o "$DEB" https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb

echo "==> Safety check (simulation)"
SIM=$(apt-get -s install "$DEB" libinput-tools libsecret-tools 2>&1; apt-get -s remove chromium chromium-common 2>&1 || true)
REMOVED=$(grep '^Remv' <<<"$SIM" | awk '{print $2}' | sort -u | tr '\n' ' ')
if [ -n "$REMOVED" ] && [ "$REMOVED" != "chromium chromium-common " ]; then
  echo "ABORTING: unexpected removals: $REMOVED"; exit 1
fi

echo "==> Close Chromium first"
pkill -x chromium 2>/dev/null && sleep 2 || true

echo "==> Installing Google Chrome + tools"
sudo apt-get install -y "$DEB" libinput-tools libsecret-tools

if dpkg -s chromium >/dev/null 2>&1; then
  echo "==> Removing Chromium (your ~/.config/chromium folder is kept)"
  sudo apt-get remove -y chromium chromium-common
fi

if [ -d "$HOME/.config/systemd" ]; then
  echo "==> Fixing ownership of ~/.config/systemd"
  sudo chown -R "$USER:$USER" "$HOME/.config/systemd"
fi

echo
echo "Done. Log out and back in, then run ./install-gestures.sh for 3-finger swipes."
