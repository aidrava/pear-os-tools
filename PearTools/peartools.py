#!/usr/bin/python3 -I
"""PearTools for pearOS Debian Edition.

Tabs:
  Settings - working versions of pearOS Settings pages that don't apply (time, clock,
             keyboard, login and lock screen, computer name, recent files)
  Setup   - scan hardware and system, then apply or undo fixes you choose
  Cleaner - scan and clean caches, temp files, trash and other junk
  Drives  - see every drive, open it, mount/unmount it, rename it
  Account - sign in to Pear ID (compatible with pearOS Settings)

Usage: peartools [--settings | --setup | --cleaner | --drives | --account] [--rename PATH]
"""
import os
import subprocess
import sys
import shutil
import tempfile
import threading

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

import cleaner_core as cc  # noqa: E402
import drives_core as dc  # noqa: E402
import fixes_core as fc  # noqa: E402
import account_core as ac  # noqa: E402
import settings_core as sc  # noqa: E402

APP_ID = "xyz.pearos.PearTools"
# For README screenshots: hide the real name, picture and time zone.
DEMO = os.environ.get("PEARTOOLS_SCREENSHOT") == "1"


# -------------------------------------------------------------------- Settings
def _search_combo(title, items, subtitle=None):
    """Adw.ComboRow over a list of strings, with type-to-search."""
    model = Gtk.StringList.new(items)
    row = Adw.ComboRow(title=title, model=model, enable_search=True,
                       expression=Gtk.PropertyExpression.new(Gtk.StringObject, None, "string"))
    if subtitle:
        row.set_subtitle(subtitle)
    return row


