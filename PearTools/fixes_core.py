"""PearTools setup logic: scan hardware + system state, then apply or undo fixes.

Each Fix knows:
  * whether it's relevant on this machine and whether it's recommended,
  * whether it's already applied,
  * the root shell commands to apply / undo it (run together in one pkexec call),
  * optional user-level Python steps to apply / undo it.

Safety:
  * Package installs are simulated first and skipped if apt would remove anything.
  * Package removals are simulated first and skipped if apt would remove anything
    beyond the fix's own packages.
  * Driver/firmware fixes can't be undone here (removing firmware can break hardware).
"""
import glob
import json
import os
import pwd
import re
import shlex
import shutil
import subprocess

HOME = os.path.expanduser("~")
USER = pwd.getpwuid(os.getuid()).pw_name

OPENWHISPR_VERSION = "1.12.2"
POLKIT_RULE = "/etc/polkit-1/rules.d/50-pear-udisks-mount.rules"
POLKIT_RULE_TEXT = """// Installed by PearTools: admin users in the active local session can mount and
// unmount internal drives without a password. Renaming/formatting still ask.
polkit.addRule(function(action, subject) {
    var allowed = [
        "org.freedesktop.udisks2.filesystem-mount",
        "org.freedesktop.udisks2.filesystem-mount-system",
        "org.freedesktop.udisks2.filesystem-unmount-others",
        "org.freedesktop.udisks2.encrypted-unlock",
        "org.freedesktop.udisks2.encrypted-unlock-system",
        "org.freedesktop.udisks2.power-off-drive",
        "org.freedesktop.udisks2.eject-media"
    ];
    if (allowed.indexOf(action.id) >= 0 && subject.local && subject.active &&
        subject.isInGroup("sudo")) {
        return polkit.Result.YES;
    }
});
"""


# ------------------------------------------------------------------ helpers
def run(cmd, timeout=30):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def installed_set():
    out = run(["dpkg-query", "-W", "-f=${Package} ${db:Status-Status}\n"], timeout=60)
    return {l.split()[0] for l in out.splitlines() if l.endswith(" installed")}


def available(pkgs):
    """Subset of pkgs that apt can install."""
    pkgs = list(dict.fromkeys(pkgs))
    if not pkgs:
        return set()
    out = run(["apt-cache", "policy", *pkgs], timeout=60)
    ok, cur = set(), None
    for line in out.splitlines():
        if line and not line.startswith(" ") and line.endswith(":"):
            cur = line[:-1]
        elif "Candidate:" in line and cur and "(none)" not in line:
            ok.add(cur)
    return ok


def kread(file, group, key, default=""):
    out = run(["kreadconfig6", "--file", file, "--group", group, "--key", key,
               "--default", default]).strip()
    return out or default


def kwrite(file, group, key, value):
    subprocess.run(["kwriteconfig6", "--file", file, "--group", group, "--key", key, value],
                   check=False)


# ----------------------------------------------------------------- hardware
def scan_hardware():
    hw = {"cpu": "", "cpu_vendor": "", "gpus": [], "net": [], "bt": [], "audio": [],
          "touchpad": False, "battery": False, "pci_vendors": set(), "usb_ids": set(),
          "sof": False}
    try:
        with open("/proc/cpuinfo") as f:
            for line in f:
                if line.startswith("vendor_id") and not hw["cpu_vendor"]:
                    hw["cpu_vendor"] = line.split(":", 1)[1].strip()
                elif line.startswith("model name") and not hw["cpu"]:
                    hw["cpu"] = line.split(":", 1)[1].strip()
    except OSError:
        pass
    lspci = run(["lspci", "-nnk"])
    block = None
    for line in lspci.splitlines():
        if line and not line[0].isspace():
            m = re.search(r"\[(\w{4})\]: (.+?) \[(\w{4}):(\w{4})\]", line)
            block = None
            if m:
                cls, name, ven = m.group(1), m.group(2), m.group(3)
                hw["pci_vendors"].add(ven)
                block = {"class": cls, "name": name, "vendor": ven}
                if cls.startswith("03"):
                    hw["gpus"].append(block)
                elif cls in ("0280", "0200"):
                    hw["net"].append(block)
                elif cls == "0403":
                    hw["audio"].append(block)
        elif block and "Kernel modules:" in line and "sof" in line:
            hw["sof"] = True
    for line in run(["lsusb"]).splitlines():
        m = re.search(r"ID (\w{4}):(\w{4}) (.*)", line)
        if m:
            hw["usb_ids"].add(m.group(1))
            if "bluetooth" in m.group(3).lower():
                hw["bt"].append({"name": m.group(3), "vendor": m.group(1)})
    if os.path.isdir("/sys/class/bluetooth") and os.listdir("/sys/class/bluetooth") and not hw["bt"]:
        hw["bt"].append({"name": "Bluetooth adapter", "vendor": ""})
    try:
        hw["touchpad"] = "touchpad" in open("/proc/bus/input/devices").read().lower()
    except OSError:
        pass
    hw["battery"] = bool(glob.glob("/sys/class/power_supply/BAT*"))
    return hw


