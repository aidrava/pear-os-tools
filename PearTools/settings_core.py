"""PearTools settings logic: working versions of pearOS Settings pages that don't apply.

pearOS Settings (system-settings 26.7) runs commands that do nothing on Plasma 6 / Wayland:
  * time format -> kwriteconfig5 [Locale] TimeFormat, which the PearClock panel clock ignores,
  * keyboard layouts -> localectl / setxkbmap, which KWin on Wayland ignores (it reads kxkbrc),
  * auto-login off -> deletes "AutoLogin=" lines, but the file it writes contains "User=",
  * recent files -> a KDE 5 key.
Here every change goes through the service that actually owns the setting.
"""
import getpass
import os
import re
import subprocess

from gi.repository import Gio, GLib

AUTOLOGIN = "/etc/sddm.conf.d/autologin.conf"
CLOCK_PLUGINS = ("PearClock", "org.kde.plasma.digitalclock")


class SettingsError(Exception):
    pass


def _run(*cmd, timeout=20):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return 1, ""


def _kread(file, group, key, default=""):
    rc, out = _run("kreadconfig6", "--file", file, "--group", group, "--key", key,
                   "--default", default)
    return out if rc == 0 else default


def _kwrite(file, group, key, value):
    args = ["kwriteconfig6", "--file", file, "--group", group, "--key", key]
    if isinstance(value, bool):
        args += ["--type", "bool", "true" if value else "false"]
    else:
        args.append(str(value))
    if _run(*args)[0] != 0:
        raise SettingsError(f"Couldn't save {key}.")


def _signal(path, iface, name):
    Gio.bus_get_sync(Gio.BusType.SESSION, None).emit_signal(None, path, iface, name, None)


# ----------------------------------------------------------------- system D-Bus
def _sys_proxy(name, path, iface):
    bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
    return Gio.DBusProxy.new_sync(bus, 0, None, name, path, iface, None)


def _sys_call(name, path, iface, method, args, done):
    """Async call that may show the system password prompt. done(error_or_None)."""
    def finish(conn, res):
        try:
            conn.call_finish(res)
            done(None)
        except GLib.Error as e:
            low = e.message.lower()
            if "notauthorized" in low or "not authorized" in low or "dismissed" in low:
                done("Cancelled: the password wasn't entered.")
            else:
                done(e.message.split(":", 2)[-1].strip() or e.message)
    Gio.bus_get_sync(Gio.BusType.SYSTEM, None).call(
        name, path, iface, method, args, None,
        Gio.DBusCallFlags.ALLOW_INTERACTIVE_AUTHORIZATION, 300000, None, finish)


TD = ("org.freedesktop.timedate1", "/org/freedesktop/timedate1", "org.freedesktop.timedate1")
HN = ("org.freedesktop.hostname1", "/org/freedesktop/hostname1", "org.freedesktop.hostname1")


# ------------------------------------------------------------------ date & time
def time_state():
    p = _sys_proxy(*TD)
    get = lambda k: (p.get_cached_property(k).unpack() if p.get_cached_property(k) else None)
    return {"ntp": bool(get("NTP")), "can_ntp": bool(get("CanNTP")),
            "synced": bool(get("NTPSynchronized")), "timezone": get("Timezone") or "UTC"}


def timezones():
    try:
        return _sys_proxy(*TD).call_sync("ListTimezones", None, 0, -1, None).unpack()[0]
    except GLib.Error:
        return sorted(os.path.relpath(os.path.join(r, f), "/usr/share/zoneinfo")
                      for r, _, fs in os.walk("/usr/share/zoneinfo/posix") for f in fs)


def set_ntp(on, done):
    _sys_call(*TD, "SetNTP", GLib.Variant("(bb)", (on, True)), done)


def set_timezone(tz, done):
    _sys_call(*TD, "SetTimezone", GLib.Variant("(sb)", (tz, True)), done)


def set_time(dt, done):
    """dt: GLib.DateTime in local time. Automatic time must be off."""
    usec = dt.to_unix() * 1_000_000
    _sys_call(*TD, "SetTime", GLib.Variant("(xbb)", (usec, False, True)), done)


# ---------------------------------------------------------------- panel clock
def _plasma(script):
    rc, out = _run("qdbus6", "org.kde.plasmashell", "/PlasmaShell",
                   "org.kde.PlasmaShell.evaluateScript", script)
    if rc != 0:
        raise SettingsError("Couldn't reach the Plasma panel.")
    return out


