"""KM Windows helpers: icon drawing, clipboard (text + files), tray icon, hotkey, file/folder pickers."""
import ctypes
import ctypes.wintypes as wt
import os
import queue
import struct
import threading
import time
import zlib

from km_core import user32, kernel32, shell32, _sig, WNDPROC, LRESULT

# ---------------------------------------------------------------- icon drawing (pure Python)
BADGES = {0: (148, 163, 184), 1: (245, 158, 11), 2: (34, 197, 94), 3: (6, 182, 212), 4: (168, 85, 247)}


def _rr(u, v, x0, y0, x1, y1, r):
    if u < x0 or u > x1 or v < y0 or v > y1:
        return False
    cx = min(max(u, x0 + r), x1 - r)
    cy = min(max(v, y0 + r), y1 - r)
    return (u - cx) ** 2 + (v - cy) ** 2 <= r * r


def _tri(u, v, a, b, c):
    def s(p, q, r):
        return (p[0] - r[0]) * (q[1] - r[1]) - (q[0] - r[0]) * (p[1] - r[1])
    d1, d2, d3 = s((u, v), a, b), s((u, v), b, c), s((u, v), c, a)
    return not (((d1 < 0) or (d2 < 0) or (d3 < 0)) and ((d1 > 0) or (d2 > 0) or (d3 > 0)))


WHITE = (255, 255, 255)
SCREEN = (199, 210, 254)


def _sample(u, v, badge):
    if badge is not None:
        d = (u - 0.77) ** 2 + (v - 0.77) ** 2
        if d <= 0.17 ** 2:
            return BADGES[badge]
        if d <= 0.225 ** 2:
            return WHITE
    if not _rr(u, v, 0.03, 0.03, 0.97, 0.97, 0.22):
        return None
    for x0 in (0.12, 0.54):  # two screens
        x1 = x0 + 0.34
        if _rr(u, v, x0, 0.22, x1, 0.56, 0.04):
            return SCREEN if (x0 + 0.04 < u < x1 - 0.04 and 0.26 < v < 0.52) else WHITE
        m = (x0 + x1) / 2
        if (m - 0.03 < u < m + 0.03 and 0.56 <= v < 0.62) or (m - 0.09 < u < m + 0.09 and 0.62 <= v < 0.655):
            return WHITE
    if 0.29 < u < 0.71 and 0.765 < v < 0.815:  # two-way arrow
        return WHITE
    if _tri(u, v, (0.18, 0.79), (0.32, 0.70), (0.32, 0.88)) or _tri(u, v, (0.82, 0.79), (0.68, 0.70), (0.68, 0.88)):
        return WHITE
    t = (u + v) / 2  # indigo -> violet gradient
    return (int(110 - 40 * t), int(105 - 55 * t), int(250 - 20 * t))