def hardware_summary(hw):
    rows = [("Processor", hw["cpu"] or hw["cpu_vendor"] or "Unknown")]
    rows += [("Graphics", g["name"]) for g in hw["gpus"]]
    rows += [("Network", n["name"]) for n in hw["net"]]
    rows += [("Bluetooth", b["name"]) for b in hw["bt"]]
    rows += [("Audio", a["name"] + (" (Sound Open Firmware)" if hw["sof"] else ""))
             for a in hw["audio"]]
    if hw["touchpad"]:
        rows.append(("Touchpad", "Detected"))
    return rows


def driver_packages(hw):
    """[(package, reason)] for this hardware."""
    want = [("firmware-linux-nonfree", "General device firmware"),
            ("firmware-misc-nonfree", "General device firmware"),
            ("fwupd", "BIOS and device firmware updates")]
    if hw["cpu_vendor"] == "GenuineIntel":
        want += [("intel-microcode", "Intel CPU security fixes"),
                 ("thermald", "Intel thermal management")]
    elif hw["cpu_vendor"] == "AuthenticAMD":
        want.append(("amd64-microcode", "AMD CPU security fixes"))
    gv = {g["vendor"] for g in hw["gpus"]}
    if "8086" in gv:
        want += [("intel-media-va-driver-non-free", "Intel video acceleration"),
                 ("vainfo", "Check video acceleration")]
    if "1002" in gv:
        want += [("firmware-amd-graphics", "AMD graphics firmware"),
                 ("mesa-va-drivers", "AMD video acceleration"), ("vainfo", "Check video acceleration")]
    vendors = hw["pci_vendors"] | hw["usb_ids"]
    if "10ec" in vendors or "0bda" in vendors:
        want.append(("firmware-realtek", "Realtek Wi‑Fi / Ethernet / Bluetooth firmware"))
    if any(n["vendor"] == "8086" and n["class"] == "0280" for n in hw["net"]) or "8087" in hw["usb_ids"]:
        want.append(("firmware-iwlwifi", "Intel Wi‑Fi / Bluetooth firmware"))
    if "168c" in vendors:
        want.append(("firmware-atheros", "Atheros Wi‑Fi firmware"))
    if "14e4" in vendors:
        want.append(("firmware-brcm80211", "Broadcom Wi‑Fi firmware"))
    if hw["sof"]:
        want.append(("firmware-sof-signed", "Intel audio DSP firmware"))
    if hw["bt"]:
        want.append(("libspa-0.2-bluetooth", "Bluetooth headphones/speakers audio"))
    seen, out = set(), []
    for p, r in want:
        if p not in seen:
            seen.add(p)
            out.append((p, r))
    return out


# --------------------------------------------------------------------- fixes
class Fix:
    category = "System"
    revertible = True
    oneshot = False          # an action rather than an on/off state
    recommended = True

    def __init__(self, ctx):
        self.ctx = ctx       # shared scan results

    # override
    id = ""
    title = ""
    description = ""

    def relevant(self):
        return True

    def applied(self):
        return False

    def detail(self):
        return ""

    def root_apply(self):
        return []

    def root_revert(self):
        return []

    def user_apply(self):
        pass

    def user_revert(self):
        pass


