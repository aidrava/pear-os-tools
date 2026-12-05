#!/usr/bin/python3 -I
"""Pear Cleaner: scans and cleans caches, temp files, trash and other junk.

Safety rules:
  * Only deletes inside a fixed list of known junk locations.
  * Never follows symlinks; never deletes anything outside those roots.
  * Skips caches of apps that are currently running.
  * Skips caches that hold data you'd lose (OpenWhispr speech models, KDE
    session caches, this session's own temp folders).
  * Temp files are only removed if untouched for 24 hours.
  * System items (admin) run through pkexec, so you get a password prompt.
"""
import os
import shutil
import stat
import subprocess
import threading
import time

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk  # noqa: E402

HOME = os.path.expanduser("~")
UID = os.getuid()
DAY = 24 * 3600

# ~/.cache entries never touched (data you'd lose, or live desktop caches).
CACHE_KEEP = {
    "openwhispr",       # speech models + Wayland paste permission
    "thumbnails",       # own category
    "pip",              # developer category
    "fontconfig",       # rebuilt slowly, tiny
    "plasmashell", "systemsettings", "kwin", "krunner", "ksycoca6",
    "kioexec", "kded6", "drkonqi",
}
CACHE_KEEP_PREFIX = ("plasma", "kwin", "ksycoca", "claude", "kcrash", "ksvg",
                     "event-sound-cache")
CACHE_KEEP_SUFFIX = (".kcache",)

# cache dir name -> process names that use it
APP_PROCESSES = {
    "google-chrome": {"chrome"},
    "chromium": {"chromium"},
    "pafari": {"pafari", "WebKitWebProcess", "WebKitNetworkProcess"},
    "gnome-software": {"gnome-software"},
    "slack": {"slack"},
    "discord": {"Discord", "discord"},
    "tracker3": {"localsearch-3", "tracker-miner-f", "tracker-extract", "tracker-miner-fs-3"},
    "kdeconnect.app": {"kdeconnectd", "kdeconnect-app"},
    "mesa_shader_cache": set(),
    "mesa_shader_cache_db": set(),
}


def fmt(n):
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def tree_size(path):
    """Size of a file or directory, never following symlinks."""
    total = 0
    try:
        st = os.lstat(path)
    except OSError:
        return 0
    if not stat.S_ISDIR(st.st_mode):
        return st.st_blocks * 512 if stat.S_ISREG(st.st_mode) else 0
    stack = [path]
    while stack:
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            stack.append(e.path)
                        elif e.is_file(follow_symlinks=False):
                            total += e.stat(follow_symlinks=False).st_blocks * 512
                    except OSError:
                        pass
        except OSError:
            pass
    return total


def inside(path, roots):
    """True if path's parent folder is one of the roots or below one."""
    parent = os.path.realpath(os.path.dirname(path.rstrip("/")))
    for r in roots:
        root = os.path.realpath(r)
        if parent == root or parent.startswith(root + "/"):
            return True
    return False


def remove(path, roots):
    """Delete path (file or dir) only if it sits inside an allowed root."""
    if not inside(path, roots):
        return 0
    size = tree_size(path)
    try:
        st = os.lstat(path)
        if stat.S_ISDIR(st.st_mode):
            shutil.rmtree(path, ignore_errors=True)
        else:
            os.unlink(path)
    except OSError:
        return 0
    return size - tree_size(path)


def running_processes():
    names = set()
    for pid in os.listdir("/proc"):
        if pid.isdigit():
            try:
                with open(f"/proc/{pid}/comm") as f:
                    names.add(f.read().strip())
            except OSError:
                pass
    return names


class Category:
    """A group of paths to clean."""

    def __init__(self, key, title, subtitle, icon, default=True, admin=False):
        self.key, self.title, self.subtitle, self.icon = key, title, subtitle, icon
        self.default, self.admin = default, admin
        self.items = []      # list of (path, size)
        self.skipped = []    # list of (name, reason)
        self.size = 0
        self.roots = []
        self.admin_cmd = None

    def detail(self):
        parts = []
        if self.items and not self.admin:
            top = sorted(self.items, key=lambda x: -x[1])[:4]
            parts.append(", ".join(f"{os.path.basename(p.rstrip('/')) or p} {fmt(s)}"
                                   for p, s in top))
        if self.skipped:
            parts.append("skipped: " + ", ".join(f"{n} ({r})" for n, r in self.skipped[:4]))
        return "\n".join(parts)

    def clean(self):
        freed = 0
        for path, _ in self.items:
            freed += remove(path, self.roots)
        return freed


