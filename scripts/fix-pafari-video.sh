#!/usr/bin/env bash
# Installs the GStreamer video/audio codecs Pafari (WebKit) needs for YouTube.
set -euo pipefail
PKGS=(gstreamer1.0-libav gstreamer1.0-plugins-bad gstreamer1.0-plugins-ugly
      gstreamer1.0-gl gstreamer1.0-pipewire gstreamer1.0-pulseaudio
      gstreamer1.0-alsa gstreamer1.0-tools)

if apt-get -s install "${PKGS[@]}" 2>&1 | grep -q '^Remv'; then
  echo "ABORTING: apt would remove packages"; exit 1
fi
sudo apt-get install -y "${PKGS[@]}"

echo "==> Codec check"
for e in avdec_h264 avdec_vp9 av1dec opusdec matroskademux qtdemux; do
  gst-inspect-1.0 "$e" >/dev/null 2>&1 && echo "  ok  $e" || echo "  MISSING $e"
done
rm -rf ~/.cache/gstreamer-1.0
echo "Done. Close Pafari completely and reopen it."