class PackageFix(Fix):
    packages = []            # list of package names (override or compute)

    def pkgs(self):
        return [p for p in self.packages if p in self.ctx["available"] or p in self.ctx["installed"]]

    def missing(self):
        return [p for p in self.pkgs() if p not in self.ctx["installed"]]

    def applied(self):
        return bool(self.pkgs()) and not self.missing()

    def relevant(self):
        return bool(self.pkgs())

    def detail(self):
        m = self.missing()
        return f"Will install: {', '.join(m)}" if m else f"Installed: {', '.join(self.pkgs())}"

    def root_apply(self):
        return [f"safe_install {' '.join(map(shlex.quote, self.missing()))}"] if self.missing() else []

    def root_revert(self):
        have = [p for p in self.pkgs() if p in self.ctx["installed"]]
        return [f"safe_remove {' '.join(map(shlex.quote, have))}"] if have else []


class Drivers(PackageFix):
    id, category = "drivers", "Drivers & hardware"
    title = "Drivers and firmware for this computer"
    revertible = False

    @property
    def description(self):
        return "Chosen from the hardware scan. " + "; ".join(
            sorted({r for p, r in self.ctx["drivers"] if p in self.missing()})) if self.missing() \
            else "Everything your hardware needs is installed."

    @property
    def packages(self):
        return [p for p, _ in self.ctx["drivers"]]


class KdeSettingsPages(PackageFix):
    id, category = "kde-pages", "System Settings"
    title = "Missing System Settings pages"
    description = ("Screen Locking, Login Screen, Boot Splash, About this System, Disk health, "
                   "Firewall, Flatpak, Gamma, KDE Wallet, Trash/Proxy/Network, System Monitor")
    packages = ["kde-config-screenlocker", "kde-config-sddm", "kde-config-plymouth", "kinfocenter",
                "plasma-disks", "smartmontools", "nvme-cli", "plasma-firewall", "ufw",
                "kde-config-flatpak", "kgamma", "kwalletmanager", "libpam-kwallet5", "kio-extras",
                "kde-config-gtk-style-preview", "plasma-systemmonitor"]

    def relevant(self):
        return "plasma-workspace" in self.ctx["installed"] and super().relevant()


class PearSettingsTools(PackageFix):
    id, category = "pear-settings", "System Settings"
    title = "Tools the pearOS Settings app needs"
    description = ("Fixes Sound, Lock Screen password, fonts, time format, file search, "
                   "wallpaper thumbnails and Log Out pages in pearOS Settings")
    packages = ["libkf5config-bin", "pulseaudio-utils", "baloo6", "imagemagick", "qdbus-qt5"]

    def relevant(self):
        return "system-settings" in self.ctx["installed"] and super().relevant()


class TimeSync(Fix):
    id, category = "timesync", "System Settings"
    title = "Set date and time automatically"
    description = "Installs the time-sync service so the clock stays correct"

    def applied(self):
        return ("systemd-timesyncd" in self.ctx["installed"] and
                "NTP=yes" in run(["timedatectl", "show", "-p", "NTP"]))

    def root_apply(self):
        cmds = []
        if "systemd-timesyncd" not in self.ctx["installed"]:
            cmds.append("safe_install systemd-timesyncd")
        return cmds + ["timedatectl set-ntp true"]

    def root_revert(self):
        return ["timedatectl set-ntp false"]


class BrokenVscodeRepo(Fix):
    id, category = "vscode-repo", "System Settings"
    title = "Turn off broken VS Code software source"
    description = "Its address doesn't exist, which makes every system update fail"
    path = "/etc/apt/sources.list.d/vscode.sources"

    def relevant(self):
        return os.path.exists(self.path) or os.path.exists(self.path + ".disabled")

    def applied(self):
        try:
            with open(self.path) as f:
                lines = [l.strip() for l in f]
        except OSError:
            return True
        return "URIs: https://microsoft.com" not in lines

    def root_apply(self):
        return [f"[ -f {self.path} ] && mv {self.path} {self.path}.disabled || true"]

    def root_revert(self):
        return [f"[ -f {self.path}.disabled ] && mv {self.path}.disabled {self.path} || true"]


class Updates(Fix):
    id, category = "updates", "System Settings"
    title = "Install pending updates"
    oneshot, revertible = True, False

    def applied(self):
        return self.ctx["upgradable"] == 0

    @property
    def description(self):
        n = self.ctx["upgradable"]
        return f"{n} update{'s' if n != 1 else ''} available" if n else "System is up to date"

    def root_apply(self):
        return ["safe_upgrade"]