def render(size, badge=None):
    ss = 4 if size <= 48 else (3 if size <= 96 else 2)
    out = bytearray(size * size * 4)
    n = ss * ss
    offs = [((i + 0.5) / ss) for i in range(ss)]
    for y in range(size):
        for x in range(size):
            r = g = b = a = 0
            for oy in offs:
                v = (y + oy) / size
                for ox in offs:
                    c = _sample((x + ox) / size, v, badge)
                    if c:
                        r += c[0]
                        g += c[1]
                        b += c[2]
                        a += 1
            if a:
                i = (y * size + x) * 4
                out[i:i + 4] = bytes((r // a, g // a, b // a, a * 255 // n))
    return bytes(out)


def png_bytes(size, rgba):
    raw = b"".join(b"\0" + rgba[y * size * 4:(y + 1) * size * 4] for y in range(size))

    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)) +
            chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def _dib(size, rgba):
    rows = []
    for y in range(size - 1, -1, -1):
        row = rgba[y * size * 4:(y + 1) * size * 4]
        b = bytearray(row)
        b[0::4], b[2::4] = row[2::4], row[0::4]
        rows.append(bytes(b))
    return (struct.pack("<IiiHHIIiiII", 40, size, size * 2, 1, 32, 0, 0, 0, 0, 0, 0) + b"".join(rows) +
            b"\0" * (((size + 31) // 32) * 4 * size))


def ico_bytes(images):
    head = struct.pack("<HHH", 0, 1, len(images))
    entries, data, off = b"", b"", 6 + 16 * len(images)
    for size, rgba in images:
        blob = png_bytes(size, rgba) if size >= 256 else _dib(size, rgba)
        entries += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(blob), off + len(data))
        data += blob
    return head + entries + data


def cached_icon(folder, size, badge=None, kind="ico"):
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, "km2-%s-%d.%s" % ("x" if badge is None else badge, size, kind))
    if not os.path.exists(path):
        rgba = render(size, badge)
        data = png_bytes(size, rgba) if kind == "png" else ico_bytes([(size, rgba)])
        with open(path + ".tmp", "wb") as f:
            f.write(data)
        os.replace(path + ".tmp", path)
    return path


# ---------------------------------------------------------------- Win32 signatures
_sig(user32.OpenClipboard, wt.BOOL, wt.HWND)
_sig(user32.CloseClipboard, wt.BOOL)
_sig(user32.EmptyClipboard, wt.BOOL)
_sig(user32.GetClipboardData, wt.HANDLE, wt.UINT)
_sig(user32.SetClipboardData, wt.HANDLE, wt.UINT, wt.HANDLE)
_sig(user32.IsClipboardFormatAvailable, wt.BOOL, wt.UINT)
_sig(user32.GetClipboardSequenceNumber, wt.DWORD)
_sig(user32.RegisterClipboardFormatW, wt.UINT, wt.LPCWSTR)
_sig(user32.CreateWindowExW, wt.HWND, wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int, ctypes.c_int,
     ctypes.c_int, ctypes.c_int, wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID)
_sig(user32.DestroyWindow, wt.BOOL, wt.HWND)
_sig(user32.DefWindowProcW, LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
_sig(user32.RegisterWindowMessageW, wt.UINT, wt.LPCWSTR)
_sig(user32.RegisterHotKey, wt.BOOL, wt.HWND, ctypes.c_int, wt.UINT, wt.UINT)
_sig(user32.CreatePopupMenu, wt.HMENU)
_sig(user32.AppendMenuW, wt.BOOL, wt.HMENU, wt.UINT, ctypes.c_size_t, wt.LPCWSTR)
_sig(user32.TrackPopupMenu, wt.BOOL, wt.HMENU, wt.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.HWND, ctypes.c_void_p)
_sig(user32.DestroyMenu, wt.BOOL, wt.HMENU)
_sig(user32.SetForegroundWindow, wt.BOOL, wt.HWND)
_sig(user32.ShowWindow, wt.BOOL, wt.HWND, ctypes.c_int)
_sig(user32.IsIconic, wt.BOOL, wt.HWND)
_sig(user32.FindWindowW, wt.HWND, wt.LPCWSTR, wt.LPCWSTR)
_sig(user32.LoadImageW, wt.HANDLE, wt.HINSTANCE, wt.LPCWSTR, wt.UINT, ctypes.c_int, ctypes.c_int, wt.UINT)
_sig(user32.DestroyIcon, wt.BOOL, wt.HICON)
_sig(user32.PostQuitMessage, None, ctypes.c_int)
_sig(user32.MessageBoxW, ctypes.c_int, wt.HWND, wt.LPCWSTR, wt.LPCWSTR, wt.UINT)
_sig(kernel32.GlobalAlloc, wt.HGLOBAL, wt.UINT, ctypes.c_size_t)
_sig(kernel32.GlobalLock, ctypes.c_void_p, wt.HGLOBAL)
_sig(kernel32.GlobalUnlock, wt.BOOL, wt.HGLOBAL)
_sig(kernel32.GlobalFree, wt.HGLOBAL, wt.HGLOBAL)
_sig(kernel32.CreateMutexW, wt.HANDLE, ctypes.c_void_p, wt.BOOL, wt.LPCWSTR)
_sig(shell32.DragQueryFileW, wt.UINT, wt.HANDLE, wt.UINT, wt.LPWSTR, wt.UINT)


def message_box(text, title="KM", error=False):
    user32.MessageBoxW(None, text, title, (0x10 if error else 0x40) | 0x80000 | 0x100000 | 0x10000)


def single_instance(name):
    kernel32.CreateMutexW(None, False, name)
    return ctypes.get_last_error() != 183


def find_ui_window():
    return user32.FindWindowW("Chrome_WidgetWin_1", "KM")


def focus_window(h):
    if user32.IsIconic(h):
        user32.ShowWindow(h, 9)
    user32.ShowWindow(h, 5)
    user32.SetForegroundWindow(h)


# ---------------------------------------------------------------- clipboard
CF_UNICODETEXT, CF_HDROP = 13, 15


def _global(data):
    h = kernel32.GlobalAlloc(0x42, len(data))
    p = kernel32.GlobalLock(h)
    ctypes.memmove(p, data, len(data))
    kernel32.GlobalUnlock(h)
    return h


class Clipboard(threading.Thread):
    """All clipboard work happens on this one thread (it owns a hidden window)."""

    def __init__(self, on_text):
        super().__init__(daemon=True)
        self.on_text = on_text  # called with new local text (not our own writes)
        self.q = queue.Queue()
        self.enabled = True
        self.ignore = None
        self.last = None
        self.hwnd = None
        self.start()

    def _open(self):
        for _ in range(25):
            if user32.OpenClipboard(self.hwnd):
                return True
            time.sleep(0.02)
        return False

    def call(self, fn, *a):
        """Run fn on the clipboard thread and wait for its result."""
        box, ev = [], threading.Event()
        self.q.put((fn, a, box, ev))
        ev.wait(5)
        return box[0] if box else None

    def run(self):
        self.hwnd = user32.CreateWindowExW(0, "STATIC", "KMclip", 0, 0, 0, 0, 0, wt.HWND(-3), None, None, None)
        seq = user32.GetClipboardSequenceNumber()
        due = None
        while True:
            try:
                fn, a, box, ev = self.q.get(timeout=0.15)
                try:
                    box.append(fn(*a))
                except Exception:
                    box.append(None)
                ev.set()
                continue
            except queue.Empty:
                pass
            s = user32.GetClipboardSequenceNumber()
            if s != seq:
                seq, due = s, time.time() + 0.12  # wait a moment: apps often write several times
            if due and time.time() >= due:
                due = None
                if s != self.ignore and self.enabled:
                    t = self._get_text()
                    if t and t != self.last:
                        self.last = t
                        try:
                            self.on_text(t)
                        except Exception:
                            pass

    def _get_text(self):
        if not user32.IsClipboardFormatAvailable(CF_UNICODETEXT) or not self._open():
            return None
        try:
            h = user32.GetClipboardData(CF_UNICODETEXT)
            p = kernel32.GlobalLock(h) if h else None
            if not p:
                return None
            try:
                return ctypes.wstring_at(p)
            finally:
                kernel32.GlobalUnlock(h)
        finally:
            user32.CloseClipboard()

    def _set(self, items):
        if not self._open():
            return False
        try:
            user32.EmptyClipboard()
            for fmt, data in items:
                h = _global(data)
                if not user32.SetClipboardData(fmt, h):
                    kernel32.GlobalFree(h)
        finally:
            user32.CloseClipboard()
        self.ignore = user32.GetClipboardSequenceNumber()
        return True

    def _set_text(self, text):
        self.last = text
        return self._set([(CF_UNICODETEXT, (text + "\0").encode("utf-16-le"))])

    def _set_files(self, paths):
        drop = struct.pack("<IiiII", 20, 0, 0, 0, 1) + ("\0".join(paths) + "\0\0").encode("utf-16-le")
        effect = user32.RegisterClipboardFormatW("Preferred DropEffect")
        return self._set([(CF_HDROP, drop), (effect, struct.pack("<I", 1))])

    def _get_files(self):
        if not user32.IsClipboardFormatAvailable(CF_HDROP) or not self._open():
            return []
        try:
            h = user32.GetClipboardData(CF_HDROP)
            if not h:
                return []
            out = []
            for i in range(shell32.DragQueryFileW(h, 0xFFFFFFFF, None, 0)):
                n = shell32.DragQueryFileW(h, i, None, 0)
                buf = ctypes.create_unicode_buffer(n + 1)
                shell32.DragQueryFileW(h, i, buf, n + 1)
                out.append(buf.value)
            return out
        finally:
            user32.CloseClipboard()

    def set_text(self, text):
        return self.call(self._set_text, text)

    def set_files(self, paths):
        return self.call(self._set_files, paths)

    def get_files(self):
        return self.call(self._get_files) or []

    def get_text(self):
        return self.call(self._get_text)


# ---------------------------------------------------------------- tray icon + Ctrl+Alt+C
class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("hWnd", wt.HWND), ("uID", wt.UINT), ("uFlags", wt.UINT),
                ("uCallbackMessage", wt.UINT), ("hIcon", wt.HICON), ("szTip", wt.WCHAR * 128),
                ("dwState", wt.DWORD), ("dwStateMask", wt.DWORD), ("szInfo", wt.WCHAR * 256),
                ("uVersion", wt.UINT), ("szInfoTitle", wt.WCHAR * 64), ("dwInfoFlags", wt.DWORD),
                ("guidItem", ctypes.c_ubyte * 16), ("hBalloonIcon", wt.HICON)]


class WNDCLASSW(ctypes.Structure):
    _fields_ = [("style", wt.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int), ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON),
                ("hCursor", wt.HANDLE), ("hbrBackground", wt.HBRUSH), ("lpszMenuName", wt.LPCWSTR),
                ("lpszClassName", wt.LPCWSTR)]