_CLOCKS_JS = ("var ws=[];panels().concat(desktops()).forEach(function(c){c.widgets()"
              ".forEach(function(w){if(%s.indexOf(w.type)>=0)ws.push(w)})});" %
              repr(list(CLOCK_PLUGINS)).replace("'", '"'))


def clock_state():
    """{'h24': bool, 'seconds': bool}. Reads the panel clock first, then KDE's locale."""
    try:
        out = _plasma(_CLOCKS_JS + 'ws.forEach(function(w){w.currentConfigGroup=["General"];'
                      'if(w.type=="PearClock")print("P "+w.readConfig("use24HourFormat",true)+" "'
                      '+w.readConfig("timeFormat","HH:mm")+"\\n");'
                      'else print("D "+w.readConfig("use24hFormat",1)+" "'
                      '+w.readConfig("showSeconds",0)+"\\n")})')
    except SettingsError:
        out = ""
    for line in out.splitlines():
        parts = line.split(" ", 2)
        if parts[0] == "P" and len(parts) == 3:
            return {"h24": parts[1] == "true", "seconds": ":ss" in parts[2]}
        if parts[0] == "D" and len(parts) == 3:
            return {"h24": parts[1] != "0", "seconds": parts[2] not in ("0", "false")}
    fmt = _kread("kdeglobals", "Locale", "TimeFormat", "HH:mm")
    return {"h24": "H" in fmt, "seconds": "ss" in fmt}


def set_clock(h24, seconds):
    """Applies to the PearClock and KDE digital clocks (live), KDE apps and GTK apps."""
    fmt = ("HH:mm" if h24 else "hh:mm AP").replace("mm", "mm:ss" if seconds else "mm")
    _plasma(_CLOCKS_JS + 'ws.forEach(function(w){w.currentConfigGroup=["General"];'
            'if(w.type=="PearClock"){w.writeConfig("use24HourFormat",%s);'
            'w.writeConfig("timeFormat","%s")}else{w.writeConfig("use24hFormat",%d);'
            'w.writeConfig("showSeconds",%d)}})' % (
                "true" if h24 else "false", fmt, 2 if h24 else 0, 2 if seconds else 0))
    _kwrite("kdeglobals", "Locale", "TimeFormat", "HH:mm:ss" if h24 else "h:mm:ss AP")
    _run("gsettings", "set", "org.gnome.desktop.interface", "clock-format",
         "24h" if h24 else "12h")
    _run("gsettings", "set", "org.gnome.desktop.interface", "clock-show-seconds",
         "true" if seconds else "false")


# ------------------------------------------------------------------- keyboard
def all_layouts():
    """[(code, name)] from the XKB rules, sorted by name."""
    out, on = [], False
    try:
        with open("/usr/share/X11/xkb/rules/evdev.lst") as f:
            for line in f:
                if line.startswith("! "):
                    on = line.strip() == "! layout"
                    continue
                if on and line.strip():
                    code, name = line.split(None, 1)
                    out.append((code, name.strip()))
    except OSError:
        out = [("us", "English (US)")]
    return sorted(out, key=lambda x: x[1].lower())


def layouts():
    if _kread("kxkbrc", "Layout", "Use", "false") == "true":
        lst = [x for x in _kread("kxkbrc", "Layout", "LayoutList").split(",") if x]
        if lst:
            return lst
    rc, out = _run("localectl", "status")
    m = re.search(r"X11 Layout:\s*(\S+)", out)
    return (m.group(1).split(",") if m else ["us"])


def set_layouts(codes):
    """Write KWin's keyboard config and reload it (works on Wayland, no logout)."""
    codes = [c for c in codes if c] or ["us"]
    _kwrite("kxkbrc", "Layout", "Use", True)
    _kwrite("kxkbrc", "Layout", "LayoutList", ",".join(codes))
    _kwrite("kxkbrc", "Layout", "VariantList", "," * (len(codes) - 1))
    _kwrite("kxkbrc", "Layout", "DisplayNames", "," * (len(codes) - 1))
    if len(codes) > 1 and not _kread("kxkbrc", "Layout", "Options"):
        _kwrite("kxkbrc", "Layout", "ResetOldOptions", True)
    _signal("/Layouts", "org.kde.keyboard", "reloadConfig")


# ----------------------------------------------------------- login & lock screen
def autologin_user():
    try:
        with open(AUTOLOGIN) as f:
            m = re.search(r"^\s*User\s*=\s*(\S+)", f.read(), re.M)
            return m.group(1) if m else None
    except OSError:
        return None


