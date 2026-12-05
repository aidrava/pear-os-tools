"""PearTools account logic: sign in to Pear ID the same way pearOS Settings does.

Compatible with /usr/share/extras/system-settings/pearID:
  * same API (account.pearos.xyz/api, or $PEARID_API_URL),
  * same token storage (Secret Service: service=pearid key=token, i.e. KDE Wallet;
    falls back to ~/.pearid_token with 0600 permissions),
  * same device ID, so the computer shows up as the same device.

Differences from the pearOS scripts:
  * the request body is real JSON, so passwords with " or \\ work,
  * the password is never put on a command line,
  * syncing the installed-apps list is optional.
"""
import glob
import hashlib
import json
import os
import socket
import subprocess
import urllib.error
import urllib.request

API = os.environ.get("PEARID_API_URL", "https://account.pearos.xyz/api").rstrip("/")
WEBSITE = "https://account.pearos.xyz/"
TOKEN_FILE = os.path.expanduser("~/.pearid_token")
SYNC_SCRIPT = "/usr/share/extras/system-settings/pearID/sync_apps.sh"
TIMEOUT = 15


class AccountError(Exception):
    pass


# ------------------------------------------------------------------ token
def _secret(args, data=None):
    try:
        r = subprocess.run(["secret-tool", *args], input=data, capture_output=True, text=True,
                           timeout=20)
        return r.returncode, r.stdout
    except (OSError, subprocess.TimeoutExpired):
        return 1, ""


def get_token():
    rc, out = _secret(["lookup", "service", "pearid", "key", "token"])
    if rc == 0 and out.strip():
        return out.strip()
    try:
        with open(TOKEN_FILE) as f:
            return f.read().strip() or None
    except OSError:
        return None