class SettingsPage(Gtk.Box):
    """Settings that pearOS Settings shows but doesn't apply on Plasma 6 / Wayland."""

    def __init__(self, toast):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.toast = toast
        self.loaded = False
        self.busy = False  # True while filling in values, so handlers don't fire
        page = Adw.PreferencesPage(vexpand=True)
        self.page = page
        self.append(page)

        # date & time
        g = Adw.PreferencesGroup(title="Date &amp; Time",
                                 description="Changes the system clock. Asks for your password.")
        self.ntp = Adw.SwitchRow(title="Set time automatically")
        self.ntp.connect("notify::active", self.on_ntp)
        self.tz_names = []
        self.tz = _search_combo("Time zone", [])
        self.tz.connect("notify::selected", self.on_tz)
        self.now_row = Adw.ActionRow(title="Date and time")
        self.set_btn = Gtk.Button(label="Change…", valign=Gtk.Align.CENTER)
        self.set_btn.connect("clicked", self.ask_time)
        self.now_row.add_suffix(self.set_btn)
        for w in (self.ntp, self.tz, self.now_row):
            g.add(w)
        page.add(g)

        g = Adw.PreferencesGroup(title="Clock",
                                 description="Applies to the menu bar clock, KDE apps and GTK apps.")
        self.h24 = Adw.SwitchRow(title="24-hour time", subtitle="Off shows 3:45 PM")
        self.secs = Adw.SwitchRow(title="Show seconds")
        self.h24.connect("notify::active", self.on_clock)
        self.secs.connect("notify::active", self.on_clock)
        g.add(self.h24)
        g.add(self.secs)
        page.add(g)

        # keyboard
        self.kb = Adw.PreferencesGroup(
            title="Keyboard Layouts",
            description="With more than one layout, switch with Meta+Alt+K or the menu bar.")
        self.kb_rows = []
        self.all_layouts = [x for x in sc.all_layouts() if x[0] != "custom"]
        self.add_layout = _search_combo("Add a layout", [n for _, n in self.all_layouts])
        codes = [c for c, _ in self.all_layouts]
        if "us" in codes:
            self.add_layout.set_selected(codes.index("us"))
        add = Gtk.Button(icon_name="list-add-symbolic", valign=Gtk.Align.CENTER,
                         tooltip_text="Add this layout")
        add.add_css_class("flat")
        add.connect("clicked", self.on_add_layout)
        self.add_layout.add_suffix(add)
        self.kb.add(self.add_layout)
        page.add(self.kb)

        # login & lock
        g = Adw.PreferencesGroup(title="Login &amp; Lock Screen")
        self.autologin = Adw.SwitchRow(title="Log in automatically",
                                       subtitle="Skip the login screen at startup. Asks for your password.")
        self.autologin.connect("notify::active", self.on_autologin)
        self.autolock = Adw.SwitchRow(title="Lock screen automatically")
        self.timeout = Adw.SpinRow.new_with_range(1, 120, 1)
        self.timeout.set_title("Lock after (minutes of inactivity)")
        self.resume = Adw.SwitchRow(title="Lock after waking from sleep")
        self.autolock.connect("notify::active", self.on_lock)
        self.timeout.connect("notify::value", self.on_lock)
        self.resume.connect("notify::active", self.on_lock)
        for w in (self.autologin, self.autolock, self.timeout, self.resume):
            g.add(w)
        page.add(g)

        # computer name
        g = Adw.PreferencesGroup(title="Computer Name",
                                 description="How this computer appears on the network and to Bluetooth "
                                             "devices. Asks for your password.")
        self.host = Adw.EntryRow(title="Name", show_apply_button=True)
        self.host.connect("apply", self.on_host)
        g.add(self.host)
        page.add(g)

        # privacy
        g = Adw.PreferencesGroup(title="Privacy")
        self.recent = Adw.SwitchRow(title="Remember recent files",
                                    subtitle="Recent files in apps and the app launcher")
        self.recent.connect("notify::active", self.on_recent)
        clear = Adw.ActionRow(title="Clear recent files list")
        cb = Gtk.Button(label="Clear", valign=Gtk.Align.CENTER)
        cb.connect("clicked", lambda *_: (sc.clear_recent_files(), self.toast("Recent files cleared")))
        clear.add_suffix(cb)
        g.add(self.recent)
        g.add(clear)
        page.add(g)

        GLib.timeout_add_seconds(20, self.tick)

    # -- loading
    def load(self):
        self.loaded = True

        def work():
            st = {}
            for key, fn in (("time", sc.time_state), ("tzs", sc.timezones), ("clock", sc.clock_state),
                            ("layouts", sc.layouts), ("autologin", sc.autologin_user),
                            ("lock", sc.lock_state), ("host", sc.hostname),
                            ("recent", sc.recent_files)):
                try:
                    st[key] = fn()
                except Exception as e:  # one broken service shouldn't hide the rest
                    st[key] = None
                    print(f"settings: {key}: {e}", file=sys.stderr)
            GLib.idle_add(lambda: (self.show(st), False)[1])
        threading.Thread(target=work, daemon=True).start()

    def show(self, st):
        self.busy = True
        t = st["time"]
        if t:
            self.ntp.set_active(t["ntp"])
            self.ntp.set_sensitive(t["can_ntp"])
            self.ntp.set_subtitle("Synced with internet time" if t["synced"] else
                                  "Not synced yet" if t["ntp"] else "")
            self.set_btn.set_sensitive(not t["ntp"])
            self.set_btn.set_tooltip_text(None if not t["ntp"] else
                                          "Turn off “Set time automatically” first")
        if st["tzs"]:
            self.tz_names = list(st["tzs"])
            self.tz.set_model(Gtk.StringList.new([n.replace("_", " ") for n in self.tz_names]))
            tz = "UTC" if DEMO else (t["timezone"] if t else None)
            if tz in self.tz_names:
                self.tz.set_selected(self.tz_names.index(tz))
        if st["clock"]:
            self.h24.set_active(st["clock"]["h24"])
            self.secs.set_active(st["clock"]["seconds"])
        self.show_layouts(st["layouts"] or ["us"])
        self.autologin.set_active(bool(st["autologin"]))
        if st["lock"]:
            self.autolock.set_active(st["lock"]["autolock"])
            self.timeout.set_value(st["lock"]["timeout"])
            self.resume.set_active(st["lock"]["on_resume"])
            self.timeout.set_sensitive(st["lock"]["autolock"])
        self.host.set_text(st["host"] or "")
        if st["recent"] is not None:
            self.recent.set_active(st["recent"])
        self.busy = False
        self.tick()
        self.page.scroll_to_top()

    def tick(self):
        self.now_row.set_subtitle(GLib.DateTime.new_now_local().format("%A %-d %B %Y, %X"))
        return True

    def reload(self, *_):
        self.loaded = False
        self.load()

    def _done(self, ok_msg):
        def done(err):
            self.toast(err or ok_msg)
            self.reload()
        return done

    # -- date & time
    def on_ntp(self, *_):
        if not self.busy:
            sc.set_ntp(self.ntp.get_active(),
                       self._done("Automatic time " + ("on" if self.ntp.get_active() else "off")))

    def on_tz(self, *_):
        i = self.tz.get_selected()
        if self.busy or i >= len(self.tz_names):
            return
        tz = self.tz_names[i]
        sc.set_timezone(tz, self._done(f"Time zone set to {tz.replace('_', ' ')}"))

    def ask_time(self, *_):
        now = GLib.DateTime.new_now_local()
        cal = Gtk.Calendar()
        hour = Adw.SpinRow.new_with_range(0, 23, 1)
        hour.set_title("Hour")
        hour.set_value(now.get_hour())
        minute = Adw.SpinRow.new_with_range(0, 59, 1)
        minute.set_title("Minute")
        minute.set_value(now.get_minute())
        rows = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        rows.add_css_class("boxed-list")
        rows.append(hour)
        rows.append(minute)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.append(cal)
        box.append(rows)
        dlg = Adw.AlertDialog(heading="Set Date and Time", extra_child=box)
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("set", "Set")
        dlg.set_response_appearance("set", Adw.ResponseAppearance.SUGGESTED)

        def resp(_d, r):
            if r != "set":
                return
            d = cal.get_date()
            dt = GLib.DateTime.new_local(d.get_year(), d.get_month(), d.get_day_of_month(),
                                         int(hour.get_value()), int(minute.get_value()), 0)
            sc.set_time(dt, self._done("Date and time set"))
        dlg.connect("response", resp)
        dlg.present(self.get_root())

    def on_clock(self, *_):
        if self.busy:
            return
        try:
            sc.set_clock(self.h24.get_active(), self.secs.get_active())
            self.toast("Clock updated")
        except sc.SettingsError as e:
            self.toast(str(e))

    # -- keyboard
    def show_layouts(self, codes):
        self.layouts = list(codes)
        names = dict(self.all_layouts)
        for r in self.kb_rows:
            self.kb.remove(r)
        self.kb_rows = []
        for i, code in enumerate(self.layouts):
            row = Adw.ActionRow(title=names.get(code, code), subtitle=code)
            if i == 0:
                row.set_subtitle(f"{code} · default")
            if len(self.layouts) > 1:
                if i > 0:
                    up = Gtk.Button(icon_name="go-up-symbolic", valign=Gtk.Align.CENTER,
                                    tooltip_text="Make default" if i == 1 else "Move up")
                    up.add_css_class("flat")
                    up.connect("clicked", lambda _b, i=i: self.move_layout(i))
                    row.add_suffix(up)
                rm = Gtk.Button(icon_name="user-trash-symbolic", valign=Gtk.Align.CENTER,
                                tooltip_text="Remove")
                rm.add_css_class("flat")
                rm.connect("clicked", lambda _b, c=code: self.save_layouts(
                    [x for x in self.layouts if x != c]))
                row.add_suffix(rm)
            self.kb_rows.append(row)
        # keep "Add a layout" last
        self.kb.remove(self.add_layout)
        for r in self.kb_rows:
            self.kb.add(r)
        self.kb.add(self.add_layout)

    def move_layout(self, i):
        lst = list(self.layouts)
        lst[i - 1], lst[i] = lst[i], lst[i - 1]
        self.save_layouts(lst)

    def on_add_layout(self, *_):
        code = self.all_layouts[self.add_layout.get_selected()][0]
        if code in self.layouts:
            self.toast("That layout is already added")
            return
        if len(self.layouts) >= 4:
            self.toast("You can use up to 4 layouts")
            return
        self.save_layouts(self.layouts + [code])

    def save_layouts(self, codes):
        try:
            sc.set_layouts(codes)
        except sc.SettingsError as e:
            self.toast(str(e))
            return
        self.show_layouts(codes)
        self.toast("Keyboard layouts updated")

    # -- login & lock
    def on_autologin(self, *_):
        if not self.busy:
            on = self.autologin.get_active()
            sc.set_autologin(on, self._done("Automatic login " + ("on" if on else "off")))

    def on_lock(self, *_):
        self.timeout.set_sensitive(self.autolock.get_active())
        if self.busy:
            return
        try:
            sc.set_lock(self.autolock.get_active(), int(self.timeout.get_value()),
                        self.resume.get_active())
        except sc.SettingsError as e:
            self.toast(str(e))

    # -- computer name
    def on_host(self, *_):
        name = self.host.get_text().strip()
        sc.set_hostname(name, self._done(f"Computer renamed to {name}. Restart apps to see it everywhere."))

    # -- privacy
    def on_recent(self, *_):
        if self.busy:
            return
        try:
            sc.set_recent_files(self.recent.get_active())
        except sc.SettingsError as e:
            self.toast(str(e))