def scan():
    procs = running_processes()
    cats = []

    # Trash
    c = Category("trash", "Trash", "Files you already deleted", "user-trash-full-symbolic")
    trash = os.path.join(HOME, ".local/share/Trash")
    c.roots = [trash]
    for sub in ("files", "info", "expunged"):
        d = os.path.join(trash, sub)
        if os.path.isdir(d):
            for e in os.scandir(d):
                c.items.append((e.path, tree_size(e.path)))
    cats.append(c)

    # Thumbnails
    c = Category("thumbs", "Thumbnail cache", "Image previews; recreated when needed",
                 "image-x-generic-symbolic")
    d = os.path.join(HOME, ".cache/thumbnails")
    c.roots = [d]
    if os.path.isdir(d):
        for e in os.scandir(d):
            c.items.append((e.path, tree_size(e.path)))
    cats.append(c)

    # App caches
    c = Category("cache", "Application caches",
                 "Browser and app caches; apps rebuild them. Open apps are skipped.",
                 "applications-system-symbolic")
    d = os.path.join(HOME, ".cache")
    c.roots = [d]
    if os.path.isdir(d):
        for e in os.scandir(d):
            n = e.name
            if (n in CACHE_KEEP or n.startswith(CACHE_KEEP_PREFIX)
                    or n.endswith(CACHE_KEEP_SUFFIX) or e.is_symlink()):
                continue
            users = APP_PROCESSES.get(n, {n})
            # /proc comm names are cut to 15 characters
            if any(u in procs or u[:15] in procs for u in users):
                c.skipped.append((n, "app open"))
                continue
            size = tree_size(e.path)
            if size:
                c.items.append((e.path, size))
    cats.append(c)

    # Temp files
    c = Category("tmp", "Temporary files",
                 "Your files in /tmp and /var/tmp unused for over a day",
                 "folder-symbolic")
    c.roots = ["/tmp", "/var/tmp"]
    now = time.time()
    for root in c.roots:
        try:
            entries = list(os.scandir(root))
        except OSError:
            continue
        for e in entries:
            try:
                st = e.stat(follow_symlinks=False)
            except OSError:
                continue
            if st.st_uid != UID or e.name.startswith(("claude", ".X", ".ICE", "ssh-", "systemd-")):
                continue
            if stat.S_ISSOCK(st.st_mode) or stat.S_ISFIFO(st.st_mode):
                continue
            if now - max(st.st_mtime, st.st_atime) < DAY:
                continue
            # for dirs, require everything inside to be old too
            if e.is_dir(follow_symlinks=False):
                newest = st.st_mtime
                for dp, dn, fn in os.walk(e.path):
                    for f in fn:
                        try:
                            newest = max(newest, os.lstat(os.path.join(dp, f)).st_mtime)
                        except OSError:
                            pass
                if now - newest < DAY:
                    continue
            c.items.append((e.path, tree_size(e.path)))
    cats.append(c)

    # Developer caches
    c = Category("dev", "Developer caches", "npm and pip download caches",
                 "utilities-terminal-symbolic")
    for p in (os.path.join(HOME, ".npm/_cacache"), os.path.join(HOME, ".cache/pip")):
        if os.path.isdir(p):
            c.roots.append(os.path.dirname(p))
            c.items.append((p, tree_size(p)))
    cats.append(c)

    # Leftovers of Chromium (removed)
    if shutil.which("chromium") is None:
        c = Category("chromium", "Old Chromium profile",
                     "Chromium was replaced by Chrome; bookmarks were already copied. "
                     "Deletes its old history, cookies and settings.",
                     "web-browser-symbolic", default=False)
        p = os.path.join(HOME, ".config/chromium")
        c.roots = [os.path.join(HOME, ".config")]
        if os.path.isdir(p):
            c.items.append((p, tree_size(p)))
        cats.append(c)

    # System (admin)
    c = Category("system", "System junk (needs password)",
                 "Downloaded package files, logs older than 2 weeks, old snap versions",
                 "system-run-symbolic", admin=True)
    cmds, size = [], 0
    apt_size = tree_size("/var/cache/apt/archives")
    if apt_size > 64 * 1024:
        cmds.append("apt-get clean")
        size += apt_size
        c.items.append(("Package files", apt_size))
    jsize = tree_size("/var/log/journal")
    if jsize:
        cmds.append("journalctl --vacuum-time=14d >/dev/null 2>&1")
        c.items.append(("Old logs (up to)", jsize))
    try:
        out = subprocess.run(["snap", "list", "--all"], capture_output=True, text=True,
                             timeout=20).stdout
        for line in out.splitlines()[1:]:
            f = line.split()
            if len(f) >= 3 and "disabled" in line:
                name, rev = f[0], f[2]
                snap_file = f"/var/lib/snapd/snaps/{name}_{rev}.snap"
                s = tree_size(snap_file)
                size += s
                cmds.append(f"snap remove {name} --revision={rev}")
                c.items.append((f"old {name} snap", s))
    except (OSError, subprocess.TimeoutExpired):
        pass
    c.admin_cmd = "; ".join(cmds) if cmds else None
    c.size = size
    if c.admin_cmd:
        cats.append(c)

    for c in cats:
        if not c.admin:
            c.size = sum(s for _, s in c.items)
    return cats