def save_token(token):
    rc, _ = _secret(["store", "--label=PearID API Token", "service", "pearid", "key", "token"],
                    data=token)
    if rc == 0:
        return "KDE Wallet"
    fd = os.open(TOKEN_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(token)
    return TOKEN_FILE


def delete_token():
    _secret(["clear", "service", "pearid", "key", "token"])
    try:
        os.unlink(TOKEN_FILE)
    except OSError:
        pass


# -------------------------------------------------------------- device id
def device_id():
    """Same result as pearID/device_id.sh run as the user."""
    raw = ""
    for p in ("/sys/class/dmi/id/product_uuid", "/sys/class/dmi/id/board_serial",
              "/sys/class/dmi/id/chassis_serial"):
        try:
            with open(p) as f:
                raw += f.read().rstrip("\n")
        except OSError:
            pass
    if not raw:
        mac = ""
        for p in sorted(glob.glob("/sys/class/net/*/address")):
            try:
                with open(p) as f:
                    mac = f.read().strip()
                break
            except OSError:
                continue
        raw = socket.gethostname() + mac
    return hashlib.sha256(raw.encode()).hexdigest()


# -------------------------------------------------------------------- api
def _request(method, path, body=None, token=None):
    headers = {"Content-Type": "application/json", "User-Agent": "PearTools"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"{API}/{path}", data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            payload = json.loads(e.read() or b"{}")
        except ValueError:
            payload = {}
        return e.code, payload
    except (urllib.error.URLError, socket.timeout, OSError):
        raise AccountError("Can't reach the Pear ID server. Check your internet connection.")
    except ValueError:
        raise AccountError("The Pear ID server sent an unexpected reply.")


def sign_in(email, password):
    """Returns where the login was saved. Raises AccountError."""
    email = email.strip()
    if "@" not in email or "." not in email.split("@")[-1]:
        raise AccountError("Enter a valid email address.")
    if not password:
        raise AccountError("Enter your password.")
    code, data = _request("POST", "login.php", {
        "email": email, "password": password,
        "device_id": device_id(), "device_name": socket.gethostname(),
    })
    if code == 200 and data.get("token"):
        return save_token(data["token"])
    if code == 401:
        raise AccountError(data.get("error") or "Wrong email or password.")
    raise AccountError(data.get("error") or f"Sign-in failed (error {code}).")


def current_user():
    """{'first_name','last_name','email',...} if signed in, None if not. Raises AccountError
    when offline (so a lost connection doesn't look like being signed out)."""
    token = get_token()
    if not token:
        return None
    code, data = _request("GET", "user.php", token=token)
    if code == 200 and isinstance(data.get("user"), dict):
        return data["user"]
    if code == 401:
        delete_token()  # expired, same as pearOS does
        return None
    raise AccountError(data.get("error") or f"Couldn't load your account (error {code}).")


def sign_out():
    delete_token()


def sync_apps():
    """Upload the installed-apps list with pearOS's own sync script. Returns (ok, output)."""
    if not os.path.exists(SYNC_SCRIPT):
        return False, "pearOS app sync isn't installed on this system."
    try:
        r = subprocess.run(["bash", SYNC_SCRIPT], capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, str(e)
    return r.returncode == 0, (r.stdout + r.stderr).strip()


# --------------------------------------------------------- profile picture
FACE = os.path.expanduser("~/.face")
FACE_ICON = os.path.expanduser("~/.face.icon")
ACCOUNTS_PATH = "/org/freedesktop/Accounts/User%d" % os.getuid()
# The pearOS login screen theme (sddm pearOS-dark) always shows this one file.
LOGIN_FACE = "/usr/share/extras/.face.icon"
LOGIN_BACKUP = os.path.expanduser("~/.local/share/peartools/login-face-original.png")


def picture_path():
    """The local profile picture pearOS uses (~/.face.icon), if any."""
    for p in (FACE_ICON, FACE):
        if os.path.isfile(p) and os.path.getsize(p) > 0:
            return p
    return None


def _backup_picture():
    """Keep the picture that was there before PearTools first changed it."""
    cur = picture_path()
    dest = os.path.expanduser("~/.local/share/peartools/face-original.png")
    if cur and not os.path.exists(dest):
        try:
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with open(cur, "rb") as a, open(dest, "wb") as b:
                b.write(a.read())
        except OSError:
            pass


def set_picture(src):
    """Crop src to a centred square, save 512px PNGs to ~/.face.icon and ~/.face, and tell
    AccountsService (login screen and lock screen). Stays on this computer: Pear ID has
    no picture upload. Raises AccountError."""
    import gi
    gi.require_version("GdkPixbuf", "2.0")
    from gi.repository import GdkPixbuf, GLib
    try:
        pb = GdkPixbuf.Pixbuf.new_from_file(src)
        pb = pb.apply_embedded_orientation() or pb
    except GLib.Error:
        raise AccountError("That file isn't an image PearTools can read.")
    side = min(pb.get_width(), pb.get_height())
    pb = pb.new_subpixbuf((pb.get_width() - side) // 2, (pb.get_height() - side) // 2, side, side)
    pb = pb.scale_simple(512, 512, GdkPixbuf.InterpType.HYPER) if side != 512 else pb
    _backup_picture()
    tmp = FACE_ICON + ".tmp"
    try:
        pb.savev(tmp, "png", [], [])
        os.chmod(tmp, 0o644)
        os.replace(tmp, FACE_ICON)
        with open(FACE_ICON, "rb") as a, open(FACE + ".tmp", "wb") as b:
            b.write(a.read())
        os.replace(FACE + ".tmp", FACE)
    except (OSError, GLib.Error) as e:
        raise AccountError(f"Couldn't save the picture: {e}")
    _accounts_icon(FACE_ICON)
    return set_login_picture(FACE_ICON)


def set_login_picture(src):
    """Copy src to the login screen picture. Returns None when done, or the pkexec command
    to run when the file isn't writable (pearOS normally makes it writable by everyone)."""
    if not os.path.isdir(os.path.dirname(LOGIN_FACE)):
        return None  # not the pearOS login theme
    if os.path.exists(LOGIN_FACE) and not os.path.exists(LOGIN_BACKUP):
        try:
            os.makedirs(os.path.dirname(LOGIN_BACKUP), exist_ok=True)
            with open(LOGIN_FACE, "rb") as a, open(LOGIN_BACKUP, "wb") as b:
                b.write(a.read())
        except OSError:
            pass
    try:
        with open(src, "rb") as a:
            data = a.read()
        with open(LOGIN_FACE, "wb") as b:  # in place: keeps owner and permissions
            b.write(data)
        return None
    except OSError:
        return ["pkexec", "/usr/bin/install", "-m644", src, LOGIN_FACE]


def remove_picture():
    _backup_picture()
    for p in (FACE_ICON, FACE):
        try:
            os.unlink(p)
        except OSError:
            pass
    _accounts_icon("")
    if os.path.exists(LOGIN_BACKUP):  # put back the login picture pearOS shipped
        return set_login_picture(LOGIN_BACKUP)
    return None


def _accounts_icon(path):
    """Best effort: AccountsService copies the file for SDDM. No password needed for
    your own account; ignored if the service isn't there."""
    from gi.repository import Gio, GLib
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
        bus.call_sync("org.freedesktop.Accounts", ACCOUNTS_PATH, "org.freedesktop.Accounts.User",
                      "SetIconFile", GLib.Variant("(s)", (path,)), None, 0, 20000, None)
    except GLib.Error:
        pass