# --------------------------------------------------------------------- Cleaner
class CleanerPage(Gtk.Box):
    def __init__(self, toast):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.toast = toast
        self.cats, self.checks = [], {}
        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, vexpand=True)

        busy = Adw.StatusPage(title="Scanning…", description="Looking for junk files")
        busy.set_child(Gtk.Spinner(spinning=True, width_request=48, height_request=48))
        self.stack.add_named(busy, "busy")

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.summary = Adw.StatusPage(icon_name="edit-clear-all-symbolic", vexpand=False)
        box.append(self.summary)
        self.page = Adw.PreferencesPage(vexpand=True)
        self.group = Adw.PreferencesGroup()
        self.page.add(self.group)
        box.append(self.page)
        bar = Gtk.Box(halign=Gtk.Align.CENTER, spacing=12, margin_top=12, margin_bottom=18)
        rescan = Gtk.Button(label="Scan Again")
        rescan.add_css_class("pill")
        rescan.connect("clicked", lambda *_: self.scan())
        self.clean_btn = Gtk.Button(label="Clean")
        self.clean_btn.add_css_class("suggested-action")
        self.clean_btn.add_css_class("pill")
        self.clean_btn.connect("clicked", self.confirm)
        bar.append(rescan)
        bar.append(self.clean_btn)
        box.append(bar)
        self.stack.add_named(box, "results")
        self.append(self.stack)
        self.scanned = False

    def scan(self):
        self.stack.set_visible_child_name("busy")
        threading.Thread(target=lambda: GLib.idle_add(self.show, cc.scan()), daemon=True).start()

    def show(self, cats):
        self.scanned = True
        self.cats = cats
        self.page.remove(self.group)
        self.group = Adw.PreferencesGroup()
        self.page.add(self.group)
        self.checks = {}
        for c in cats:
            row = Adw.ActionRow(title=c.title, subtitle=c.subtitle, subtitle_lines=3)
            row.add_prefix(Gtk.Image(icon_name=c.icon))
            chk = Gtk.CheckButton(active=c.default and c.size > 0, valign=Gtk.Align.CENTER,
                                  sensitive=c.size > 0)
            chk.connect("toggled", lambda *_: self.update())
            lbl = Gtk.Label(label=cc.fmt(c.size) if c.size else "Clean")
            lbl.add_css_class("heading" if c.size else "dim-label")
            row.add_suffix(lbl)
            row.add_suffix(chk)
            row.set_activatable_widget(chk)
            if c.detail():
                row.set_tooltip_text(c.detail())
            self.group.add(row)
            self.checks[c.key] = chk
        self.update()
        self.stack.set_visible_child_name("results")
        return False

    def selected(self):
        return [c for c in self.cats if self.checks[c.key].get_active()]

    def update(self):
        total = sum(c.size for c in self.selected())
        everything = sum(c.size for c in self.cats)
        self.summary.set_title(cc.fmt(everything) if everything else "All clean")
        self.summary.set_description(f"{cc.fmt(total)} selected" if everything
                                     else "Nothing to clean right now")
        self.clean_btn.set_sensitive(total > 0)
        self.clean_btn.set_label(f"Clean {cc.fmt(total)}" if total else "Clean")

    def confirm(self, *_):
        sel = self.selected()
        body = "\n".join(f"• {c.title} — {cc.fmt(c.size)}" for c in sel)
        dlg = Adw.AlertDialog(heading="Clean these items?", body=body + "\n\nThis can't be undone.")
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("clean", "Clean")
        dlg.set_response_appearance("clean", Adw.ResponseAppearance.DESTRUCTIVE)
        dlg.connect("response", lambda d, r: r == "clean" and self.clean(sel))
        dlg.present(self.get_root())

    def clean(self, sel):
        self.stack.set_visible_child_name("busy")

        def work():
            freed = 0
            for c in sel:
                if c.admin:
                    if subprocess.run(["pkexec", "/bin/sh", "-c", c.admin_cmd]).returncode == 0:
                        freed += c.size
                else:
                    freed += c.clean()
            GLib.idle_add(lambda: (self.toast(f"Freed {cc.fmt(freed)}"), self.scan(), False)[2])

        threading.Thread(target=work, daemon=True).start()