class SystemdOwnership(Fix):
    id, category = "systemd-owner", "System Settings"
    title = "Repair your user services folder"
    description = "~/.config/systemd is owned by root, which breaks Screen Time and background services"
    oneshot, revertible = True, False

    def relevant(self):
        p = os.path.join(HOME, ".config/systemd")
        try:
            bad = os.stat(p).st_uid != os.getuid()
        except OSError:
            return False
        return bad

    def root_apply(self):
        return [f"chown -R {shlex.quote(USER)}:{shlex.quote(USER)} {shlex.quote(os.path.join(HOME, '.config/systemd'))}"]


class MountRule(Fix):
    id, category = "mount-rule", "Drives"
    title = "Mount drives without a password"
    description = "Admin users can mount and unmount internal drives without a password prompt"

    def applied(self):
        r = subprocess.run(["pkcheck", "--action-id", "org.freedesktop.udisks2.filesystem-mount-system",
                            "--process", str(os.getpid())], capture_output=True)
        return r.returncode == 0

    def root_apply(self):
        return [f"install -Dm644 /dev/stdin {POLKIT_RULE} <<'PEAR_RULE'\n{POLKIT_RULE_TEXT}PEAR_RULE"]

    def root_revert(self):
        return [f"rm -f {POLKIT_RULE}"]


class PafariCodecs(PackageFix):
    id, category = "pafari", "Apps"
    title = "YouTube and video in Pafari"
    description = "Video codecs (H.264, VP9, AV1, Opus) the Pafari browser needs"
    packages = ["gstreamer1.0-libav", "gstreamer1.0-plugins-bad", "gstreamer1.0-plugins-ugly",
                "gstreamer1.0-gl", "gstreamer1.0-pipewire", "gstreamer1.0-pulseaudio",
                "gstreamer1.0-alsa", "gstreamer1.0-tools"]

    def relevant(self):
        return "pafari" in self.ctx["installed"] and super().relevant()


class Fonts(Fix):
    id, category = "fonts", "Apps"
    title = "Indian languages and emoji"
    description = "Fonts for Hindi, Bengali, Tamil, Telugu and more, plus color emoji (no more boxes)"
    packages = ["fonts-noto-core", "fonts-noto-color-emoji"]

    def applied(self):
        hi = run(["fc-list", ":lang=hi", "family"]).strip()
        emoji = "emoji" in run(["fc-match", "emoji"]).lower()
        return bool(hi) and emoji

    def root_apply(self):
        miss = [p for p in self.packages if p not in self.ctx["installed"]]
        return [f"safe_install {' '.join(miss)}"] if miss else []

    def root_revert(self):
        have = [p for p in self.packages if p in self.ctx["installed"]]
        return [f"safe_remove {' '.join(have)}"] if have else []

    def user_revert(self):
        shutil.rmtree(os.path.join(HOME, ".local/share/fonts/noto-core"), ignore_errors=True)
        subprocess.run(["fc-cache", "-f"], capture_output=True)


class Chrome(Fix):
    id, category = "chrome", "Apps"
    title = "Use Google Chrome instead of Chromium"
    description = "Google account sign-in and sync only work in Chrome. Chromium is removed; its data is kept."
    recommended = False

    def relevant(self):
        return "chromium" in self.ctx["installed"] or "google-chrome-stable" in self.ctx["installed"]

    def applied(self):
        return "google-chrome-stable" in self.ctx["installed"] and "chromium" not in self.ctx["installed"]

    def root_apply(self):
        cmds = []
        if "google-chrome-stable" not in self.ctx["installed"]:
            cmds += ['T=$(mktemp -d) && curl -fsSL -o "$T/chrome.deb" '
                     'https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb && '
                     'safe_install "$T/chrome.deb"; rc=$?; rm -rf "$T"; [ $rc -eq 0 ]']
        if "chromium" in self.ctx["installed"]:
            cmds.append("pkill -x chromium || true; safe_remove chromium chromium-common")
        return cmds

    def root_revert(self):
        return ["safe_install chromium && safe_remove google-chrome-stable"]


