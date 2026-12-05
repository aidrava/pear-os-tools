# pear-os-tools

Fixes and small tools for **pearOS Goldwing 26.x** (Debian testing + KDE Plasma 6 on Wayland).

Every script that installs packages first does a dry run with apt and **stops if anything would be removed**.

## scripts/ (fallback)

PearTools' **Setup** tab does all of this with on/off switches. These scripts are the same fixes for running from a terminal, for example if the app won't start.

| Script | What it does | Needs sudo |
|---|---|---|
| `fix-drivers.sh` | Installs missing firmware and drivers (Intel microcode, SOF audio, Bluetooth audio, thermald, fwupd), the missing KDE settings pages, and the command-line tools the pearOS Settings app calls but doesn't depend on (`kwriteconfig5`, `pactl`, `balooctl6`, `qdbus`, `convert`, time sync). Turns off a broken VS Code apt source that blocks all updates, then applies pending updates. | yes |
| `fix-pafari-video.sh` | Installs the GStreamer codecs Pafari (WebKit) needs to play YouTube. | yes |
| `install-openwhispr.sh` | Installs [OpenWhispr](https://github.com/OpenWhispr/openwhispr), a free open-source alternative to Wispr Flow. Checks the download against the release checksum. Use it with a free Groq API key for cloud transcription. | yes |
| `chrome-gestures-pearid.sh` | Replaces Chromium with Google Chrome, installs `libinput-tools` and `libsecret-tools`, and fixes `~/.config/systemd` being owned by root, which breaks Screen Time and user services. | yes |
| `install-gestures.sh` | Mac-style three-finger swipes on KDE Wayland: up = Overview, down = Show Desktop, left/right = switch desktops. Runs `pear-gestures` as a user service. | no |

Log out and back in after `install-openwhispr.sh` and `chrome-gestures-pearid.sh`. Both depend on membership in the `input` group.

## PearTools/

One GTK 4 / libadwaita app with five tabs:

- **Settings** has working versions of pearOS Settings pages that don't apply on Plasma 6 / Wayland:
  - **Date & Time**: automatic time, time zone (searchable), manual date and time. Uses systemd's `timedate1` service with the normal password prompt.
  - **Clock**: 24-hour time and seconds. Updates the PearClock menu-bar clock right away, plus KDE and GTK apps. (pearOS Settings writes a KDE 5 key the clock never reads.)
  - **Keyboard Layouts**: add, remove and reorder layouts. Written to KWin's `kxkbrc` and reloaded at once. (pearOS Settings uses `localectl`/`setxkbmap`, which KWin on Wayland ignores.)
  - **Login & Lock Screen**: automatic login on/off, auto-lock and its delay, lock after sleep.
  - **Computer Name**: renames the computer and keeps `/etc/hosts` in step, so `sudo` doesn't stall.
  - **Privacy**: remember recent files on/off, and clearing the recent files list.
- **Setup** scans your hardware (CPU, graphics, Wi‑Fi, Bluetooth, audio, touchpad) and system, then lists every fix that applies: drivers and firmware for your exact hardware, missing Settings pages, pending updates, time sync, KDE Wallet, video codecs, fonts, Chrome, OpenWhispr, gestures and more. Each fix shows whether it's applied, recommended or optional, and you switch it on or off. Changes run together after one password prompt, with a live log. Every package change is checked with an apt dry run first and skipped if it would remove anything else. Driver and firmware fixes can't be undone from the app, because removing them can break hardware.
- **Cleaner** scans for junk and cleans it: Trash, thumbnails, app caches, old temp files, npm/pip caches, leftover Chromium data, and (after a password prompt) apt package files, journal logs older than 2 weeks, and old snap versions. It skips caches of apps and services that are running, never follows symlinks, only deletes inside the junk folders it knows about, and asks before cleaning.
- **Drives** lists every drive and partition with free space. You can open, mount, unmount or rename each one (like renaming a drive in Windows). The root filesystem is listed too. Drives plugged in later appear automatically.
- **Account** shows your profile picture and signs you in to Pear ID. Click the picture to change it. It's cropped to a square and saved locally as `~/.face.icon` and `~/.face`, and set for your user through AccountsService. The previous picture is kept once in `~/.local/share/peartools/face-original.png`. Pear ID has no picture upload, so it isn't synced. Your Pear ID login is stored where pearOS Settings looks for it (KDE Wallet, `service=pearid key=token`) with the same device ID, so Settings is signed in too. Unlike the pearOS sign-in script, the password is sent as proper JSON (so passwords with `"` or `\` work) and never appears on a command line. Uploading your installed-apps list to Pear ID is optional and off by default.

```
./PearTools/install.sh            # installs for your user + passwordless mount rule (sudo)
./PearTools/install.sh --no-sudo  # skip the mount rule
```

Open **PearTools** from the app menu, or right-click in Files and choose **Scripts → Rename Drive**. The mount rule (`50-pear-udisks-mount.rules`) lets admin users in the active session mount and unmount internal drives without a password. Renaming still asks for one.

## Known pearOS issues these work around

- Pear Intelligence (Piri) can't run: `piri-voice` isn't shipped in any package.
- Turning off auto-login in Settings doesn't work: the app writes `User=` but looks for `AutoLogin=`.
- The 12/24-hour switch in Settings writes `kwriteconfig5 [Locale] TimeFormat`, which the PearClock widget doesn't read.
- Keyboard layouts set in Settings don't apply on Wayland (`localectl`/`setxkbmap` instead of `kxkbrc`).
- The recent files switch in Settings writes a KDE 5 key that Plasma 6 ignores.
- Pear ID sign-in in Settings breaks for passwords containing `"` or `\`, and passes the password on the command line.
- KDE Wallet is disabled by default. Apps like VS Code, Chromium and Pafari then can't store sign-ins.