_sig(shell32.Shell_NotifyIconW, wt.BOOL, wt.DWORD, ctypes.POINTER(NOTIFYICONDATAW))
_sig(user32.RegisterClassW, wt.ATOM, ctypes.POINTER(WNDCLASSW))
WM_TRAY, WM_SETSTATE, WM_BALLOON, WM_QUITAPP = 0x8001, 0x8002, 0x8003, 0x8004
TIPS = {0: "KM - متوقف", 1: "KM - بيدوّر على الجهاز التاني", 2: "KM - متصل",
        3: "KM - الماوس على الجهاز التاني", 4: "KM - الجهاز التاني بيتحكم هنا"}


class Tray(threading.Thread):
    def __init__(self, icon_dir, on_open, on_send_copied, on_quit):
        super().__init__(daemon=True)
        self.icon_dir, self.on_open, self.on_send_copied, self.on_quit = icon_dir, on_open, on_send_copied, on_quit
        self.state = 1
        self.balloons = queue.SimpleQueue()
        self.hwnd = None
        self.icons = {}
        self.hotkey_ok = False
        self.ready = threading.Event()
        self.start()
        self.ready.wait(30)

    def _icon(self, st):
        if st not in self.icons:
            size = user32.GetSystemMetrics(49) or 16
            path = cached_icon(self.icon_dir, size, st)
            self.icons[st] = user32.LoadImageW(None, path, 1, size, size, 0x10)
        return self.icons[st]

    def _nid(self, flags):
        n = NOTIFYICONDATAW()
        n.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        n.hWnd, n.uID, n.uFlags, n.uCallbackMessage = self.hwnd, 1, flags, WM_TRAY
        n.hIcon = self._icon(self.state)
        n.szTip = TIPS.get(self.state, "KM")
        return n

    def run(self):
        self._proc = WNDPROC(self._wndproc)
        wc = WNDCLASSW()
        wc.lpfnWndProc = self._proc
        wc.hInstance = kernel32.GetModuleHandleW(None)
        wc.lpszClassName = "KMTrayWindow"
        user32.RegisterClassW(ctypes.byref(wc))
        self.hwnd = user32.CreateWindowExW(0, "KMTrayWindow", "KM", 0, 0, 0, 0, 0, None, None, wc.hInstance, None)
        self.taskbar_created = user32.RegisterWindowMessageW("TaskbarCreated")
        for st in range(5):
            self._icon(st)
        shell32.Shell_NotifyIconW(0, ctypes.byref(self._nid(1 | 2 | 4)))
        self.hotkey_ok = bool(user32.RegisterHotKey(self.hwnd, 1, 0x1 | 0x2 | 0x4000, 0x43))  # Ctrl+Alt+C
        self.ready.set()
        msg = wt.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

    def _wndproc(self, hwnd, msg, w, l):
        try:
            if msg == WM_TRAY:
                ev = l & 0xFFFF
                if ev in (0x202, 0x203):
                    threading.Thread(target=self.on_open, daemon=True).start()
                elif ev in (0x205, 0x7B):
                    self._menu()
                return 0
            if msg == 0x312:  # WM_HOTKEY
                threading.Thread(target=self.on_send_copied, daemon=True).start()
                return 0
            if msg == WM_SETSTATE:
                shell32.Shell_NotifyIconW(1, ctypes.byref(self._nid(2 | 4)))
                return 0
            if msg == WM_BALLOON:
                while True:
                    try:
                        title, text = self.balloons.get_nowait()
                    except Exception:
                        break
                    n = self._nid(0x10)
                    n.szInfoTitle, n.szInfo, n.dwInfoFlags = title[:63], text[:255], 1
                    shell32.Shell_NotifyIconW(1, ctypes.byref(n))
                return 0
            if msg == WM_QUITAPP:
                shell32.Shell_NotifyIconW(2, ctypes.byref(self._nid(0)))
                user32.DestroyWindow(hwnd)
                user32.PostQuitMessage(0)
                return 0
            if msg == self.taskbar_created:
                shell32.Shell_NotifyIconW(0, ctypes.byref(self._nid(1 | 2 | 4)))
                return 0
        except Exception:
            pass
        return user32.DefWindowProcW(hwnd, msg, w, l)

    def _menu(self):
        m = user32.CreatePopupMenu()
        user32.AppendMenuW(m, 0, 1, "افتح KM")
        user32.AppendMenuW(m, 0, 2, "ابعت الملفات المنسوخة  (Ctrl+Alt+C)")
        user32.AppendMenuW(m, 0x800, 0, None)
        user32.AppendMenuW(m, 0, 3, "خروج")
        p = wt.POINT()
        user32.GetCursorPos(ctypes.byref(p))
        user32.SetForegroundWindow(self.hwnd)
        cmd = user32.TrackPopupMenu(m, 0x100 | 0x8, p.x, p.y, 0, self.hwnd, None)  # RETURNCMD | RIGHTBUTTON
        user32.DestroyMenu(m)
        fn = {1: self.on_open, 2: self.on_send_copied, 3: self.on_quit}.get(cmd)
        if fn:
            threading.Thread(target=fn, daemon=True).start()

    def set_state(self, st):
        self.state = st
        if self.hwnd:
            user32.PostMessageW(self.hwnd, WM_SETSTATE, 0, 0)

    def balloon(self, title, text):
        self.balloons.put((title, text))
        if self.hwnd:
            user32.PostMessageW(self.hwnd, WM_BALLOON, 0, 0)

    def close(self):
        if self.hwnd:
            user32.PostMessageW(self.hwnd, WM_QUITAPP, 0, 0)