class ChromeMacButtons(Fix):
    id, category = "chrome-buttons", "Look & feel"
    title = "Mac-style window buttons in Chrome"
    description = "Chrome uses the pearOS GTK theme (red, yellow, green buttons). Close Chrome first."
    prefs = os.path.join(HOME, ".config/google-chrome/Default/Preferences")

    def relevant(self):
        return os.path.exists(self.prefs)

    def _load(self):
        with open(self.prefs) as f:
            return json.load(f)

    def applied(self):
        try:
            return self._load().get("extensions", {}).get("theme", {}).get("system_theme") == 1
        except (OSError, ValueError):
            return False

    def _set(self, value):
        if run(["pgrep", "-x", "chrome"]).strip():
            raise RuntimeError("Close Chrome completely first (including background apps).")
        d = self._load()
        t = d.setdefault("extensions", {}).setdefault("theme", {})
        t["system_theme"] = value
        if value == 1:
            t["id"] = ""
        with open(self.prefs, "w") as f:
            json.dump(d, f, separators=(",", ":"))

    def user_apply(self):
        self._set(1)

    def user_revert(self):
        self._set(0)


class EditorTitleBars(Fix):
    id, category = "editor-titlebar", "Look & feel"
    title = "Mac-style window buttons in VS Code"
    description = "VS Code and Antigravity IDE use the system title bar. Restart them afterwards."
    paths = [os.path.join(HOME, ".config/Code/User/settings.json"),
             os.path.join(HOME, ".config/Antigravity IDE/User/settings.json")]

    def targets(self):
        return [p for p in self.paths if os.path.isdir(os.path.dirname(os.path.dirname(p)))]

    def relevant(self):
        return bool(self.targets())

    def _read(self, p):
        try:
            with open(p) as f:
                txt = f.read().strip()
            return json.loads(txt) if txt else {}
        except FileNotFoundError:
            return {}

    def applied(self):
        try:
            return all(self._read(p).get("window.titleBarStyle") == "native" for p in self.targets())
        except ValueError:
            return False

    def _set(self, native):
        for p in self.targets():
            try:
                d = self._read(p)
            except ValueError:
                raise RuntimeError(f"{p} has comments or errors; edit it by hand.")
            if native:
                d["window.titleBarStyle"] = "native"
            else:
                d.pop("window.titleBarStyle", None)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w") as f:
                json.dump(d, f, indent=4)

    def user_apply(self):
        self._set(True)

    def user_revert(self):
        self._set(False)


class Gestures(Fix):
    id, category = "gestures", "Look & feel"
    title = "Mac-style three-finger swipes"
    description = "Up: all windows · Down: desktop · Left/Right: switch desktops. Log out and in after enabling."
    bin = os.path.join(HOME, ".local/bin/pear-gestures")
    unit = os.path.join(HOME, ".config/systemd/user/pear-gestures.service")

    def relevant(self):
        return self.ctx["hw"]["touchpad"] and os.environ.get("XDG_SESSION_TYPE") == "wayland"

    def applied(self):
        return (os.path.exists(self.bin) and
                run(["systemctl", "--user", "is-enabled", "pear-gestures"]).strip() == "enabled")

    def root_apply(self):
        cmds = []
        if "libinput-tools" not in self.ctx["installed"]:
            cmds.append("safe_install libinput-tools")
        if "input" not in run(["id", "-nG", USER]).split():
            cmds.append(f"usermod -aG input {shlex.quote(USER)}")
        return cmds

    def user_apply(self):
        here = os.path.dirname(os.path.realpath(__file__))
        src = os.path.join(here, "pear-gestures")
        os.makedirs(os.path.dirname(self.bin), exist_ok=True)
        shutil.copyfile(src, self.bin)
        os.chmod(self.bin, 0o755)
        os.makedirs(os.path.dirname(self.unit), exist_ok=True)
        shutil.copyfile(os.path.join(here, "pear-gestures.service"), self.unit)
        if int(run(["qdbus6", "org.kde.KWin", "/VirtualDesktopManager",
                    "org.kde.KWin.VirtualDesktopManager.count"]).strip() or 3) < 2:
            for i in (1, 2):
                run(["qdbus6", "org.kde.KWin", "/VirtualDesktopManager",
                     "org.kde.KWin.VirtualDesktopManager.createDesktop", str(i), f"Desktop {i + 1}"])
        run(["systemctl", "--user", "daemon-reload"])
        run(["systemctl", "--user", "enable", "--now", "pear-gestures.service"])

    def user_revert(self):
        run(["systemctl", "--user", "disable", "--now", "pear-gestures.service"])
        for p in (self.unit, self.bin):
            try:
                os.unlink(p)
            except OSError:
                pass
        run(["systemctl", "--user", "daemon-reload"])


