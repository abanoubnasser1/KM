"""KM's own window: no Windows title bar (the page draws the buttons), web content by the Edge WebView2 runtime
that ships with Windows 11. Pure ctypes; if anything is missing, start() returns False and KM uses an Edge app window."""
import ctypes
import ctypes.wintypes as wt
import os
import platform
import queue
import threading
import uuid
import winreg

from km_core import user32, kernel32, _sig, WNDPROC, LRESULT
from km_win import WNDCLASSW, cached_icon

CLASS = "KMMainWindow"
WIDTH, HEIGHT = 1040, 660          # at 100% scaling
MIN_WIDTH, MIN_HEIGHT = 780, 495
WM_CALL = 0x8001
HR = ctypes.c_long
P = ctypes.c_void_p


class NCCALCSIZE_PARAMS(ctypes.Structure):
    _fields_ = [("rgrc", wt.RECT * 3), ("lppos", P)]


class MINMAXINFO(ctypes.Structure):
    _fields_ = [("ptReserved", wt.POINT), ("ptMaxSize", wt.POINT), ("ptMaxPosition", wt.POINT),
                ("ptMinTrackSize", wt.POINT), ("ptMaxTrackSize", wt.POINT)]


_sig(user32.GetClientRect, wt.BOOL, wt.HWND, ctypes.POINTER(wt.RECT))
_sig(user32.GetDpiForWindow, wt.UINT, wt.HWND)
_sig(user32.GetDpiForSystem, wt.UINT)
_sig(user32.GetSystemMetricsForDpi, ctypes.c_int, ctypes.c_int, wt.UINT)
_sig(user32.SetWindowPos, wt.BOOL, wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.UINT)
_sig(user32.IsZoomed, wt.BOOL, wt.HWND)
_sig(user32.ReleaseCapture, wt.BOOL)
_sig(user32.LoadCursorW, P, P, P)
_sig(user32.SendMessageW, LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
_sig(user32.SystemParametersInfoW, wt.BOOL, wt.UINT, wt.UINT, P, wt.UINT)
_sig(user32.SetTimer, ctypes.c_size_t, wt.HWND, ctypes.c_size_t, wt.UINT, P)
_sig(user32.KillTimer, wt.BOOL, wt.HWND, ctypes.c_size_t)


# ---------------------------------------------------------------- tiny COM layer
def _guid(s):
    return (ctypes.c_ubyte * 16)(*uuid.UUID(s).bytes_le)


def com(obj, index, *argtypes):
    """Method number `index` of a COM object; raises OSError on failure."""
    vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(P))).contents
    fn = ctypes.WINFUNCTYPE(ctypes.HRESULT, P, *argtypes)(vtbl[index])
    return lambda *a: fn(obj, *a)


def com_get(obj, index):
    out = P()
    com(obj, index, ctypes.POINTER(P))(ctypes.byref(out))
    return out.value


def com_query(obj, iid):
    out = P()
    com(obj, 0, P, ctypes.POINTER(P))(ctypes.byref(_guid(iid)), ctypes.byref(out))
    return out.value


def _addref(obj):
    vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(P))).contents
    ctypes.WINFUNCTYPE(ctypes.c_ulong, P)(vtbl[1])(obj)


class Handler:
    """A COM callback object with one method: Invoke(a, b). Kept alive by whoever created it."""
    _QI = ctypes.WINFUNCTYPE(HR, P, P, ctypes.POINTER(P))
    _REF = ctypes.WINFUNCTYPE(ctypes.c_ulong, P)
    _INV = ctypes.WINFUNCTYPE(HR, P, P, P)

    def __init__(self, iid, fn):
        ok = {uuid.UUID(iid).bytes_le, uuid.UUID("00000000-0000-0000-C000-000000000046").bytes_le}

        def qi(this, riid, out):
            if ctypes.string_at(riid, 16) in ok:
                out[0] = this
                return 0
            out[0] = None
            return -2147467262  # E_NOINTERFACE

        def invoke(_this, a, b):
            try:
                fn(a, b)
            except Exception as e:
                print("window callback:", repr(e))
            return 0
        self._fns = (self._QI(qi), self._REF(lambda _t: 1), self._REF(lambda _t: 1), self._INV(invoke))
        self._vtbl = (P * 4)(*[ctypes.cast(f, P) for f in self._fns])
        self._obj = (P * 1)(ctypes.addressof(self._vtbl))
        self.ptr = ctypes.addressof(self._obj)


