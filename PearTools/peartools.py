#!/usr/bin/python3 -I
"""PearTools for pearOS Debian Edition.

Tabs:
  Setup   - scan hardware and system, then apply or undo fixes you choose
  Cleaner - scan and clean caches, temp files, trash and other junk
  Drives  - see every drive, open it, mount/unmount it, rename it

Usage: peartools [--setup | --drives | --cleaner] [--rename PATH]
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
from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

import cleaner_core as cc  # noqa: E402
import drives_core as dc  # noqa: E402
import fixes_core as fc  # noqa: E402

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


# ---------------------------------------------------------------------- Window
class Window(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="PearTools")
        self.set_default_size(620, 720)
        self.toasts = Adw.ToastOverlay()
        self.stack = Adw.ViewStack()
        self.setup = SetupPage(self.toast)
        self.cleaner = CleanerPage(self.toast)
        self.drives = DrivesPage(self.toast)
        self.stack.add_titled_with_icon(self.setup, "setup", "Setup", "emblem-system-symbolic")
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
        name = self.stack.get_visible_child_name()
        if name == "cleaner" and not self.cleaner.scanned:
            self.cleaner.scan()
        elif name == "setup" and not self.setup.scanned:
            self.setup.scan()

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
        else:
            tab = "setup"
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