# ---------------------------------------------------------------------- Drives
class DrivesPage(Gtk.Box):
    def __init__(self, toast):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.toast = toast
        self.page = Adw.PreferencesPage(vexpand=True)
        self.groups = []
        self.append(self.page)
        self.busy = set()
        self._pending = False
        self._watch = dc.watch(self.queue_refresh)
        self.refresh()

    def queue_refresh(self):
        if not self._pending:
            self._pending = True
            GLib.timeout_add(300, self.refresh)

    def refresh(self):
        self._pending = False
        for g in self.groups:
            self.page.remove(g)
        self.groups = []
        try:
            drives = dc.list_drives()
        except GLib.Error as e:
            self.toast(f"Can't read drives: {e.message}")
            return False
        for d in drives:
            kind = "Removable drive" if d["removable"] else "Internal drive"
            g = Adw.PreferencesGroup(title=d["name"],
                                     description=f"{kind} · {dc.human(d['size'])}" if d["size"] else kind)
            for p in d["parts"]:
                g.add(self.row(p))
            self.page.add(g)
            self.groups.append(g)
        return False

    def row(self, p):
        name = dc.display_name(p)
        mounted = bool(p["mounts"])
        bits = [dc.human(p["size"]), p["fs"].upper()]
        if mounted and p["free"] is not None:
            bits.insert(0, f"{dc.human(p['free'])} free of {dc.human(p['total'])}")
            bits = bits[:1] + bits[2:]
        where = p["mounts"][0] if mounted else "not mounted"
        if DEMO:
            where = where.replace(f"/{GLib.get_user_name()}/", "/user/")
        bits.append(where)
        row = Adw.ActionRow(title=GLib.markup_escape_text(name),
                            subtitle=GLib.markup_escape_text(" · ".join(bits)),
                            subtitle_lines=2)
        icon = "drive-harddisk-system-symbolic" if p["system"] else "drive-harddisk-symbolic"
        row.add_prefix(Gtk.Image(icon_name=icon, pixel_size=32))

        if mounted and p["total"]:
            bar = Gtk.LevelBar(min_value=0, max_value=1, valign=Gtk.Align.CENTER,
                               width_request=90)
            bar.set_value(1 - p["free"] / p["total"])
            row.add_suffix(bar)

        def btn(icon_name, tip, cb, css=None):
            b = Gtk.Button(icon_name=icon_name, tooltip_text=tip, valign=Gtk.Align.CENTER)
            b.add_css_class("flat")
            if css:
                b.add_css_class(css)
            b.connect("clicked", lambda *_: cb(p))
            b.set_sensitive(p["dev"] not in self.busy)
            row.add_suffix(b)
            return b

        if mounted:
            btn("folder-open-symbolic", "Open in Files", self.open)
        if not p["efi"]:
            btn("document-edit-symbolic", "Rename", self.ask_rename)
        if not p["system"] and not p["efi"]:
            if mounted:
                btn("media-eject-symbolic", "Unmount", self.unmount)
            else:
                btn("media-mount-symbolic", "Mount", self.mount, "suggested-action")
        if mounted:
            row.set_activatable(True)
            row.connect("activated", lambda *_: self.open(p))
        return row

    # actions
    def open(self, p):
        Gio.AppInfo.launch_default_for_uri(Gio.File.new_for_path(p["mounts"][0]).get_uri(), None)

    def _run(self, p, fn, ok_msg, *args):
        self.busy.add(p["dev"])
        self.refresh()

        def done(err):
            self.busy.discard(p["dev"])
            self.toast(err or ok_msg)
            self.refresh()
        fn(p, *args, done)

    def mount(self, p):
        self._run(p, dc.mount, f"Mounted {dc.display_name(p)}")

    def unmount(self, p):
        self._run(p, dc.unmount, f"Unmounted {dc.display_name(p)}. It's safe to unplug.")

    def ask_rename(self, p):
        entry = Adw.EntryRow(title="New name", text=p["label"])
        lst = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        lst.add_css_class("boxed-list")
        lst.append(entry)
        note = ""
        if p["fs"] in dc.OFFLINE_RENAME and p["mounts"]:
            note = "\n\nThe drive is unmounted for a moment while it's renamed. Close files open on it first."
        dlg = Adw.AlertDialog(heading=f"Rename “{dc.display_name(p)}”", body_use_markup=False,
                              body=f"{dc.human(p['size'])} {p['fs'].upper()} · {p['dev']}{note}")
        dlg.set_extra_child(lst)
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("rename", "Rename")
        dlg.set_response_appearance("rename", Adw.ResponseAppearance.SUGGESTED)
        dlg.set_default_response("rename")

        def on_enter(*_):
            text = entry.get_text()
            dlg.close()
            self.do_rename(p, text)
        entry.connect("entry-activated", on_enter)

        def resp(d, r):
            if r == "rename":
                self.do_rename(p, entry.get_text())
        dlg.connect("response", resp)
        dlg.present(self.get_root())
        entry.grab_focus()

    def do_rename(self, p, new):
        new = new.strip()
        if new == p["label"]:
            return
        err = dc.validate_name(p, new)
        if err:
            self.toast(err)
            return
        self._run(p, dc.rename, f"Renamed to “{new}”", new)