def runtime_dll():
    arch = "arm64" if "ARM64" in platform.machine().upper() else ("x64" if ctypes.sizeof(P) == 8 else "x86")
    guid = r"Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
    for root, base in ((winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node"), (winreg.HKEY_LOCAL_MACHINE, "SOFTWARE"),
                       (winreg.HKEY_CURRENT_USER, "Software")):
        try:
            with winreg.OpenKey(root, base + "\\" + guid) as k:
                folder = os.path.join(winreg.QueryValueEx(k, "location")[0], winreg.QueryValueEx(k, "pv")[0])
        except OSError:
            continue
        dll = os.path.join(folder, "EBWebView", arch, "EmbeddedBrowserWebView.dll")
        if os.path.exists(dll):
            return dll
    return None


# ---------------------------------------------------------------- the window
class Window(threading.Thread):
    def __init__(self, url, data_dir, icon_dir):
        super().__init__(daemon=True)
        self.url, self.data_dir, self.icon_dir = url, data_dir, icon_dir
        self.hwnd = None
        self.controller = self.view = None
        self.calls = queue.SimpleQueue()
        self.done = threading.Event()   # set once the web view exists or failed
        self.failed = False
        self.want_show = False
        self.page_ready = False

    def open(self):
        """Create the window (or bring it back). False if this PC can't show it."""
        if not self.is_alive() and not self.done.is_set():
            self.start()
        self.done.wait(20)
        if self.failed or not self.controller:
            return False
        self._post(self._show)
        return True

    def _post(self, fn):
        self.calls.put(fn)
        user32.PostMessageW(self.hwnd, WM_CALL, 0, 0)

    def _fail(self, why):
        print("window:", why)
        self.failed = True
        self.done.set()

    def run(self):
        try:
            self._run()
        except Exception as e:
            self._fail(repr(e))

    def _run(self):
        dll = runtime_dll()
        if not dll:
            return self._fail("no WebView2 runtime")
        ole32 = ctypes.WinDLL("ole32")
        ole32.CoInitializeEx(None, 2)
        self.ole32 = ole32
        ole32.CoTaskMemFree.argtypes = [P]
        inst = kernel32.GetModuleHandleW(None)
        self._proc = WNDPROC(self._wndproc)
        wc = WNDCLASSW()
        wc.lpfnWndProc, wc.hInstance, wc.lpszClassName = self._proc, inst, CLASS
        wc.hCursor = user32.LoadCursorW(None, P(32512))
        wc.hbrBackground = ctypes.windll.gdi32.CreateSolidBrush(0xFBF4F3)
        user32.RegisterClassW(ctypes.byref(wc))
        s = user32.GetDpiForSystem() / 96
        work = wt.RECT()
        user32.SystemParametersInfoW(0x30, 0, ctypes.byref(work), 0)
        ww, wh = work.right - work.left, work.bottom - work.top
        w, h = min(int(WIDTH * s), int(ww * .96)), min(int(HEIGHT * s), int(wh * .96))
        self.hwnd = user32.CreateWindowExW(0, CLASS, "KM", 0x00CF0000 | 0x02000000,  # OVERLAPPEDWINDOW | CLIPCHILDREN
                                           work.left + (ww - w) // 2, work.top + (wh - h) // 2, w, h,
                                           None, None, inst, None)
        if not self.hwnd:
            return self._fail("no window")
        for which, metric in ((0, 49), (1, 11)):  # small + big icon
            size = user32.GetSystemMetrics(metric) or 32
            ic = user32.LoadImageW(None, cached_icon(self.icon_dir, size), 1, size, size, 0x10)
            user32.SendMessageW(self.hwnd, 0x80, which, ic or 0)
        user32.SetWindowPos(self.hwnd, None, 0, 0, 0, 0, 0x37)  # FRAMECHANGED: drop the title bar

        os.makedirs(self.data_dir, exist_ok=True)
        lib = ctypes.WinDLL(dll)
        create = lib.CreateWebViewEnvironmentWithOptionsInternal
        create.restype = HR
        create.argtypes = [ctypes.c_bool, ctypes.c_int, wt.LPCWSTR, P, P]
        self._h_env = Handler("4E8A3389-C9D8-4BD2-B6B5-124FEE6CC14D", self._on_env)
        self._h_ctl = Handler("6C4819F3-C9B7-4260-8127-C9F5BDE7F68C", self._on_controller)
        self._h_msg = Handler("57213F19-00E6-49FA-8E07-898EA01ECBD2", self._on_message)
        hr = create(True, 0, self.data_dir, None, self._h_env.ptr)
        if hr < 0:
            return self._fail("environment 0x%08X" % (hr & 0xFFFFFFFF))
        msg = wt.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

    def _on_env(self, hr, env):
        if not env:
            return self._fail("environment callback 0x%08X" % ((hr or 0) & 0xFFFFFFFF))
        _addref(env)
        self.env = env
        com(env, 3, wt.HWND, P)(self.hwnd, self._h_ctl.ptr)

    def _on_controller(self, hr, ctl):
        if not ctl:
            return self._fail("controller 0x%08X" % ((hr or 0) & 0xFFFFFFFF))
        try:
            _addref(ctl)
            view = com_get(ctl, 25)
            st = com_get(view, 3)
            for index in (9, 11, 13, 17):  # status bar, dev tools, context menu, zoom keys: off
                com(st, index + 1, wt.BOOL)(False)
            for iid, index, val in (("FDB5AB74-AF33-4854-84F0-0A631DEB5EBA", 24, False),   # F5, Ctrl+P...
                                    ("0528A73B-E92D-49F4-927A-E547DDDAA37D", 38, True)):   # header drags the window
                try:
                    com(com_query(st, iid), index, wt.BOOL)(val)
                except OSError:
                    pass
            token = ctypes.c_int64()
            com(view, 34, P, P)(self._h_msg.ptr, ctypes.byref(token))
            self.view, self.controller = view, ctl
            self._fit()
            com(view, 5, wt.LPCWSTR)(self.url)
            user32.SetTimer(self.hwnd, 1, 4000, None)  # show it even if the page never says "ready"
        except Exception as e:
            return self._fail(repr(e))
        self.done.set()

    def _on_message(self, _sender, args):
        out = P()
        com(args, 5, ctypes.POINTER(P))(ctypes.byref(out))
        m = ctypes.wstring_at(out.value)
        self.ole32.CoTaskMemFree(out)
        h = self.hwnd
        if m == "ready":
            self._ready()
        elif m == "min":
            user32.ShowWindow(h, 6)
        elif m == "max":
            user32.ShowWindow(h, 9 if user32.IsZoomed(h) else 3)
        elif m == "close":
            user32.PostMessageW(h, 0x10, 0, 0)
        elif m == "drag":
            user32.ReleaseCapture()
            user32.PostMessageW(h, 0xA1, 2, 0)

    def _ready(self):
        user32.KillTimer(self.hwnd, 1)
        self.page_ready = True
        if self.want_show:
            self._show()

    def _show(self):
        self.want_show = True
        if not self.page_ready:
            return
        com(self.controller, 4, wt.BOOL)(True)
        user32.ShowWindow(self.hwnd, 9 if user32.IsIconic(self.hwnd) else 5)
        user32.SetForegroundWindow(self.hwnd)

    def _fit(self):
        if self.controller:
            r = wt.RECT()
            user32.GetClientRect(self.hwnd, ctypes.byref(r))
            if r.right and r.bottom:
                com(self.controller, 6, wt.RECT)(r)

    def _wndproc(self, h, msg, w, l):
        try:
            if msg == WM_CALL:
                while not self.calls.empty():
                    self.calls.get()()
                return 0
            if msg == 0x83 and w:  # NCCALCSIZE: keep the resize borders, give the title bar area to the page
                p = NCCALCSIZE_PARAMS.from_address(l)
                top = p.rgrc[0].top
                r = user32.DefWindowProcW(h, msg, w, l)
                if user32.IsZoomed(h):
                    d = user32.GetDpiForWindow(h) or 96
                    top += user32.GetSystemMetricsForDpi(33, d) + user32.GetSystemMetricsForDpi(92, d)
                p.rgrc[0].top = top
                return r
            if msg == 0x24:  # GETMINMAXINFO
                s = (user32.GetDpiForWindow(h) or 96) / 96
                m = MINMAXINFO.from_address(l)
                m.ptMinTrackSize.x, m.ptMinTrackSize.y = int(MIN_WIDTH * s), int(MIN_HEIGHT * s)
                return 0
            if msg == 0x05:  # SIZE
                if w != 1:
                    self._fit()
                return 0
            if msg == 0x03 and self.controller:  # MOVE
                com(self.controller, 23)()
            if msg == 0x07 and self.controller:  # SETFOCUS: hand the keyboard to the page
                com(self.controller, 12, ctypes.c_int)(0)
                return 0
            if msg == 0x2E0:  # DPICHANGED
                r = wt.RECT.from_address(l)
                user32.SetWindowPos(h, None, r.left, r.top, r.right - r.left, r.bottom - r.top, 0x14)
                return 0
            if msg == 0x113:
                self._ready()
                return 0
            if msg == 0x10:  # CLOSE: hide, KM keeps running next to the clock
                self.want_show = False
                user32.ShowWindow(h, 0)
                com(self.controller, 4, wt.BOOL)(False)
                return 0
        except Exception as e:
            print("window:", repr(e))
        return user32.DefWindowProcW(h, msg, w, l)