class Window(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Pear Cleaner")
        self.set_default_size(560, 700)
        self.cats, self.rows = [], {}

        self.toasts = Adw.ToastOverlay()
        view = Adw.ToolbarView()
        header = Adw.HeaderBar()
        self.scan_btn = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="Scan again")
        self.scan_btn.connect("clicked", lambda *_: self.start_scan())
        header.pack_start(self.scan_btn)
        view.add_top_bar(header)

        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        spinner_page = Adw.StatusPage(title="Scanning…",
                                      description="Looking for junk files")
        spinner = Gtk.Spinner(spinning=True, width_request=48, height_request=48)
        spinner_page.set_child(spinner)
        self.stack.add_named(spinner_page, "scan")

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.summary = Adw.StatusPage(icon_name="edit-clear-all-symbolic",
                                      title="", description="")
        self.summary.set_vexpand(False)
        box.append(self.summary)
        self.page = Adw.PreferencesPage()
        self.page.set_vexpand(True)
        self.group = Adw.PreferencesGroup()
        self.page.add(self.group)
        box.append(self.page)

        self.clean_btn = Gtk.Button(label="Clean", halign=Gtk.Align.CENTER,
                                    margin_top=12, margin_bottom=18)
        self.clean_btn.add_css_class("suggested-action")
        self.clean_btn.add_css_class("pill")
        self.clean_btn.connect("clicked", self.confirm_clean)
        box.append(self.clean_btn)
        self.stack.add_named(box, "results")

        self.toasts.set_child(self.stack)
        view.set_content(self.toasts)
        self.set_content(view)
        self.start_scan()

    # scanning
    def start_scan(self):
        self.stack.set_visible_child_name("scan")
        self.scan_btn.set_sensitive(False)
        threading.Thread(target=lambda: GLib.idle_add(self.show_results, scan()),
                         daemon=True).start()

    def show_results(self, cats):
        self.cats = cats
        self.page.remove(self.group)
        self.group = Adw.PreferencesGroup()
        self.page.add(self.group)
        self.rows = {}
        for c in cats:
            row = Adw.ActionRow(title=c.title, subtitle=c.subtitle)
            row.set_subtitle_lines(3)
            row.add_prefix(Gtk.Image(icon_name=c.icon))
            check = Gtk.CheckButton(active=c.default and c.size > 0, valign=Gtk.Align.CENTER)
            check.set_sensitive(c.size > 0)
            check.connect("toggled", lambda *_: self.update_total())
            size = Gtk.Label(label=fmt(c.size) if c.size else "Clean")
            size.add_css_class("dim-label" if not c.size else "heading")
            row.add_suffix(size)
            row.add_suffix(check)
            row.set_activatable_widget(check)
            det = c.detail()
            if det:
                row.set_tooltip_text(det)
            self.group.add(row)
            self.rows[c.key] = check
        self.update_total()
        self.scan_btn.set_sensitive(True)
        self.stack.set_visible_child_name("results")
        return False

    def selected(self):
        return [c for c in self.cats if self.rows[c.key].get_active()]

    def update_total(self):
        total = sum(c.size for c in self.selected())
        everything = sum(c.size for c in self.cats)
        self.summary.set_title(fmt(everything) if everything else "All clean")
        self.summary.set_description(f"{fmt(total)} selected to clean"
                                     if everything else "Nothing to clean right now")
        self.clean_btn.set_sensitive(total > 0)
        self.clean_btn.set_label(f"Clean {fmt(total)}" if total else "Clean")

    # cleaning
    def confirm_clean(self, *_):
        sel = self.selected()
        lines = "\n".join(f"• {c.title} — {fmt(c.size)}" for c in sel)
        dlg = Adw.AlertDialog(heading="Clean these items?",
                              body=lines + "\n\nThis can't be undone.")
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("clean", "Clean")
        dlg.set_response_appearance("clean", Adw.ResponseAppearance.DESTRUCTIVE)
        dlg.connect("response", lambda d, r: r == "clean" and self.do_clean(sel))
        dlg.present(self)

    def do_clean(self, sel):
        self.stack.set_visible_child_name("scan")

        def work():
            freed = 0
            for c in sel:
                if c.admin:
                    r = subprocess.run(["pkexec", "/bin/sh", "-c", c.admin_cmd])
                    if r.returncode == 0:
                        freed += c.size
                else:
                    freed += c.clean()
            GLib.idle_add(self.after_clean, freed)

        threading.Thread(target=work, daemon=True).start()

    def after_clean(self, freed):
        self.toasts.add_toast(Adw.Toast(title=f"Freed {fmt(freed)}", timeout=4))
        self.start_scan()
        return False


class App(Adw.Application):
    def __init__(self):
        super().__init__(application_id="xyz.pearos.Cleaner")

    def do_activate(self):
        (self.props.active_window or Window(self)).present()


if __name__ == "__main__":
    App().run(None)
