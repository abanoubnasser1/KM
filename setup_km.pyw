"""KM setup: installs KM for this Windows user (no admin needed).

  pythonw setup_km.pyw              install (or update) and start KM
  pythonw setup_km.pyw --uninstall  remove KM

It shows a window in KM's own style (setup_page.html), or plain Windows messages where WebView2 is missing.
--quiet asks and shows nothing. --test-dir DIR installs only into DIR: no registry, no shortcuts outside it.
"""
import ctypes
import ctypes.wintypes as wt
import json
import os
import shutil
import sys
import time
import urllib.request
import uuid
import winreg

SRC = os.path.dirname(os.path.abspath(__file__))
FILES = ["KM.pyw", "km_core.py", "km_win.py", "km_window.py", "km_page.html", "KM.ico", "KM.png",
         "setup_km.pyw", "setup_page.html"]
VERSION = "4.2"
WEBSITE = "https://abanoubnasser.com/"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
UNINST_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\KM"
TEST_DIR = sys.argv[sys.argv.index("--test-dir") + 1] if "--test-dir" in sys.argv else None
QUIET = "--quiet" in sys.argv
INSTALL_DIR = TEST_DIR or os.path.join(os.environ["LOCALAPPDATA"], "Programs", "KM")
user32 = ctypes.WinDLL("user32")


def msg(text, ask=False, error=False):
    if QUIET:
        print(text)
        return True
    flags = (0x4 | 0x20 if ask else (0x10 if error else 0x40)) | 0x80000 | 0x100000 | 0x10000
    return user32.MessageBoxW(None, text, "KM setup", flags) in (1, 6)


def pythonw():
    w = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    return w if os.path.exists(w) else sys.executable


def folder(csidl):
    buf = ctypes.create_unicode_buffer(260)
    ctypes.windll.shell32.SHGetFolderPathW(None, csidl, None, 0, buf)
    return buf.value


class GUID(ctypes.Structure):
    _fields_ = [("b", ctypes.c_ubyte * 16)]

    def __init__(self, s):
        super().__init__()
        ctypes.memmove(self.b, uuid.UUID(s).bytes_le, 16)


def _method(obj, index, *argtypes):
    vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    fn = ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, *argtypes)(vtbl[index])
    return lambda *a: fn(obj, *a)


def make_shortcut(lnk, target, args, icon, workdir, desc):
    ole32 = ctypes.windll.ole32
    ole32.CoInitialize(None)
    link = ctypes.c_void_p()
    ole32.CoCreateInstance(ctypes.byref(GUID("00021401-0000-0000-C000-000000000046")), None, 1,
                           ctypes.byref(GUID("000214F9-0000-0000-C000-000000000046")), ctypes.byref(link))
    if not link.value:
        raise OSError("can't create shortcut")
    _method(link.value, 20, wt.LPCWSTR)(target)        # SetPath
    _method(link.value, 11, wt.LPCWSTR)(args)          # SetArguments
    _method(link.value, 9, wt.LPCWSTR)(workdir)        # SetWorkingDirectory
    _method(link.value, 7, wt.LPCWSTR)(desc)           # SetDescription
    _method(link.value, 17, wt.LPCWSTR, ctypes.c_int)(icon, 0)  # SetIconLocation
    pf = ctypes.c_void_p()
    _method(link.value, 0, ctypes.c_void_p, ctypes.c_void_p)(
        ctypes.byref(GUID("0000010B-0000-0000-C000-000000000046")), ctypes.byref(pf))
    _method(pf.value, 6, wt.LPCWSTR, wt.BOOL)(lnk, True)  # IPersistFile::Save
    _method(pf.value, 2)()
    _method(link.value, 2)()


def shortcut_paths():
    if TEST_DIR:
        return [os.path.join(TEST_DIR, "KM.lnk")]
    return [os.path.join(folder(0x10), "KM.lnk"), os.path.join(folder(0x02), "KM.lnk")]  # Desktop, Start menu