# ----------------------------------------------------------------------- Setup
class SetupPage(Gtk.Box):
    """Scan hardware + system, let the user pick fixes, apply/undo them."""

    def __init__(self, toast):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.toast = toast
        self.fixes, self.controls = [], {}
        self.scanned = False
        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, vexpand=True)

        busy = Adw.StatusPage(title="Checking your computer…",
                              description="Scanning hardware, drivers and settings")
        busy.set_child(Gtk.Spinner(spinning=True, width_request=48, height_request=48))
        self.stack.add_named(busy, "busy")

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.page = Adw.PreferencesPage(vexpand=True)
        self.groups = []
        box.append(self.page)
        bar = Gtk.Box(spacing=12, margin_top=10, margin_bottom=14, margin_start=18, margin_end=18)
        self.status = Gtk.Label(xalign=0, hexpand=True)
        self.status.add_css_class("dim-label")
        rec = Gtk.Button(label="Select Recommended")
        rec.add_css_class("pill")
        rec.connect("clicked", self.select_recommended)
        rescan = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="Scan again")
        rescan.add_css_class("circular")
        rescan.connect("clicked", lambda *_: self.scan())
        self.apply_btn = Gtk.Button(label="Apply")
        self.apply_btn.add_css_class("suggested-action")
        self.apply_btn.add_css_class("pill")
        self.apply_btn.connect("clicked", self.confirm)
        for w in (self.status, rescan, rec, self.apply_btn):
            bar.append(w)
        box.append(bar)
        self.stack.add_named(box, "results")

        # live log while applying
        logbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=18,
                         margin_bottom=18, margin_start=18, margin_end=18)
        top = Gtk.Box(spacing=12)
        self.log_spinner = Gtk.Spinner(spinning=True)
        self.log_title = Gtk.Label(label="Working…", xalign=0, hexpand=True)
        self.log_title.add_css_class("title-3")
        top.append(self.log_spinner)
        top.append(self.log_title)
        logbox.append(top)
        self.logview = Gtk.TextView(editable=False, monospace=True, cursor_visible=False,
                                    wrap_mode=Gtk.WrapMode.WORD_CHAR)
        self.logview.add_css_class("card")
        sw = Gtk.ScrolledWindow(vexpand=True, child=self.logview)
        logbox.append(sw)
        self.done_btn = Gtk.Button(label="Done", halign=Gtk.Align.END, sensitive=False)
        self.done_btn.add_css_class("pill")
        self.done_btn.add_css_class("suggested-action")
        self.done_btn.connect("clicked", lambda *_: self.scan())
        logbox.append(self.done_btn)
        self.stack.add_named(logbox, "log")
        self.append(self.stack)

    # ---------- scan
    def scan(self):
        self.stack.set_visible_child_name("busy")

        def work():
            try:
                result = fc.scan()
            except Exception as e:  # noqa: BLE001
                result = e
            GLib.idle_add(self.show, result)
        threading.Thread(target=work, daemon=True).start()

    def show(self, result):
        self.scanned = True
        if isinstance(result, Exception):
            self.toast(f"Scan failed: {result}")
            return False
        hw, fixes = result
        self.fixes, self.controls = fixes, {}
        for g in self.groups:
            self.page.remove(g)
        self.groups = []

        g = Adw.PreferencesGroup(title="This computer")
        exp = Adw.ExpanderRow(title=hw[0][1] if hw else "Hardware",
                              subtitle=f"{len(hw)} devices detected")
        exp.add_prefix(Gtk.Image(icon_name="computer-symbolic"))
        for k, v in hw:
            exp.add_row(Adw.ActionRow(title=GLib.markup_escape_text(v),
                                      subtitle=GLib.markup_escape_text(k)))
        g.add(exp)
        self.page.add(g)
        self.groups.append(g)

        by_cat = {}
        for f in fixes:
            by_cat.setdefault(f.category, []).append(f)
        for cat in fc.CATEGORY_ORDER:
            if cat not in by_cat:
                continue
            g = Adw.PreferencesGroup(title=GLib.markup_escape_text(cat))
            for f in by_cat[cat]:
                g.add(self.row(f))
            self.page.add(g)
            self.groups.append(g)
        self.update()
        self.stack.set_visible_child_name("results")
        return False

    def row(self, f):
        row = Adw.ActionRow(title=GLib.markup_escape_text(f.title),
                            subtitle=GLib.markup_escape_text(f.description), subtitle_lines=3)
        if f.detail():
            row.set_tooltip_text(f.detail())
        if f.is_applied:
            tag, css = ("Done" if f.oneshot else "Applied"), "success"
        elif f.recommended:
            tag, css = "Recommended", "accent"
        else:
            tag, css = "Optional", "dim-label"
        chip = Gtk.Label(label=tag, valign=Gtk.Align.CENTER)
        chip.add_css_class("caption-heading")
        chip.add_css_class(css)
        row.add_suffix(chip)
        if f.oneshot:
            ctl = Gtk.CheckButton(valign=Gtk.Align.CENTER, active=False, sensitive=not f.is_applied)
        else:
            ctl = Gtk.Switch(valign=Gtk.Align.CENTER, active=f.is_applied)
            if f.is_applied and not f.revertible:
                ctl.set_sensitive(False)
                row.set_tooltip_text((f.detail() + "\n" if f.detail() else "") +
                                     "Can't be undone here: removing drivers can break hardware.")
        ctl.connect("notify::active", lambda *_: self.update())
        row.add_suffix(ctl)
        row.set_activatable_widget(ctl)
        self.controls[f.id] = ctl
        return row

    # ---------- selection
    def changes(self):
        apply, revert = [], []
        for f in self.fixes:
            on = self.controls[f.id].get_active()
            if f.oneshot:
                if on:
                    apply.append(f)
            elif on and not f.is_applied:
                apply.append(f)
            elif not on and f.is_applied and f.revertible:
                revert.append(f)
        return apply, revert

    def update(self):
        apply, revert = self.changes()
        n = len(apply) + len(revert)
        pending = sum(1 for f in self.fixes if f.recommended and not f.is_applied)
        if n:
            self.status.set_label(f"{len(apply)} to apply, {len(revert)} to undo")
        elif pending:
            self.status.set_label(f"{pending} recommended fix{'es' if pending > 1 else ''} not applied")
        else:
            self.status.set_label("Everything recommended is applied")
        self.apply_btn.set_sensitive(n > 0)
        self.apply_btn.set_label(f"Apply {n} Change{'s' if n != 1 else ''}" if n else "Apply")

    def select_recommended(self, *_):
        for f in self.fixes:
            if f.recommended and not f.is_applied:
                self.controls[f.id].set_active(True)

    # ---------- apply
    def confirm(self, *_):
        apply, revert = self.changes()
        lines = [f"• Apply: {f.title}" for f in apply] + [f"• Undo: {f.title}" for f in revert]
        body = "\n".join(lines)
        if fc.needs_root(apply, revert):
            body += "\n\nYou'll be asked for your password once."
        dlg = Adw.AlertDialog(heading="Make these changes?", body=body, body_use_markup=False)
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("go", "Apply")
        dlg.set_response_appearance("go", Adw.ResponseAppearance.SUGGESTED)
        dlg.connect("response", lambda d, r: r == "go" and self.run(apply, revert))
        dlg.present(self.get_root())

    def log(self, text):
        buf = self.logview.get_buffer()
        buf.insert(buf.get_end_iter(), text)
        self.logview.scroll_to_mark(buf.get_insert(), 0, False, 0, 0)
        return False

    def run(self, apply, revert):
        self.logview.get_buffer().set_text("")
        self.log_title.set_label("Applying changes…")
        self.log_spinner.set_spinning(True)
        self.log_spinner.set_visible(True)
        self.done_btn.set_sensitive(False)
        self.stack.set_visible_child_name("log")
        threading.Thread(target=self._work, args=(apply, revert), daemon=True).start()

    def _work(self, apply, revert):
        say = lambda t: GLib.idle_add(self.log, t)  # noqa: E731
        ok, failed = set(), {}
        root_ids = {f.id for f in apply if f.root_apply()} | {f.id for f in revert if f.root_revert()}
        if root_ids:
            tmp = tempfile.mkdtemp(prefix="peartools-")
            script = os.path.join(tmp, "apply.sh")
            with open(script, "w") as fh:
                fh.write(fc.build_root_script(apply, revert))
            say("Asking for your password…\n")
            try:
                proc = subprocess.Popen(["pkexec", "/bin/bash", script], stdout=subprocess.PIPE,
                                        stderr=subprocess.STDOUT, text=True, bufsize=1)
                for line in proc.stdout:
                    if line.startswith("PEAR_OK "):
                        ok.add(line.split()[1])
                    elif line.startswith("PEAR_FAIL "):
                        failed[line.split()[1]] = "failed"
                    else:
                        say(line)
                rc = proc.wait()
            except OSError as e:
                rc = 1
                say(f"{e}\n")
            shutil.rmtree(tmp, ignore_errors=True)
            if rc in (126, 127):
                say("\nPassword prompt was cancelled. Nothing that needs admin rights was changed.\n")
                for i in root_ids - ok:
                    failed.setdefault(i, "cancelled")
        # user-level steps (only if the admin part, if any, succeeded)
        for verb, fixes, meth in (("Applying", apply, "user_apply"), ("Undoing", revert, "user_revert")):
            for f in fixes:
                if f.id in failed:
                    continue
                needs = f.root_apply() if meth == "user_apply" else f.root_revert()
                if needs and f.id not in ok:
                    failed[f.id] = "failed"
                    continue
                try:
                    getattr(f, meth)()
                    ok.add(f.id)
                    if not needs:
                        say(f"\n==> {verb}: {f.title}\n")
                except Exception as e:  # noqa: BLE001
                    failed[f.id] = str(e)
                    say(f"\n==> {verb}: {f.title}\n    {e}\n")
        GLib.idle_add(self._finish, apply + revert, ok, failed)

    def _finish(self, fixes, ok, failed):
        names = {f.id: f.title for f in fixes}
        self.log("\n" + "─" * 40 + "\n")
        for i in names:
            if i in failed:
                self.log(f"✗ {names[i]} — {failed[i]}\n")
            elif i in ok:
                self.log(f"✓ {names[i]}\n")
        self.log_spinner.set_spinning(False)
        self.log_spinner.set_visible(False)
        self.log_title.set_label("Done" if not failed else f"Done, {len(failed)} didn't work")
        self.done_btn.set_sensitive(True)
        if any(f.id in ("gestures", "openwhispr", "admin-path") and f.id in ok for f in fixes):
            self.toast("Log out and back in to finish some of these changes")
        return False