# ---------------------------------------------------------------- pickers
class OPENFILENAMEW(ctypes.Structure):
    _fields_ = [("lStructSize", wt.DWORD), ("hwndOwner", wt.HWND), ("hInstance", wt.HINSTANCE),
                ("lpstrFilter", wt.LPCWSTR), ("lpstrCustomFilter", wt.LPWSTR), ("nMaxCustFilter", wt.DWORD),
                ("nFilterIndex", wt.DWORD), ("lpstrFile", ctypes.c_void_p), ("nMaxFile", wt.DWORD),
                ("lpstrFileTitle", wt.LPWSTR), ("nMaxFileTitle", wt.DWORD), ("lpstrInitialDir", wt.LPCWSTR),
                ("lpstrTitle", wt.LPCWSTR), ("Flags", wt.DWORD), ("nFileOffset", wt.WORD),
                ("nFileExtension", wt.WORD), ("lpstrDefExt", wt.LPCWSTR), ("lCustData", wt.LPARAM),
                ("lpfnHook", ctypes.c_void_p), ("lpTemplateName", wt.LPCWSTR), ("pvReserved", ctypes.c_void_p),
                ("dwReserved", wt.DWORD), ("FlagsEx", wt.DWORD)]


class BROWSEINFOW(ctypes.Structure):
    _fields_ = [("hwndOwner", wt.HWND), ("pidlRoot", ctypes.c_void_p), ("pszDisplayName", wt.LPWSTR),
                ("lpszTitle", wt.LPCWSTR), ("ulFlags", wt.UINT), ("lpfn", ctypes.c_void_p),
                ("lParam", wt.LPARAM), ("iImage", ctypes.c_int)]