class OpenWhispr(Fix):
    id, category = "openwhispr", "Apps"
    title = "OpenWhispr voice dictation"
    description = ("Free Wispr Flow alternative: press Ctrl+Super, speak, text appears. "
                   "Use with a free Groq key. Log out and in after installing.")
    recommended = False

    def applied(self):
        return "open-whispr" in self.ctx["installed"]

    def root_apply(self):
        v = OPENWHISPR_VERSION
        base = f"https://github.com/OpenWhispr/openwhispr/releases/download/v{v}"
        deb = f"OpenWhispr-{v}-linux-amd64.deb"
        return [f'''T=$(mktemp -d); cd "$T" && curl -fsSL -o {deb} {base}/{deb} && curl -fsSL -o l.yml {base}/latest-linux.yml && \\
  E=$(awk -v f="{deb}" '$0 ~ "url: "f {{getline; print $2}}' l.yml) && A=$(openssl dgst -sha512 -binary {deb} | base64 -w0) && \\
  if [ -n "$E" ] && [ "$E" = "$A" ]; then echo "checksum ok"; safe_install ./{deb} wl-clipboard; else echo "checksum mismatch"; false; fi; rc=$?; cd /; rm -rf "$T"; \\
  echo uinput > /etc/modules-load.d/uinput.conf; [ $rc -eq 0 ]''']

    def root_revert(self):
        return ["safe_remove open-whispr"]


class KdeWallet(Fix):
    id, category = "wallet", "Accounts & passwords"
    title = "Keep sign-ins in apps (KDE Wallet)"
    description = ("VS Code, Pafari, Pear ID and others store sign-ins here. A one-time window may ask "
                   "you to create a wallet: leave the password empty so it never asks again.")

    def applied(self):
        return kread("kwalletrc", "Wallet", "Enabled", "true") == "true"

    def root_apply(self):
        return [] if "libsecret-tools" in self.ctx["installed"] else ["safe_install libsecret-tools"]

    def user_apply(self):
        kwrite("kwalletrc", "Wallet", "Enabled", "true")
        kwrite("kwalletrc", "Wallet", "Use One Wallet", "true")
        kwrite("kwalletrc", "Wallet", "Close When Idle", "false")
        kwrite("kwalletrc", "org.freedesktop.secrets", "apiEnabled", "true")
        run(["pkill", "-x", "kwalletd6"])

    def user_revert(self):
        kwrite("kwalletrc", "Wallet", "Enabled", "false")
        run(["pkill", "-x", "kwalletd6"])


class NoLockPassword(Fix):
    id, category = "no-lock", "Accounts & passwords"
    title = "Don't lock the screen automatically"
    description = "No password after idle or waking from sleep. Locking by hand still asks for it."
    recommended = False

    def applied(self):
        return (kread("kscreenlockerrc", "Daemon", "Autolock", "true") == "false" and
                kread("kscreenlockerrc", "Daemon", "LockOnResume", "true") == "false")

    def _set(self, v):
        kwrite("kscreenlockerrc", "Daemon", "Autolock", v)
        kwrite("kscreenlockerrc", "Daemon", "LockOnResume", v)
        run(["qdbus6", "org.freedesktop.ScreenSaver", "/ScreenSaver", "org.kde.screensaver.configure"])

    def user_apply(self):
        self._set("false")

    def user_revert(self):
        self._set("true")


class AdminPath(Fix):
    id, category = "admin-path", "Accounts & passwords"
    title = "Let Settings find admin tools"
    description = "Fixes Change Password and other Settings actions that use tools in /usr/sbin. Log out and in after."
    path = os.path.join(HOME, ".config/environment.d/90-sbin-path.conf")

    def applied(self):
        return os.path.exists(self.path)

    def user_apply(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path, "w") as f:
            f.write("PATH=${PATH}:/usr/sbin:/sbin\n")

    def user_revert(self):
        try:
            os.unlink(self.path)
        except OSError:
            pass