# --------------------------------------------------------------------- Account
class AccountPage(Gtk.Box):
    """Pear ID sign-in, compatible with pearOS Settings."""

    def __init__(self, toast):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.toast = toast
        self.checked = False
        self.user = None

        head = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin_top=18,
                       margin_bottom=6, halign=Gtk.Align.CENTER)
        self.avatar = Adw.Avatar(size=96, show_initials=True, halign=Gtk.Align.CENTER)
        pic_btn = Gtk.Button(child=self.avatar, tooltip_text="Change profile picture",
                             halign=Gtk.Align.CENTER)
        pic_btn.add_css_class("flat")
        pic_btn.add_css_class("circular")
        pic_btn.connect("clicked", self.pick_picture)
        self.name = Gtk.Label()
        self.name.add_css_class("title-2")
        self.mail = Gtk.Label()
        self.mail.add_css_class("dim-label")
        pics = Gtk.Box(spacing=6, halign=Gtk.Align.CENTER)
        change = Gtk.Button(label="Change Picture…")
        change.add_css_class("pill")
        change.connect("clicked", self.pick_picture)
        self.remove_pic = Gtk.Button(icon_name="user-trash-symbolic", tooltip_text="Remove picture")
        self.remove_pic.add_css_class("circular")
        self.remove_pic.connect("clicked", self.remove_picture)
        pics.append(change)
        pics.append(self.remove_pic)
        for w in (pic_btn, self.name, self.mail, pics):
            head.append(w)
        self.append(head)
        self.show_identity()

        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, vexpand=True)

        busy = Adw.StatusPage(title="Pear ID")
        busy.set_child(Gtk.Spinner(spinning=True, width_request=40, height_request=40))
        self.stack.add_named(busy, "busy")

        # signed out
        out = Adw.PreferencesPage()
        form = Adw.PreferencesGroup(title="Sign in with Pear ID",
                                    description="Your pearOS account. Signing in here also signs you "
                                                "in to pearOS Settings.")
        self.email = Adw.EntryRow(title="Email")
        self.email.set_input_purpose(Gtk.InputPurpose.EMAIL)
        self.password = Adw.PasswordEntryRow(title="Password")
        self.password.connect("entry-activated", self.sign_in)
        self.email.connect("entry-activated", lambda *_: self.password.grab_focus())
        self.sync = Adw.SwitchRow(title="Sync my app list",
                                  subtitle="Uploads the names of your installed apps to Pear ID "
                                           "(what pearOS Settings does). Off by default.")
        form.add(self.email)
        form.add(self.password)
        form.add(self.sync)
        out.add(form)
        acts = Adw.PreferencesGroup()
        btns = Gtk.Box(spacing=12, halign=Gtk.Align.CENTER, margin_top=6)
        self.signin_btn = Gtk.Button(label="Sign In")
        self.signin_btn.add_css_class("suggested-action")
        self.signin_btn.add_css_class("pill")
        self.signin_btn.connect("clicked", self.sign_in)
        create = Gtk.Button(label="Create a Pear ID…")
        create.add_css_class("pill")
        create.connect("clicked", lambda *_: self.open_site())
        btns.append(self.signin_btn)
        btns.append(create)
        acts.add(btns)
        forgot = Gtk.LinkButton(uri=ac.WEBSITE, label="Forgot your password?")
        acts.add(forgot)
        out.add(acts)
        self.stack.add_named(out, "out")

        # signed in
        inn = Adw.PreferencesPage()
        g2 = Adw.PreferencesGroup(title="Pear ID")
        sync_row = Adw.ActionRow(title="Sync app list now",
                                 subtitle="Uploads the names of your installed apps to Pear ID")
        sync_btn = Gtk.Button(label="Sync", valign=Gtk.Align.CENTER)
        sync_btn.connect("clicked", lambda *_: self.do_sync())
        sync_row.add_suffix(sync_btn)
        site_row = Adw.ActionRow(title="Manage account and devices",
                                 subtitle="Opens account.pearos.xyz", activatable=True)
        site_row.add_suffix(Gtk.Image(icon_name="adw-external-link-symbolic"))
        site_row.connect("activated", lambda *_: self.open_site())
        g2.add(sync_row)
        g2.add(site_row)
        inn.add(g2)
        g3 = Adw.PreferencesGroup()
        so = Gtk.Button(label="Sign Out", halign=Gtk.Align.CENTER)
        so.add_css_class("destructive-action")
        so.add_css_class("pill")
        so.connect("clicked", self.confirm_sign_out)
        g3.add(so)
        inn.add(g3)
        self.stack.add_named(inn, "in")

        offline = Adw.StatusPage(icon_name="network-offline-symbolic", title="Can't reach Pear ID")
        retry = Gtk.Button(label="Try Again", halign=Gtk.Align.CENTER)
        retry.add_css_class("pill")
        retry.connect("clicked", lambda *_: self.check())
        offline.set_child(retry)
        self.offline = offline
        self.stack.add_named(offline, "offline")
        self.append(self.stack)

    def open_site(self):
        Gio.AppInfo.launch_default_for_uri(ac.WEBSITE, None)

    def _bg(self, fn, done):
        def work():
            try:
                res, err = fn(), None
            except ac.AccountError as e:
                res, err = None, str(e)
            GLib.idle_add(lambda: (done(res, err), False)[1])
        threading.Thread(target=work, daemon=True).start()

    def check(self):
        self.checked = True
        self.stack.set_visible_child_name("busy")
        self._bg(ac.current_user, self.show_user)

    def show_user(self, user, err):
        if err:
            self.offline.set_description(err)
            self.stack.set_visible_child_name("offline")
        elif user:
            self.user = user
            self.show_identity()
            self.stack.set_visible_child_name("in")
        else:
            self.user = None
            self.show_identity()
            self.stack.set_visible_child_name("out")

    # -- local identity and profile picture
    def show_identity(self):
        u = self.user or {}
        full = " ".join(x for x in (u.get("first_name"), u.get("last_name")) if x)
        local = GLib.get_real_name()
        full = full or (local if local and local != "Unknown" else GLib.get_user_name())
        if DEMO:
            full = "Pear User"
        self.avatar.set_text(full)
        self.name.set_label(full)
        self.mail.set_label(u.get("email") or "Not signed in to Pear ID")
        path = None if DEMO else ac.picture_path()
        tex = None
        if path:
            try:
                tex = Gdk.Texture.new_from_filename(path)
            except GLib.Error:
                tex = None
        self.avatar.set_custom_image(tex)
        self.remove_pic.set_visible(tex is not None)

    def pick_picture(self, *_):
        filt = Gtk.FileFilter(name="Images")
        filt.add_mime_type("image/*")
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(filt)
        dlg = Gtk.FileDialog(title="Choose a Profile Picture", filters=filters, default_filter=filt)
        pics = GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_PICTURES)
        if pics and os.path.isdir(pics):
            dlg.set_initial_folder(Gio.File.new_for_path(pics))

        def chosen(d, res):
            try:
                f = d.open_finish(res)
            except GLib.Error:
                return  # cancelled
            path = f.get_path() if f else None
            if not path:
                self.toast("Choose a file saved on this computer")
                return
            try:
                admin = ac.set_picture(path)
            except ac.AccountError as e:
                self.toast(str(e))
                return
            self.show_identity()
            self.finish_login_picture(admin, "Profile picture updated, including the login screen")
        dlg.open(self.get_root(), None, chosen)

    def remove_picture(self, *_):
        admin = ac.remove_picture()
        self.show_identity()
        self.finish_login_picture(admin, "Profile picture removed")

    def finish_login_picture(self, admin_cmd, ok_msg):
        """admin_cmd: None if the login screen picture is done, else a pkexec command."""
        if not admin_cmd:
            self.toast(ok_msg)
            return
        sc._async_cmd(admin_cmd, lambda err: self.toast(
            ok_msg if not err else "Picture updated, but not on the login screen: " + err))

    def sign_in(self, *_):
        email, pw = self.email.get_text(), self.password.get_text()
        want_sync = self.sync.get_active()
        self.signin_btn.set_sensitive(False)

        def work():
            where = ac.sign_in(email, pw)
            if want_sync:
                ac.sync_apps()
            return where

        def done(where, err):
            self.signin_btn.set_sensitive(True)
            if err:
                self.toast(err)
                return
            self.password.set_text("")
            self.toast("Signed in" + (" · login saved in KDE Wallet" if where == "KDE Wallet" else ""))
            self.check()
        self._bg(work, done)

    def do_sync(self):
        self._bg(ac.sync_apps, lambda res, err: self.toast(
            err or ("App list synced" if res and res[0] else "Sync failed: " + (res[1][-120:] if res else ""))))

    def confirm_sign_out(self, *_):
        dlg = Adw.AlertDialog(heading="Sign out of Pear ID?",
                              body="Removes your login from this computer. pearOS Settings will be "
                                   "signed out too. To remove this computer from your account's device "
                                   "list, use account.pearos.xyz.")
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("out", "Sign Out")
        dlg.set_response_appearance("out", Adw.ResponseAppearance.DESTRUCTIVE)
        dlg.connect("response", lambda d, r: r == "out" and (ac.sign_out(), self.check()))
        dlg.present(self.get_root())


