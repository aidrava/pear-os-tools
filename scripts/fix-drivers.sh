#!/usr/bin/env bash
# Installs missing drivers/firmware + KDE settings modules, applies pending updates.
# Also installs the command-line tools the pearOS Settings app calls but doesn't depend on.
# Aborts before changing anything if apt would REMOVE any package.
set -euo pipefail

PKGS=(
  # --- Drivers / firmware ---
  intel-microcode              # CPU microcode security & stability fixes (needs reboot)
  firmware-sof-signed          # Intel audio DSP firmware
  libspa-0.2-bluetooth         # Bluetooth headphones/speakers audio in PipeWire
  thermald                     # Intel thermal management (less throttling/overheating)
  fwupd                        # BIOS/device firmware updates via LVFS; installs nothing by itself
  vainfo                       # verify hardware video acceleration

  # --- Missing System Settings pages ---
  kde-config-screenlocker      # Screen Locking
  kde-config-sddm              # Login Screen (SDDM)
  kde-config-plymouth          # Boot Splash Screen
  kinfocenter                  # About this System / Energy / hardware info
  plasma-disks smartmontools nvme-cli   # Disk health (SMART) monitoring
  plasma-firewall ufw          # Firewall page (ufw is installed but NOT enabled)
  kde-config-flatpak           # Flatpak permissions
  kgamma                       # Display gamma
  kwalletmanager               # KDE Wallet page
  libpam-kwallet5              # auto-unlock wallet at login
  kio-extras                   # Trash, Proxy, Network, SMB settings + thumbnails
  kde-config-gtk-style-preview # GTK app style previews
  plasma-systemmonitor         # System Monitor

  # --- Tools the pearOS Settings app calls but were missing ---
  libkf5config-bin             # kwriteconfig5/kreadconfig5: Lock Screen password toggle, fonts, time format, privacy
  pulseaudio-utils             # pactl: Sound page (volume, output/input device)
  baloo6                       # balooctl6: Spotlight/file search page
  imagemagick                  # convert: wallpaper thumbnails
  qdbus-qt5                    # qdbus: Log Out, Lock, clear recent activity
  systemd-timesyncd            # Date & Time "Set automatically"
)

echo "==> Disabling broken VS Code apt repo if present (its URL 404s and blocks ALL updates)"
if [ -f /etc/apt/sources.list.d/vscode.sources ] && grep -q '^URIs: https://microsoft.com' /etc/apt/sources.list.d/vscode.sources; then
  sudo mv /etc/apt/sources.list.d/vscode.sources /etc/apt/sources.list.d/vscode.sources.disabled
fi

echo "==> Refreshing package lists"
sudo apt-get update

echo "==> Safety check (simulation)"
SIM=$( { apt-get -s install "${PKGS[@]}"; apt-get -s full-upgrade; } 2>&1 )
if grep -q '^Remv' <<<"$SIM"; then
  echo "ABORTING: apt would remove these packages:"; grep '^Remv' <<<"$SIM"; exit 1
fi
if grep -q '^E:' <<<"$SIM"; then
  echo "ABORTING: apt reported errors:"; grep '^E:' <<<"$SIM"; exit 1
fi
echo "    OK - nothing will be removed"

echo "==> Installing missing drivers and settings modules"
sudo apt-get install -y "${PKGS[@]}"

echo "==> Applying pending updates"
sudo apt-get full-upgrade -y

echo "==> Turning on automatic time sync"
sudo timedatectl set-ntp true

echo "==> Enabling thermald"
sudo systemctl enable --now thermald

echo "==> Restarting audio so Bluetooth audio becomes available"
systemctl --user restart wireplumber pipewire pipewire-pulse || true

echo "==> Verifying"
sudo apt-get check && sudo dpkg --audit && echo "    package database healthy"
vainfo 2>&1 | grep -E "Driver version|VAProfileH264" | head -2 || true

echo
echo "Done. REBOOT to load the new CPU microcode and refresh System Settings."