def set_autologin(on, done):
    """pkexec; done(error_or_None). Off removes the file (pearOS Settings' sed misses it)."""
    if on:
        sess = "plasma" if os.path.exists("/usr/share/wayland-sessions/plasma.desktop") else ""
        body = f"[Autologin]\nUser={getpass.getuser()}\n" + (f"Session={sess}\n" if sess else "")
        script = ("mkdir -p /etc/sddm.conf.d && printf '%s' \"$1\" > " + AUTOLOGIN)
        args = ["pkexec", "/bin/sh", "-c", script, "sh", body]
    else:
        args = ["pkexec", "/bin/rm", "-f", AUTOLOGIN]
    _async_cmd(args, done)


def _async_cmd(args, done):
    def finish(proc, res):
        try:
            ok, _, err = proc.communicate_utf8_finish(res)
        except GLib.Error as e:
            done(e.message)
            return
        rc = proc.get_exit_status() if proc.get_if_exited() else 1
        if rc in (126, 127):
            done("Cancelled: the password wasn't entered.")
        else:
            done(None if rc == 0 else (err.strip() or f"Failed (exit {rc})."))
    try:
        p = Gio.Subprocess.new(args, Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_PIPE)
    except GLib.Error as e:
        done(e.message)
        return
    p.communicate_utf8_async(None, None, finish)


def lock_state():
    return {
        "autolock": _kread("kscreenlockerrc", "Daemon", "Autolock", "true") == "true",
        "timeout": int(_kread("kscreenlockerrc", "Daemon", "Timeout", "5") or 5),
        "on_resume": _kread("kscreenlockerrc", "Daemon", "LockOnResume", "true") == "true",
    }


def set_lock(autolock=None, timeout=None, on_resume=None):
    if autolock is not None:
        _kwrite("kscreenlockerrc", "Daemon", "Autolock", autolock)
    if timeout is not None:
        _kwrite("kscreenlockerrc", "Daemon", "Timeout", int(timeout))
    if on_resume is not None:
        _kwrite("kscreenlockerrc", "Daemon", "LockOnResume", on_resume)
    # ask the screen locker to re-read its config
    _run("qdbus6", "org.freedesktop.ScreenSaver", "/ScreenSaver",
         "org.kde.screensaver.configure")


# --------------------------------------------------------------- computer name
def hostname():
    p = _sys_proxy(*HN)
    pretty = p.get_cached_property("PrettyHostname")
    static = p.get_cached_property("StaticHostname") or p.get_cached_property("Hostname")
    return (pretty.unpack() if pretty else "") or (static.unpack() if static else "")


def static_from_pretty(name):
    s = re.sub(r"[^a-z0-9-]+", "-", name.lower()).strip("-")
    return s[:63] or "pearOS"


_HOSTNAME_SH = r'''set -e
hostnamectl set-hostname --pretty "$1"
hostnamectl set-hostname --static "$2"
# keep the name resolvable, or sudo and some apps stall (no nss-myhostname here)
if grep -q '^127\.0\.1\.1[[:space:]]' /etc/hosts; then
  sed -i "s/^127\.0\.1\.1[[:space:]].*/127.0.1.1\t$2/" /etc/hosts
else
  printf '127.0.1.1\t%s\n' "$2" >> /etc/hosts
fi
'''


def set_hostname(name, done):
    name = name.strip()
    if not name:
        done("Type a name.")
        return
    _async_cmd(["pkexec", "/bin/sh", "-c", _HOSTNAME_SH, "sh", name, static_from_pretty(name)],
               done)


# ---------------------------------------------------------------------- privacy
def recent_files():
    return _kread("kdeglobals", "RecentDocuments", "UseRecent", "true") != "false"


def set_recent_files(on):
    _kwrite("kdeglobals", "RecentDocuments", "UseRecent", on)
    # Plasma's activity manager: 0 = remember all, 2 = remember none
    _kwrite("kactivitymanagerd-pluginsrc", "Plugin-org.kde.ActivityManager.Resources.Scoring",
            "what-to-remember", 0 if on else 2)
    _run("gsettings", "set", "org.gnome.desktop.privacy", "remember-recent-files",
         "true" if on else "false")


def clear_recent_files():
    for p in ("~/.local/share/recently-used.xbel",):
        try:
            os.unlink(os.path.expanduser(p))
        except OSError:
            pass
    d = os.path.expanduser("~/.local/share/RecentDocuments")
    if os.path.isdir(d):
        for f in os.listdir(d):
            if f.endswith(".desktop"):
                try:
                    os.unlink(os.path.join(d, f))
                except OSError:
                    pass