FIX_CLASSES = [Drivers, Updates, BrokenVscodeRepo, SystemdOwnership, KdeSettingsPages,
               PearSettingsTools, TimeSync, MountRule, KdeWallet, AdminPath, NoLockPassword,
               PafariCodecs, Fonts, Chrome, OpenWhispr, Gestures, ChromeMacButtons, EditorTitleBars]
CATEGORY_ORDER = ["Drivers & hardware", "System Settings", "Drives", "Accounts & passwords",
                  "Apps", "Look & feel", "System"]


def scan():
    """Return (hardware summary rows, [relevant Fix objects])."""
    hw = scan_hardware()
    drivers = driver_packages(hw)
    all_pkgs = [p for p, _ in drivers]
    for cls in FIX_CLASSES:
        if issubclass(cls, PackageFix) and cls is not Drivers:
            all_pkgs += cls.packages
    all_pkgs += Fonts.packages + ["systemd-timesyncd", "libinput-tools", "libsecret-tools"]
    upg = run(["apt", "list", "--upgradable"], timeout=60)
    ctx = {"hw": hw, "drivers": drivers, "installed": installed_set(),
           "available": available(all_pkgs),
           "upgradable": sum(1 for l in upg.splitlines() if "[upgradable" in l)}
    fixes = []
    for cls in FIX_CLASSES:
        f = cls(ctx)
        try:
            if f.relevant():
                f.is_applied = bool(f.applied())
                fixes.append(f)
        except Exception:  # a broken check shouldn't hide the rest
            continue
    return hardware_summary(hw), fixes


ROOT_PREAMBLE = r'''#!/bin/bash
# Generated by PearTools. Runs as root through pkexec.
set -u
export DEBIAN_FRONTEND=noninteractive LC_ALL=C
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
APT_UPDATED=0
apt_update_once() { [ $APT_UPDATED -eq 1 ] || { apt-get update -q || true; APT_UPDATED=1; }; }
safe_install() {
  apt_update_once
  local out; out=$(apt-get -s install "$@" 2>&1) || { echo "$out" | tail -3; return 1; }
  if echo "$out" | grep -q '^Remv'; then
    echo "SKIPPED: installing would remove: $(echo "$out" | awk '/^Remv/{print $2}' | tr '\n' ' ')"; return 1
  fi
  apt-get install -y -q "$@"
}
safe_remove() {
  local out extra; out=$(apt-get -s remove "$@" 2>&1) || { echo "$out" | tail -3; return 1; }
  extra=$(echo "$out" | awk '/^Remv/{print $2}' | grep -vxF -f <(printf '%s\n' "$@") || true)
  if [ -n "$extra" ]; then echo "SKIPPED: would also remove: $(echo $extra)"; return 1; fi
  apt-get remove -y -q "$@"
}
safe_upgrade() {
  apt_update_once
  local out; out=$(apt-get -s full-upgrade 2>&1)
  if echo "$out" | grep -q '^Remv'; then
    echo "SKIPPED: upgrade would remove: $(echo "$out" | awk '/^Remv/{print $2}' | tr '\n' ' ')"; return 1
  fi
  apt-get full-upgrade -y -q
}
'''


def build_root_script(to_apply, to_revert):
    """Shell script for all root steps; prints 'PEAR_OK <id>' / 'PEAR_FAIL <id>'."""
    parts = [ROOT_PREAMBLE]
    for verb, fixes, getter in (("Applying", to_apply, "root_apply"), ("Undoing", to_revert, "root_revert")):
        for f in fixes:
            cmds = getattr(f, getter)()
            if not cmds:
                continue
            body = "\n".join(cmds)
            # set -e must not be inside an if-condition (bash ignores it there)
            parts.append(f'echo; echo "==> {verb}: {f.title}"\n'
                         f'(\nset -e\n{body}\n)\nrc=$?\n'
                         f'if [ $rc -eq 0 ]; then echo "PEAR_OK {f.id}"; else echo "PEAR_FAIL {f.id}"; fi\n')
    return "\n".join(parts)


def needs_root(to_apply, to_revert):
    return any(f.root_apply() for f in to_apply) or any(f.root_revert() for f in to_revert)