# ---------------------------------------------------------------------- Window
class Window(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="PearTools", icon_name=APP_ID)
        self.set_default_size(680, 760)
        self.toasts = Adw.ToastOverlay()
        self.stack = Adw.ViewStack()
        self.settings = SettingsPage(self.toast)
        self.setup = SetupPage(self.toast)
        self.cleaner = CleanerPage(self.toast)
        self.drives = DrivesPage(self.toast)
        self.account = AccountPage(self.toast)
        self.stack.add_titled_with_icon(self.settings, "settings", "Settings",
                                        "preferences-system-symbolic")
        self.stack.add_titled_with_icon(self.setup, "setup", "Setup", "emblem-system-symbolic")
        self.stack.add_titled_with_icon(self.cleaner, "cleaner", "Cleaner", "edit-clear-all-symbolic")
        self.stack.add_titled_with_icon(self.drives, "drives", "Drives", "drive-harddisk-symbolic")
        self.stack.add_titled_with_icon(self.account, "account", "Account", "avatar-default-symbolic")
        self.stack.connect("notify::visible-child-name", self.on_tab)

        header = Adw.HeaderBar()
        header.set_title_widget(Adw.ViewSwitcher(stack=self.stack,
                                                 policy=Adw.ViewSwitcherPolicy.WIDE))
        tv = Adw.ToolbarView()
        tv.add_top_bar(header)
        self.toasts.set_child(self.stack)
        tv.set_content(self.toasts)
        self.set_content(tv)

    def toast(self, msg):
        self.toasts.add_toast(Adw.Toast(title=GLib.markup_escape_text(msg), timeout=5))

    def on_tab(self, *_):
        name = self.stack.get_visible_child_name()
        if name == "cleaner" and not self.cleaner.scanned:
            self.cleaner.scan()
        elif name == "setup" and not self.setup.scanned:
            self.setup.scan()
        elif name == "settings" and not self.settings.loaded:
            self.settings.load()
        elif name == "account" and not self.account.checked:
            self.account.check()

    def show_tab(self, name):
        self.stack.set_visible_child_name(name)
        self.on_tab()


class App(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)

    def do_command_line(self, cmdline):
        args = cmdline.get_arguments()[1:]
        win = self.props.active_window or Window(self)
        if "--drives" in args or "--rename" in args:
            tab = "drives"
        elif "--cleaner" in args:
            tab = "cleaner"
        elif "--account" in args:
            tab = "account"
        elif "--setup" in args:
            tab = "setup"
        else:
            tab = "settings"
        win.show_tab(tab)
        win.present()
        if "--rename" in args:
            i = args.index("--rename")
            target = args[i + 1] if i + 1 < len(args) else None
            paths = [x for x in os.environ.get("NAUTILUS_SCRIPT_SELECTED_FILE_PATHS", "").split("\n") if x]
            target = target or (paths[0] if paths else None)
            dev = dc.device_for_path(target) if target else None
            if dev:
                for d in dc.list_drives():
                    for p in d["parts"]:
                        if os.path.realpath(p["dev"]) == os.path.realpath(dev):
                            GLib.idle_add(lambda p=p: (win.drives.ask_rename(p), False)[1])
        return 0


if __name__ == "__main__":
    sys.exit(App().run(sys.argv))