def pick_files(owner=None):
    comdlg = ctypes.WinDLL("comdlg32")
    n = 65536
    buf = ctypes.create_unicode_buffer(n)
    o = OPENFILENAMEW()
    o.lStructSize = ctypes.sizeof(OPENFILENAMEW)
    o.hwndOwner = owner
    o.lpstrFilter = "كل الملفات\0*.*\0\0"
    o.lpstrFile = ctypes.cast(buf, ctypes.c_void_p)
    o.nMaxFile = n
    o.lpstrTitle = "اختار الملفات اللي هتتبعت للجهاز التاني"
    o.Flags = 0x200 | 0x80000 | 0x1000 | 0x8  # MULTISELECT | EXPLORER | FILEMUSTEXIST | NOCHANGEDIR
    comdlg.GetOpenFileNameW.argtypes = [ctypes.POINTER(OPENFILENAMEW)]
    if not comdlg.GetOpenFileNameW(ctypes.byref(o)):
        return []
    parts = ctypes.wstring_at(ctypes.addressof(buf), n).split("\0")
    parts = parts[:parts.index("")] if "" in parts else parts
    if len(parts) == 1:
        return parts
    return [os.path.join(parts[0], p) for p in parts[1:]]


def pick_folder(owner=None):
    ole32 = ctypes.WinDLL("ole32")
    ole32.CoInitializeEx(None, 2)
    try:
        name = ctypes.create_unicode_buffer(260)
        bi = BROWSEINFOW()
        bi.hwndOwner = owner
        bi.pszDisplayName = ctypes.cast(name, wt.LPWSTR)
        bi.lpszTitle = "اختار الفولدر اللي هيتبعت للجهاز التاني"
        bi.ulFlags = 0x1 | 0x40 | 0x200  # RETURNONLYFSDIRS | NEWDIALOGSTYLE | NONEWFOLDERBUTTON
        shell32.SHBrowseForFolderW.restype = ctypes.c_void_p
        shell32.SHBrowseForFolderW.argtypes = [ctypes.POINTER(BROWSEINFOW)]
        pidl = shell32.SHBrowseForFolderW(ctypes.byref(bi))
        if not pidl:
            return None
        path = ctypes.create_unicode_buffer(32768)
        shell32.SHGetPathFromIDListW.argtypes = [ctypes.c_void_p, wt.LPWSTR]
        ok = shell32.SHGetPathFromIDListW(pidl, path)
        ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
        ole32.CoTaskMemFree(pidl)
        return path.value if ok and path.value else None
    finally:
        ole32.CoUninitialize()
