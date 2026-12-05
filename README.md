<p align="center">
  <img src="docs/icon.png" width="128" height="128" alt="PearTools icon">
</p>

<h1 align="center">PearTools</h1>

<p align="center">
  Settings that actually apply, hardware fixes, a junk cleaner, drive management and Pear ID sign-in for
  <b>pearOS Goldwing 26.x</b> (Debian testing + KDE Plasma 6 on Wayland).
</p>

<p align="center">
  <img src="docs/screenshots/settings.png" width="420" alt="Settings tab">
  <img src="docs/screenshots/setup.png" width="420" alt="Setup tab">
</p>

## Install

```
git clone https://github.com/aidrava/pear-os-tools.git
cd pear-os-tools
./PearTools/install.sh            # installs for your user + passwordless mount rule (sudo)
./PearTools/install.sh --no-sudo  # same, without the mount rule
```

Then open **PearTools** from the app menu. It installs into your home folder (`~/.local/share/peartools`), and the only system change is the optional mount rule.

## What's inside

### Settings

Working versions of pearOS Settings pages that don't apply on Plasma 6 / Wayland:

- **Date & Time**: automatic time, a searchable time zone list, and setting the date and time by hand. Uses systemd's `timedate1` service with the normal password prompt.
- **Clock**: 24-hour time and seconds. Updates the menu-bar clock right away, plus KDE and GTK apps.
- **Keyboard Layouts**: add, remove and reorder up to four layouts. They apply at once, no logout needed.
- **Login & Lock Screen**: automatic login on/off, auto-lock and its delay, and lock after sleep.
- **Computer Name**: renames the computer and keeps `/etc/hosts` in step, so `sudo` doesn't stall.
- **Privacy**: remember recent files on/off, and clear the recent files list.

### Setup

Scans your hardware (CPU, graphics, Wi‑Fi, Bluetooth, audio, touchpad) and system, then lists every fix that applies: drivers and firmware for your exact hardware, missing Settings pages, pending updates, time sync, KDE Wallet, video codecs for Pafari, fonts, Google Chrome, OpenWhispr dictation, Mac-style three-finger gestures and more.

Each fix shows whether it's applied, recommended or optional, and you switch it on or off. Changes run together after one password prompt, with a live log. Every package change is checked with an apt dry run first and skipped if it would remove anything else. Driver and firmware fixes can't be undone from the app, because removing them can break hardware.

### Cleaner

<img src="docs/screenshots/cleaner.png" width="420" align="right" alt="Cleaner tab">

Finds and cleans junk: Trash, thumbnails, app caches, old temp files, npm/pip caches, leftover Chromium data and, after a password prompt, apt package files, journal logs older than two weeks and old snap versions.

It skips the caches of apps that are running, never follows symlinks, only deletes inside the junk folders it knows about, and asks before cleaning.

<br clear="right">

### Drives

<img src="docs/screenshots/drives.png" width="420" align="right" alt="Drives tab">

Lists every drive and partition with its free space, including the system drive. Open, mount, unmount or rename any of them, the way you'd rename a drive in Windows. Drives you plug in later appear automatically.

You can also right-click in Files and choose **Scripts → Rename Drive**. With the mount rule installed, admin users can mount internal drives without a password. Renaming still asks for one.

<br clear="right">

### Account

<img src="docs/screenshots/account.png" width="420" align="right" alt="Account tab">

Your profile picture and Pear ID.

- **Profile picture**: click it to choose an image. It's cropped to a square and used for your account, the lock screen and the pearOS login screen. The first picture it replaces is kept in `~/.local/share/peartools/`. Pictures stay on your computer, because Pear ID has no picture upload.
- **Pear ID**: signs you in the same way pearOS Settings does, so Settings is signed in too. Your password is sent safely (passwords containing `"` or `\` work) and never appears on a command line. Sharing your installed-apps list with Pear ID is optional and off by default.

<br clear="right">

## Terminal fallback

The `scripts/` folder has the main Setup fixes as shell scripts, for when the app can't start.

## Known pearOS issues PearTools works around

- Turning off auto-login in Settings doesn't work: Settings writes `User=` but removes `AutoLogin=`.
- The 12/24-hour switch in Settings writes a KDE 5 setting the menu-bar clock doesn't read.
- Keyboard layouts set in Settings don't apply on Wayland (`localectl`/`setxkbmap` instead of KWin's `kxkbrc`).
- The recent files switch in Settings writes a KDE 5 setting that Plasma 6 ignores.
- Pear ID sign-in in Settings breaks for passwords containing `"` or `\`, and passes the password on the command line.
- KDE Wallet is off by default, so apps like VS Code, Chrome and Pafari can't store sign-ins.
- Pear Intelligence (Piri) can't run: `piri-voice` isn't shipped in any package.
- `/usr/share/extras`, which holds the login screen picture and several pearOS apps, is writable by every user. PearTools uses this to update the login picture without a password, but leaves the permissions alone because pearOS Settings relies on them.
