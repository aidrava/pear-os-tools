#!/usr/bin/env bash
# Installs OpenWhispr (free, open-source Wispr Flow alternative) on pearOS / Debian.
# Downloads the official .deb and verifies its SHA-512 against the release's latest-linux.yml.
# The package's own installer adds you to the 'input' group, sets up /dev/uinput access and
# the ydotool daemon, which KDE Wayland needs for auto-paste + hold-to-talk.
set -euo pipefail
VERSION="${OPENWHISPR_VERSION:-1.12.2}"
BASE="https://github.com/OpenWhispr/openwhispr/releases/download/v${VERSION}"
DEB_NAME="OpenWhispr-${VERSION}-linux-amd64.deb"

WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
cd "$WORK"

echo "==> Downloading OpenWhispr ${VERSION}"
curl -fL -o "$DEB_NAME" "$BASE/$DEB_NAME"
curl -fsSL -o latest-linux.yml "$BASE/latest-linux.yml"

echo "==> Verifying checksum"
EXPECTED=$(awk -v f="$DEB_NAME" '$0 ~ "url: "f {getline; print $2}' latest-linux.yml)
ACTUAL=$(openssl dgst -sha512 -binary "$DEB_NAME" | base64 -w0)
if [ -z "$EXPECTED" ] || [ "$EXPECTED" != "$ACTUAL" ]; then
  echo "ABORTING: checksum mismatch"; exit 1
fi
echo "    OK"

if apt-get -s install "./$DEB_NAME" wl-clipboard 2>&1 | grep -q '^Remv'; then
  echo "ABORTING: apt would remove packages"; exit 1
fi

sudo apt-get install -y "./$DEB_NAME" wl-clipboard
echo uinput | sudo tee /etc/modules-load.d/uinput.conf >/dev/null

echo
echo "Done. LOG OUT and back in, then open OpenWhispr from the app menu."
echo "Note: 'wtype' is not needed on KDE (KWin doesn't offer the protocol it uses); ydotool is used instead."
