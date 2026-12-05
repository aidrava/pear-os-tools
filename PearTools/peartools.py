#!/usr/bin/python3 -I
"""PearTools for pearOS Debian Edition.

Tabs:
  Cleaner - scan and clean caches, temp files, trash and other junk
  Drives  - see every drive, open it, mount/unmount it, rename it

Usage: peartools [--drives | --cleaner] [--rename PATH]
"""
import os
import subprocess
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

import cleaner_core as cc  # noqa: E402
import drives_core as dc  # noqa: E402

APP_ID = "xyz.pearos.PearTools"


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
        bits.append(p["mounts"][0] if mounted else "not mounted")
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


# ---------------------------------------------------------------------- Window
class Window(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="PearTools")
        self.set_default_size(620, 720)
        self.toasts = Adw.ToastOverlay()
        self.stack = Adw.ViewStack()
        self.cleaner = CleanerPage(self.toast)
        self.drives = DrivesPage(self.toast)
        self.stack.add_titled_with_icon(self.cleaner, "cleaner", "Cleaner", "edit-clear-all-symbolic")
        self.stack.add_titled_with_icon(self.drives, "drives", "Drives", "drive-harddisk-symbolic")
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
        if self.stack.get_visible_child_name() == "cleaner" and not self.cleaner.scanned:
            self.cleaner.scan()

    def show_tab(self, name):
        self.stack.set_visible_child_name(name)
        self.on_tab()


class App(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)

    def do_command_line(self, cmdline):
        args = cmdline.get_arguments()[1:]
        win = self.props.active_window or Window(self)
        tab = "drives" if ("--drives" in args or "--rename" in args) else "cleaner"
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
