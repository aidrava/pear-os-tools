"""PearTools drive logic: list, mount, unmount and rename drives through udisks2.

udisks2 is the same service the file manager uses, so permissions and password
prompts come from the normal system policy (see 50-pear-udisks-mount.rules).
"""
import os

from gi.repository import Gio, GLib

UD = "org.freedesktop.UDisks2"
FS_IFACE = "org.freedesktop.UDisks2.Filesystem"
SKIP_FS = {"swap", "crypto_LUKS", "LVM2_member", "squashfs", ""}
SYSTEM_MOUNTS = {"/", "/boot", "/boot/efi", "/home", "/usr", "/var"}
MAX_LEN = {"vfat": 11, "exfat": 15, "ntfs": 128, "ext2": 16, "ext3": 16, "ext4": 16,
           "btrfs": 255, "xfs": 12}
OFFLINE_RENAME = {"ntfs", "exfat", "vfat"}  # can't be renamed while mounted
BAD_CHARS = '/\\:*?"<>|'


def bus():
    return Gio.bus_get_sync(Gio.BusType.SYSTEM, None)


def _str(b):
    return bytes(b).rstrip(b"\0").decode(errors="replace") if b else ""


def human(n):
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.1f} {unit}"
        n /= 1024


def list_drives():
    """Return [{'name', 'removable', 'parts': [partition dicts]}], system disk first."""
    om = Gio.DBusProxy.new_sync(bus(), 0, None, UD, "/org/freedesktop/UDisks2",
                                "org.freedesktop.DBus.ObjectManager", None)
    objs = om.call_sync("GetManagedObjects", None, 0, -1, None).unpack()[0]
    drives = {}
    for path, ifaces in objs.items():
        d = ifaces.get("org.freedesktop.UDisks2.Drive")
        if d:
            name = " ".join(x for x in (d.get("Vendor", ""), d.get("Model", "")) if x).strip()
            drives[path] = {"name": name or "Drive", "removable": bool(d.get("Removable")),
                            "size": d.get("Size", 0), "parts": [], "path": path}
    loose = {"name": "Other", "removable": False, "size": 0, "parts": [], "path": "/"}
    for path, ifaces in objs.items():
        blk = ifaces.get("org.freedesktop.UDisks2.Block")
        fs = ifaces.get(FS_IFACE)
        if not blk or fs is None or blk.get("HintIgnore"):
            continue
        fstype = blk.get("IdType", "")
        dev = _str(blk.get("PreferredDevice")) or _str(blk.get("Device"))
        if fstype in SKIP_FS or os.path.basename(dev).startswith(("loop", "zram")):
            continue
        mounts = [_str(m) for m in fs.get("MountPoints", [])]
        part = {
            "path": path, "dev": dev, "fs": fstype, "label": blk.get("IdLabel", ""),
            "size": blk.get("Size", 0), "mounts": mounts,
            "system": any(m in SYSTEM_MOUNTS for m in mounts),
            "efi": "/boot/efi" in mounts or (fstype == "vfat" and blk.get("Size", 0) < 1 << 30
                                              and not mounts and blk.get("HintSystem")),
        }
        mp = mounts[0] if mounts else None
        part["free"] = part["total"] = None
        if mp:
            try:
                st = os.statvfs(mp)
                part["total"] = st.f_blocks * st.f_frsize
                part["free"] = st.f_bavail * st.f_frsize
            except OSError:
                pass
        drives.get(blk.get("Drive", "/"), loose)["parts"].append(part)
    out = [d for d in drives.values() if d["parts"]]
    if loose["parts"]:
        out.append(loose)
    for d in out:
        d["parts"].sort(key=lambda p: p["dev"])
    out.sort(key=lambda d: (d["removable"], not any(p["system"] for p in d["parts"]), d["name"]))
    return out


def display_name(p):
    if "/" in p["mounts"]:
        return p["label"] or "System (root)"
    return p["label"] or f"{human(p['size'])} volume"


def _call(obj, method, args, done):
    """Async udisks call that may show the system password prompt."""
    def finish(conn, res):
        try:
            conn.call_finish(res)
            done(None)
        except GLib.Error as e:
            done(friendly_error(e))
    bus().call(UD, obj, FS_IFACE, method, args, None,
               Gio.DBusCallFlags.ALLOW_INTERACTIVE_AUTHORIZATION, 600000, None, finish)


def friendly_error(e):
    msg = e.message
    low = msg.lower()
    if "busy" in low:
        return "A file on this drive is still open. Close it and try again."
    if "notauthorized" in low or "not authorized" in low:
        return "Permission denied (password prompt was cancelled)."
    if "hibernat" in low or "unclean" in low or "fast startup" in low:
        return ("Windows didn't shut down fully (Fast Startup/hibernation). "
                "Turn off Fast Startup in Windows, or shut it down fully, then try again.")
    return msg.split(":", 2)[-1].strip() or msg


def mount(p, done):
    _call(p["path"], "Mount", GLib.Variant("(a{sv})", ({},)), done)


def unmount(p, done):
    _call(p["path"], "Unmount", GLib.Variant("(a{sv})", ({},)), done)


def validate_name(p, new):
    limit = MAX_LEN.get(p["fs"], 32)
    if not new:
        return "Type a name."
    if len(new.encode()) > limit:
        return f"Too long for {p['fs'].upper()} drives (max {limit} characters)."
    if any(c in new for c in BAD_CHARS):
        return f"Names can't contain {' '.join(BAD_CHARS)}"
    return None


def rename(p, new, done):
    """Unmount if needed, set label, remount; calls done(error_or_None)."""
    offline = p["fs"] in OFFLINE_RENAME and bool(p["mounts"])
    label_args = GLib.Variant("(sa{sv})", (new, {}))

    def after_label(err):
        if offline:
            mount(p, lambda err2: done(err or err2))
        else:
            done(err)

    def after_unmount(err):
        if err:
            done(err)
        else:
            _call(p["path"], "SetLabel", label_args, after_label)

    if offline:
        unmount(p, after_unmount)
    else:
        _call(p["path"], "SetLabel", label_args, after_label)


def device_for_path(path):
    """Return the /dev node holding path (longest matching mount)."""
    path = os.path.realpath(path)
    best, dev = "", None
    with open("/proc/self/mounts") as f:
        for line in f:
            src, mnt = line.split()[:2]
            mnt = mnt.replace("\\040", " ")
            if (path == mnt or path.startswith(mnt.rstrip("/") + "/")) and len(mnt) > len(best):
                best, dev = mnt, src
    return dev


def watch(callback):
    """Call callback() whenever drives appear, disappear or (un)mount."""
    conn = bus()
    def cb(*_):
        GLib.idle_add(lambda: (callback(), False)[1])
    subs = [
        conn.signal_subscribe(UD, "org.freedesktop.DBus.ObjectManager", None,
                              "/org/freedesktop/UDisks2", None, 0, cb, None),
        conn.signal_subscribe(UD, "org.freedesktop.DBus.Properties", "PropertiesChanged",
                              None, FS_IFACE, 0, cb, None),
    ]
    return conn, subs