def stop_running_km():
    """Close a running Python KM (it saved its window address when it started)."""
    try:
        with open(os.path.join(os.environ["APPDATA"], "KM", "window.json"), encoding="utf-8") as f:
            j = json.load(f)
        req = urllib.request.Request("http://127.0.0.1:%d/api/quit" % j["port"], data=b"{}", method="POST",
                                     headers={"X-KM-Token": j["token"], "Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=3).read()
        time.sleep(1.5)
    except Exception:
        pass


def old_exe_running():
    import subprocess
    out = subprocess.run(["tasklist", "/fo", "csv", "/nh"], capture_output=True, text=True,
                         creationflags=0x08000000).stdout.lower()
    return any(n in out for n in ('"km.exe"', '"kmbridge.exe"', '"kmbridge2.exe"', '"kmbridge3.exe"'))


def set_reg(root, path, values):
    with winreg.CreateKeyEx(root, path, 0, winreg.KEY_SET_VALUE) as k:
        for name, val in values.items():
            winreg.SetValueEx(k, name, 0, winreg.REG_DWORD if isinstance(val, int) else winreg.REG_SZ, val)


def install():
    """Install or update KM and start it. Returns a note for the user ("" if there is none); raises if it failed."""
    if sys.version_info < (3, 10):
        raise RuntimeError("KM needs Python 3.10 or newer.")
    if not TEST_DIR:
        stop_running_km()
    os.makedirs(INSTALL_DIR, exist_ok=True)
    for name in FILES:
        src, dst = os.path.join(SRC, name), os.path.join(INSTALL_DIR, name)
        if os.path.abspath(src) == os.path.abspath(dst):
            continue
        with open(src, "rb") as f:  # plain copy: drops the "downloaded from internet" mark
            data = f.read()
        with open(dst + ".new", "wb") as f:
            f.write(data)
        os.replace(dst + ".new", dst)
    shutil.rmtree(os.path.join(INSTALL_DIR, "__pycache__"), ignore_errors=True)
    app, icon, pw = os.path.join(INSTALL_DIR, "KM.pyw"), os.path.join(INSTALL_DIR, "KM.ico"), pythonw()
    for lnk in shortcut_paths():
        make_shortcut(lnk, pw, '"%s"' % app, icon, INSTALL_DIR, "One mouse and keyboard for two PCs")
    if TEST_DIR:
        print("installed to", INSTALL_DIR)
        return ""
    set_reg(winreg.HKEY_CURRENT_USER, RUN_KEY, {"KM": '"%s" "%s" --tray' % (pw, app)})
    set_reg(winreg.HKEY_CURRENT_USER, UNINST_KEY, {
        "DisplayName": "KM", "DisplayVersion": VERSION, "Publisher": "Abanoub Nasser",
        "URLInfoAbout": WEBSITE, "DisplayIcon": icon,
        "InstallLocation": INSTALL_DIR, "NoModify": 1, "NoRepair": 1,
        "UninstallString": '"%s" "%s" --uninstall' % (pw, os.path.join(INSTALL_DIR, "setup_km.pyw"))})
    import subprocess
    subprocess.Popen([pw, app], cwd=INSTALL_DIR, creationflags=0x08000000)
    return ("The old KM.exe is still running. Close it so the Ctrl+Alt+C shortcut works."
            if old_exe_running() else "")


def uninstall():
    if TEST_DIR:
        shutil.rmtree(INSTALL_DIR, ignore_errors=True)
        return
    stop_running_km()
    for lnk in shortcut_paths():
        try:
            os.remove(lnk)
        except OSError:
            pass
    for path, name in ((RUN_KEY, "KM"),):
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_SET_VALUE) as k:
                winreg.DeleteValue(k, name)
        except OSError:
            pass
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, UNINST_KEY)
    except OSError:
        pass
    shutil.rmtree(os.path.join(os.environ["APPDATA"], "KM"), ignore_errors=True)
    shutil.rmtree(INSTALL_DIR, ignore_errors=True)


# ---------------------------------------------------------------- the setup window
def window(state):
    """Show setup_page.html in a KM window until the user closes it. False if this PC can't show it."""
    import secrets
    import tempfile
    import threading
    import webbrowser
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    sys.path.insert(0, SRC)
    import km_window

    token, closed = secrets.token_urlsafe(24), threading.Event()
    with open(os.path.join(SRC, "setup_page.html"), encoding="utf-8") as f:
        page = f.read().replace("%%TOKEN%%", token).replace("%%STATE%%", state).encode()
    with open(os.path.join(SRC, "KM.png"), "rb") as f:
        icon = f.read()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def reply(self, body, kind="application/json", code=200):
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == "/icon.png":
                self.reply(icon, "image/png")
            elif self.path == "/?t=" + token:
                self.reply(page, "text/html; charset=utf-8")
            else:
                self.reply(b"", code=404)

        def do_POST(self):
            if self.headers.get("X-KM-Token") != token:
                return self.reply(b"", code=403)
            out = {}
            try:
                if self.path == "/api/install":
                    out["note"] = install()
                elif self.path == "/api/uninstall":
                    uninstall()
                elif self.path == "/api/site":
                    webbrowser.open(WEBSITE)
            except Exception as e:
                out["error"] = str(e) or repr(e)
            self.reply(json.dumps(out).encode())
            if self.path == "/api/close":
                closed.set()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    km_window.WIDTH, km_window.HEIGHT = 620, 480
    km_window.MIN_WIDTH, km_window.MIN_HEIGHT = 560, 440
    temp = tempfile.mkdtemp(prefix="KM-setup-")
    try:
        win = km_window.Window("http://127.0.0.1:%d/?t=%s" % (server.server_port, token),
                               os.path.join(temp, "webview"), os.path.join(temp, "icons"))
        if not win.open():
            return False
        seen, start = False, time.time()
        while not closed.wait(0.2):  # Alt+F4 only hides a KM window, so watch for that too
            visible = bool(user32.IsWindowVisible(wt.HWND(win.hwnd)))
            seen = seen or visible
            if (seen and not visible) or (not seen and time.time() - start > 25):
                break
        return seen
    finally:
        server.shutdown()
        shutil.rmtree(temp, ignore_errors=True)


def main():
    removing = "--uninstall" in sys.argv
    if not QUIET:
        try:
            if window("remove" if removing else "ask"):
                return
        except Exception as e:
            print("setup window:", repr(e))
    # Quiet, or no WebView2 here: plain messages instead.
    if removing:
        if msg("Remove KM from this PC?\n(The files you received in Downloads\\KM stay.)", ask=True):
            uninstall()
            msg("KM was removed from this PC.")
    elif msg("Install KM on this PC?\n\n• In your own programs folder, no administrator rights\n"
             "• With an icon on the desktop and in the Start menu\n• Starts together with Windows", ask=True):
        note = install()
        if msg("KM is installed and running.\n\n• When Windows asks about the firewall, choose Allow.\n"
               "• Install it on the other PC the same way, and type the same PIN on both.\n\n" + (note + "\n\n" if note else "")
               + "KM is made by Abanoub Nasser. Visit abanoubnasser.com for more free tools?", ask=True) and not QUIET:
            os.startfile(WEBSITE)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        msg("Setup failed:\n%s" % e, error=True)
        raise
