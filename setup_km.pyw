"""KM setup: installs KM for this Windows user (no admin needed).

  pythonw setup_km.pyw              install (or update) and start KM
  pythonw setup_km.pyw --uninstall  remove KM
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
FILES = ["KM.pyw", "km_core.py", "km_win.py", "km_window.py", "km_page.html", "KM.ico", "setup_km.pyw"]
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
    return user32.MessageBoxW(None, text, "KM - التسطيب", flags) in (1, 6)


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
    if sys.version_info < (3, 10):
        return msg("KM محتاج Python 3.10 أو أحدث.", error=True)
    if not QUIET and not msg("هيتسطب KM على الجهاز ده:\n\n• في فولدر البرامج بتاعك (من غير صلاحيات أدمن)\n"
                             "• أيقونة على سطح المكتب وفي قايمة Start\n• يشتغل لوحده مع الويندوز\n\nتكمل؟", ask=True):
        return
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
        make_shortcut(lnk, pw, '"%s"' % app, icon, INSTALL_DIR, "ماوس وكيبورد واحد للجهازين")
    if TEST_DIR:
        print("installed to", INSTALL_DIR)
        return
    set_reg(winreg.HKEY_CURRENT_USER, RUN_KEY, {"KM": '"%s" "%s" --tray' % (pw, app)})
    set_reg(winreg.HKEY_CURRENT_USER, UNINST_KEY, {
        "DisplayName": "KM", "DisplayVersion": "4.1", "Publisher": "abanoubnasser", "DisplayIcon": icon,
        "InstallLocation": INSTALL_DIR, "NoModify": 1, "NoRepair": 1,
        "UninstallString": '"%s" "%s" --uninstall' % (pw, os.path.join(INSTALL_DIR, "setup_km.pyw"))})
    import subprocess
    subprocess.Popen([pw, app], cwd=INSTALL_DIR, creationflags=0x08000000)
    extra = ("\n\nملحوظة: النسخة القديمة KM.exe لسه شغالة - اقفلها عشان اختصار Ctrl+Alt+C يشتغل."
             if old_exe_running() else "")
    msg("KM اتسطب وبيشتغل دلوقتي.\n\n• أول مرة الويندوز هيسأل عن الـ Firewall: اختار Allow.\n"
        "• سطّبه على الجهاز التاني بنفس الطريقة، واكتب نفس الرقم السري على الجهازين." + extra)


def uninstall():
    if not QUIET and not msg("تشيل KM من الجهاز ده؟\n(الملفات اللي وصلتلك في Downloads\\KM مش هتتمسح)", ask=True):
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
    msg("KM اتشال من الجهاز.")


if __name__ == "__main__":
    try:
        uninstall() if "--uninstall" in sys.argv else install()
    except Exception as e:
        msg("التسطيب فشل:\n%s" % e, error=True)
        raise
