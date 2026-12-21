"""KM core: networking, encryption, mouse/keyboard sharing (no main PC), clipboard text and file transfer.

Both PCs run the same program. Each PC:
  * captures its own mouse/keyboard and, when the pointer crosses the edge toward the other PC,
    sends them there ("forwarding");
  * accepts the other PC's mouse/keyboard and plays them back here ("controlled").
So any mouse can move onto any screen, and any keyboard types where that pointer is.
"""
import ctypes
import ctypes.wintypes as wt
import hashlib
import hmac
import json
import os
import queue
import secrets
import shutil
import socket
import struct
import threading
import time

TCP_PORT = 24860
UDP_PORT = 24861
MAGIC = b"KMP1"
MAX_FRAME = 16 * 1024 * 1024
CHUNK = 1024 * 1024

# ---------------------------------------------------------------- Win32
user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)

LRESULT = ctypes.c_ssize_t
HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wt.WPARAM, wt.LPARAM)
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wt.LONG), ("dy", wt.LONG), ("mouseData", wt.DWORD), ("dwFlags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wt.WORD), ("wScan", wt.WORD), ("dwFlags", wt.DWORD), ("time", wt.DWORD),
                ("dwExtraInfo", ctypes.c_size_t)]


class _INPUTU(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wt.DWORD), ("u", _INPUTU)]


def _sig(fn, res, *args):
    fn.restype = res
    fn.argtypes = list(args)


_sig(user32.SetWindowsHookExW, ctypes.c_void_p, ctypes.c_int, HOOKPROC, ctypes.c_void_p, wt.DWORD)
_sig(user32.CallNextHookEx, LRESULT, ctypes.c_void_p, ctypes.c_int, wt.WPARAM, wt.LPARAM)
_sig(user32.UnhookWindowsHookEx, wt.BOOL, ctypes.c_void_p)
_sig(user32.GetMessageW, wt.BOOL, ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT)
_sig(user32.PeekMessageW, wt.BOOL, ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT, wt.UINT)
_sig(user32.TranslateMessage, wt.BOOL, ctypes.POINTER(wt.MSG))
_sig(user32.DispatchMessageW, LRESULT, ctypes.POINTER(wt.MSG))
_sig(user32.PostThreadMessageW, wt.BOOL, wt.DWORD, wt.UINT, wt.WPARAM, wt.LPARAM)
_sig(user32.PostMessageW, wt.BOOL, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
_sig(user32.SetCursorPos, wt.BOOL, ctypes.c_int, ctypes.c_int)
_sig(user32.GetCursorPos, wt.BOOL, ctypes.POINTER(wt.POINT))
_sig(user32.GetSystemMetrics, ctypes.c_int, ctypes.c_int)
_sig(user32.GetAsyncKeyState, ctypes.c_short, ctypes.c_int)
_sig(user32.SendInput, wt.UINT, wt.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
_sig(kernel32.GetModuleHandleW, wt.HMODULE, wt.LPCWSTR)
_sig(kernel32.GetCurrentThreadId, wt.DWORD)

INPUT_SIZE = ctypes.sizeof(INPUT)
WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_LBUTTONUP = 0x200, 0x201, 0x202
WM_RBUTTONDOWN, WM_RBUTTONUP, WM_MBUTTONDOWN, WM_MBUTTONUP = 0x204, 0x205, 0x207, 0x208
WM_MOUSEWHEEL, WM_XBUTTONDOWN, WM_XBUTTONUP, WM_MOUSEHWHEEL = 0x20A, 0x20B, 0x20C, 0x20E


def make_dpi_aware():
    try:
        f = user32.SetProcessDpiAwarenessContext
        f.argtypes = [ctypes.c_void_p]
        if f(ctypes.c_void_p(-4)):
            return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            user32.SetProcessDPIAware()
        except Exception:
            pass


def vscreen():
    g = user32.GetSystemMetrics
    return g(76), g(77), g(78), g(79)  # left, top, width, height


def cursor_pos():
    p = wt.POINT()
    user32.GetCursorPos(ctypes.byref(p))
    return p.x, p.y


def send_mouse(flags, dx=0, dy=0, data=0):
    i = INPUT(type=0)
    i.u.mi = MOUSEINPUT(dx, dy, data & 0xFFFFFFFF, flags, 0, 0)
    user32.SendInput(1, ctypes.byref(i), INPUT_SIZE)


def send_key(vk, scan, up, ext):
    i = INPUT(type=1)
    i.u.ki = KEYBDINPUT(vk, scan, (2 if up else 0) | (1 if ext else 0), 0, 0)
    user32.SendInput(1, ctypes.byref(i), INPUT_SIZE)


def any_button_down():
    k = user32.GetAsyncKeyState
    return bool((k(1) | k(2) | k(4)) & 0x8000)


# ---------------------------------------------------------------- crypto + framing
class AuthError(Exception):
    pass


def derive_key(pin):
    return hashlib.pbkdf2_hmac("sha256", (pin or "").encode("utf-8"), b"KM-py-v1-salt", 100000)


def _mac(key, tag, a=b"", b=b""):
    return hmac.new(key, tag + a + b, hashlib.sha256).digest()


class Cipher:
    """SHAKE-256 keystream + BLAKE2b tag per frame (encrypted and tamper-proof)."""

    def __init__(self, key):
        self.enc = _mac(key, b"enc")
        self.mk = _mac(key, b"mac")
        self.ctr = 0

    def _xor(self, c, data):
        n = len(data)
        if not n:
            return b""
        ks = hashlib.shake_256(self.enc + c).digest(n)
        return (int.from_bytes(data, "little") ^ int.from_bytes(ks, "little")).to_bytes(n, "little")

    def seal(self, data):
        c = self.ctr.to_bytes(8, "little")
        self.ctr += 1
        ct = self._xor(c, data)
        tag = hashlib.blake2b(c + ct, key=self.mk, digest_size=16).digest()
        return struct.pack("<I", len(ct)) + ct + tag

    def open(self, ct, tag):
        c = self.ctr.to_bytes(8, "little")
        self.ctr += 1
        if not hmac.compare_digest(tag, hashlib.blake2b(c + ct, key=self.mk, digest_size=16).digest()):
            raise IOError("bad frame")
        return self._xor(c, ct)


def recv_exact(sock, n):
    buf = bytearray(n)
    view = memoryview(buf)
    got = 0
    while got < n:
        r = sock.recv_into(view[got:], n - got)
        if not r:
            raise ConnectionError("closed")
        got += r
    return bytes(buf)


class Channel:
    def __init__(self, sock, tx, rx):
        self.sock, self.tx, self.rx = sock, tx, rx
        self.wlock = threading.Lock()

    def send(self, data):
        with self.wlock:
            self.sock.sendall(self.tx.seal(data))

    def recv(self):
        n = struct.unpack("<I", recv_exact(self.sock, 4))[0]
        if n > MAX_FRAME:
            raise IOError("frame too big")
        ct = recv_exact(self.sock, n) if n else b""
        return self.rx.open(ct, recv_exact(self.sock, 16))

    def settimeout(self, t):
        self.sock.settimeout(t)

    def close(self):
        try:
            self.sock.close()
        except Exception:
            pass


def server_handshake(sock, pkey):
    ns = secrets.token_bytes(16)
    sock.sendall(MAGIC + ns)
    d = recv_exact(sock, 48)
    nc = d[:16]
    if not hmac.compare_digest(d[16:], _mac(pkey, b"C", ns, nc)):
        raise AuthError()
    sock.sendall(_mac(pkey, b"S", ns, nc))
    return Channel(sock, Cipher(_mac(pkey, b"K1", ns, nc)), Cipher(_mac(pkey, b"K2", ns, nc)))


def client_handshake(sock, pkey):
    hello = recv_exact(sock, 20)
    if hello[:4] != MAGIC:
        raise IOError("not KM")
    ns = hello[4:]
    nc = secrets.token_bytes(16)
    sock.sendall(nc + _mac(pkey, b"C", ns, nc))
    try:
        sp = recv_exact(sock, 32)
    except (OSError, ConnectionError):
        raise AuthError()
    if not hmac.compare_digest(sp, _mac(pkey, b"S", ns, nc)):
        raise AuthError()
    return Channel(sock, Cipher(_mac(pkey, b"K2", ns, nc)), Cipher(_mac(pkey, b"K1", ns, nc)))


def _mv(dx, dy):
    return b"M" + struct.pack("<hh", dx, dy)


class Conn:
    """Control connection: many small messages; never blocks the input hook; merges mouse moves."""

    def __init__(self, ch, initiator, hello, ip):
        self.ch = ch
        self.initiator = initiator
        self.peer_id = hello.get("id")
        self.peer_name = str(hello.get("name", "?"))[:64]
        self.peer_port = int(hello.get("port", TCP_PORT))
        self.ip = ip
        self.q = queue.SimpleQueue()
        self.alive = True
        ch.settimeout(8)
        threading.Thread(target=self._writer, daemon=True).start()

    def send(self, m):
        if self.alive:
            self.q.put(m)

    def _writer(self):
        try:
            while True:
                m = self.q.get()
                if m is None:
                    break
                parts, size, mdx, mdy, has_m, stop = [], 0, 0, 0, False, False
                while m is not None:
                    if m[0] == 77 and len(m) == 5:
                        dx, dy = struct.unpack_from("<hh", m, 1)
                        if has_m and (abs(mdx + dx) > 30000 or abs(mdy + dy) > 30000):
                            parts.append(_mv(mdx, mdy))
                            has_m = False
                        if not has_m:
                            mdx = mdy = 0
                            has_m = True
                        mdx += dx
                        mdy += dy
                    else:
                        if has_m:
                            parts.append(_mv(mdx, mdy))
                            has_m = False
                        parts.append(m)
                        size += len(m)
                    if size > 65536:
                        break
                    try:
                        m = self.q.get_nowait()
                    except queue.Empty:
                        break
                    if m is None:
                        stop = True
                if has_m:
                    parts.append(_mv(mdx, mdy))
                self.ch.send(b"".join(struct.pack("<I", len(p)) + p for p in parts))
                if stop:
                    break
        except Exception:
            pass
        self.close()

    def recv(self):
        payload = self.ch.recv()
        out, i = [], 0
        while i + 4 <= len(payload):
            n = struct.unpack_from("<I", payload, i)[0]
            i += 4
            out.append(payload[i:i + n])
            i += n
        return out

    def close(self):
        if not self.alive:
            return
        self.alive = False
        self.q.put(None)
        self.ch.close()


# ---------------------------------------------------------------- files
_RESERVED = {"CON", "PRN", "AUX", "NUL"} | {"COM%d" % i for i in range(1, 10)} | {"LPT%d" % i for i in range(1, 10)}
_BAD = set('<>:"/\\|?*') | {chr(i) for i in range(32)}


def human_size(b):
    if b < 1024:
        return "%d B" % b
    for unit, div in (("KB", 1024), ("MB", 1024 ** 2), ("GB", 1024 ** 3)):
        if b < div * 1024 or unit == "GB":
            return ("%.1f %s" % (b / div, unit)).replace(".0 ", " ")


def expand_paths(paths):
    """-> list of (full_path, relative_name, size). Folders keep their structure."""
    items = []
    for raw in paths:
        p = os.path.normpath(raw)
        try:
            if os.path.isfile(p):
                items.append((p, os.path.basename(p), os.path.getsize(p)))
            elif os.path.isdir(p):
                base = os.path.basename(p.rstrip("\\/")) or "Drive"
                for root, _dirs, files in os.walk(p):
                    for f in files:
                        full = os.path.join(root, f)
                        try:
                            rel = base + "/" + os.path.relpath(full, p).replace("\\", "/")
                            items.append((full, rel, os.path.getsize(full)))
                        except OSError:
                            pass
        except OSError:
            pass
    return items


def clean_rel(rel):
    out = []
    for seg in rel.replace("\\", "/").split("/"):
        seg = seg.strip()
        if seg in ("", ".", ".."):
            continue
        seg = "".join("_" if ch in _BAD else ch for ch in seg).rstrip(". ") or "_"
        if seg.split(".")[0].upper() in _RESERVED:
            seg = "_" + seg
        out.append(seg)
    return out or ["file"]


def _unique(folder, name, is_file):
    if not os.path.exists(os.path.join(folder, name)):
        return name
    stem, ext = (os.path.splitext(name) if is_file else (name, ""))
    i = 1
    while os.path.exists(os.path.join(folder, "%s (%d)%s" % (stem, i, ext))):
        i += 1
    return "%s (%d)%s" % (stem, i, ext)


def send_files(ch, items, progress):
    total = sum(s for _, _, s in items)
    ch.send(json.dumps({"files": [{"n": r, "s": s} for _, r, s in items], "total": total}).encode("utf-8"))
    done = 0
    for full, rel, size in items:
        with open(full, "rb") as f:
            left = size
            while left > 0:
                chunk = f.read(min(CHUNK, left))
                if not chunk:
                    raise IOError("الملف اتغير أثناء الإرسال: " + rel)
                ch.send(chunk)
                left -= len(chunk)
                done += len(chunk)
                progress(done, total)
    if ch.recv() != b"K":
        raise IOError("الجهاز التاني ماستلمش الملفات صح")
    progress(total, total)


def receive_files(ch, inbox, progress):
    """-> (top-level saved paths, file count)"""
    man = json.loads(ch.recv().decode("utf-8"))
    files, total = man["files"], int(man["total"])
    os.makedirs(inbox, exist_ok=True)
    tops, written, top_map, done = [], [], {}, 0
    try:
        for f in files:
            segs, size = clean_rel(f["n"]), int(f["s"])
            key = segs[0].lower()
            if key not in top_map:
                top_map[key] = _unique(inbox, segs[0], len(segs) == 1)
                tops.append(os.path.join(inbox, top_map[key]))
            segs[0] = top_map[key]
            full = os.path.join(inbox, *segs)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            tmp = full + ".kmpart"
            written.append(tmp)
            with open(tmp, "wb") as out:
                left = size
                while left > 0:
                    chunk = ch.recv()
                    if len(chunk) > left:
                        raise IOError("bad data")
                    out.write(chunk)
                    left -= len(chunk)
                    done += len(chunk)
                    progress(done, total)
            if os.path.exists(full):
                os.remove(full)
            os.replace(tmp, full)
            written[-1] = full
        ch.send(b"K")
        return tops, len(files)
    except Exception:
        for w in written:
            try:
                os.remove(w)
            except OSError:
                pass
        raise


def default_inbox():
    return os.path.join(os.path.expanduser("~"), "Downloads", "KM")


# ---------------------------------------------------------------- network helpers
def local_ipv4():
    ips = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith("127.") and ip not in ips:
                ips.append(ip)
    except OSError:
        pass
    return ips


def main_ipv4():
    """The address other PCs on the LAN would use (no packet is actually sent)."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ip = s.getsockname()[0]
        s.close()
        if not ip.startswith("127."):
            return [ip]
    except OSError:
        pass
    return local_ipv4()


def parse_addr(text, default_port=TCP_PORT):
    text = (text or "").strip()
    if not text:
        return None
    if ":" in text:
        h, p = text.rsplit(":", 1)
        try:
            return h.strip(), int(p)
        except ValueError:
            return h.strip(), default_port
    return text, default_port


# ---------------------------------------------------------------- the node (same program on both PCs)
# side = where the OTHER PC is, seen from this screen: 0 right, 1 left, 2 above, 3 below
# state: 0 stopped, 1 looking for the other PC, 2 connected, 3 my mouse/keyboard are on the other PC,
#        4 the other PC's mouse/keyboard are on this PC
class Node:
    def __init__(self, pin, side=0, port=TCP_PORT, udp_port=UDP_PORT, peer_addr="", speed=1.0,
                 node_id=None, name=None, hooks=True, inject=True, beacons=True, inbox=None):
        self.pkey = derive_key(pin)
        self.side, self.port, self.udp_port = side, port, udp_port
        self.peer_addr, self.speed = (peer_addr or "").strip(), float(speed)
        self.id = node_id if node_id is not None else secrets.randbits(62)
        self.name = name or socket.gethostname()
        self.hooks, self.inject, self.beacons = hooks, inject, beacons
        self.inbox = inbox or default_inbox()
        self.conn = None
        self.running = False
        self.lock = threading.RLock()
        self.state = 0
        self.auth_failed = False
        # callbacks (set by the app): status(str) state(int) ping(ms) transfer(text,pct) received(paths,count)
        #                             clip(text) side(int) message(bytes, for tests)
        self.on_status = self.on_state = self.on_ping = self.on_transfer = None
        self.on_received = self.on_clip = self.on_side = self.on_message = None
        # forwarding (my devices -> other PC)
        self.forwarding = False
        self.cx = self.cy = 0
        self.enter_t = 0.0
        self.local_down, self.pass_up, self.remote_down = set(), set(), set()
        self._vs, self._vs_t = None, 0.0
        # controlled (other PC's devices -> here)
        self.controlled = False
        self.keys_down, self.buttons_down = {}, set()
        self.fx = self.fy = 0.0
        self.discovered = {}
        self.last_try = {}
        self._hook_tid = 0
        self._udp = None

    # -------- callbacks
    def _emit(self, name, *a):
        cb = getattr(self, "on_" + name, None)
        if cb:
            try:
                cb(*a)
            except Exception:
                pass

    def _status(self, s):
        self._emit("status", s)

    def _refresh_state(self):
        if not self.running:
            st = 0
        elif self.conn is None:
            st = 1
        elif self.forwarding:
            st = 3
        elif self.controlled:
            st = 4
        else:
            st = 2
        if st != self.state:
            self.state = st
            self._emit("state", st)

    def connected_text(self):
        c = self.conn
        return ("متصل بـ %s (%s)" % (c.peer_name, c.ip)) if c else ""

    # -------- lifecycle
    def start(self):
        self.running = True
        self.srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.srv.bind(("0.0.0.0", self.port))
        self.srv.listen(8)
        for f in (self._accept_loop, self._connect_loop, self._ping_loop):
            threading.Thread(target=f, daemon=True).start()
        if self.beacons and self.udp_port:
            threading.Thread(target=self._beacon_send, daemon=True).start()
            threading.Thread(target=self._beacon_listen, daemon=True).start()
        if self.hooks:
            ready = threading.Event()
            threading.Thread(target=self._hook_thread, args=(ready,), daemon=True).start()
            ready.wait(3)
        self._status("بيدوّر على الجهاز التاني...")
        self._refresh_state()

    def stop(self):
        self.running = False
        try:
            self.srv.close()
        except Exception:
            pass
        if self._udp:
            try:
                self._udp.close()
            except Exception:
                pass
        with self.lock:
            c, self.conn = self.conn, None
            self.forwarding = False
        if c:
            c.close()
        if self._hook_tid:
            user32.PostThreadMessageW(self._hook_tid, 0x12, 0, 0)
        self._release_injected()
        self.controlled = False
        self._refresh_state()

    def _send(self, m):
        c = self.conn
        if c:
            c.send(m)

    def set_side(self, s):
        if s == self.side or s not in (0, 1, 2, 3):
            return
        self._go_home(0.5)
        self.side = s
        self._send(b"H" + bytes([s]))

    def send_text(self, text):
        b = text.encode("utf-8")
        if self.conn is None or len(b) + 1 > MAX_FRAME - 64:
            return False
        self._send(b"T" + b)
        return True

    # -------- connections
    def _hello(self, t):
        return json.dumps({"t": t, "id": self.id, "name": self.name, "port": self.port}).encode("utf-8")

    def _accept_loop(self):
        while self.running:
            try:
                sock, addr = self.srv.accept()
            except OSError:
                break
            threading.Thread(target=self._serve, args=(sock, addr), daemon=True).start()

    def _serve(self, sock, addr):
        try:
            sock.settimeout(10)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            ch = server_handshake(sock, self.pkey)
            hello = json.loads(ch.recv().decode("utf-8"))
        except AuthError:
            self._status("جهاز (%s) حاول يتصل والرقم السري غلط" % addr[0])
            sock.close()
            return
        except Exception:
            sock.close()
            return
        t = hello.get("t")
        if t == "C" and hello.get("id") != self.id:
            try:
                ch.send(self._hello("C"))
            except Exception:
                ch.close()
                return
            self._adopt(Conn(ch, hello.get("id"), hello, addr[0]))
        elif t == "U":
            self._recv_files(ch)
        else:
            ch.close()

    def _dial(self, addr):
        sock = socket.create_connection(addr, timeout=4)
        try:
            sock.settimeout(10)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            ch = client_handshake(sock, self.pkey)
        except Exception:
            sock.close()
            raise
        return ch

    def _connect_loop(self):
        while self.running:
            if self.conn is None:
                now = time.time()
                targets = []
                manual = parse_addr(self.peer_addr)
                if manual:
                    targets.append(manual)
                else:
                    for ip, (pid, pport, _name, first, last) in list(self.discovered.items()):
                        # the lower id dials; the other one dials too if nothing happened for a while
                        if now - last < 7 and (pid > self.id or now - first > 8):
                            targets.append((ip, pport))
                for tgt in targets:
                    if now - self.last_try.get(tgt, 0) < 3 or self.conn is not None:
                        continue
                    self.last_try[tgt] = now
                    try:
                        ch = self._dial(tgt)
                        ch.send(self._hello("C"))
                        hello = json.loads(ch.recv().decode("utf-8"))
                        if hello.get("id") == self.id:
                            ch.close()
                            continue
                        self.auth_failed = False
                        self._adopt(Conn(ch, self.id, hello, tgt[0]))
                    except AuthError:
                        self.auth_failed = True
                        self._status("الرقم السري مش مطابق للجهاز التاني (%s)" % tgt[0])
                    except Exception:
                        if manual and self.conn is None:
                            self._status("مش قادر يوصل لـ %s - هيحاول تاني..." % tgt[0])
            time.sleep(0.4)

    def _adopt(self, conn):
        with self.lock:
            cur = self.conn
            old = None
            if cur is not None and cur.alive:
                if conn.initiator < cur.initiator:
                    old = cur  # same rule on both PCs -> both keep the same connection
                else:
                    conn.close()
                    return
            self.conn = conn
        if old:
            old.close()
        threading.Thread(target=self._reader, args=(conn,), daemon=True).start()
        if self.id < (conn.peer_id or 0):
            conn.send(b"H" + bytes([self.side]))  # the lower id decides the layout at connect time
        conn.send(self._ping_msg())
        self._status(self.connected_text())
        self._refresh_state()

    def _reader(self, conn):
        try:
            while conn.alive and self.running:
                for m in conn.recv():
                    if m:
                        self._handle(conn, m)
        except Exception:
            pass
        conn.close()
        with self.lock:
            mine = self.conn is conn
            if mine:
                self.conn = None
        if mine:
            self._go_home(0.5, notify=False)
            self._release_injected()
            self.controlled = False
            if self.running:
                self._status("انقطع الاتصال - بيدوّر على الجهاز التاني...")
            self._refresh_state()

    @staticmethod
    def _ping_msg():
        return b"P" + struct.pack("<d", time.perf_counter())

    def _ping_loop(self):
        while self.running:
            time.sleep(2)
            self._send(self._ping_msg())

    def _handle(self, conn, m):
        t = m[0]
        if self.on_message and t not in (80, 81):
            self.on_message(m)
        if t == 80:  # P
            conn.send(b"Q" + m[1:9])
        elif t == 81:  # Q
            self._emit("ping", (time.perf_counter() - struct.unpack_from("<d", m, 1)[0]) * 1000)
        elif t == 84:  # T: copied text
            self._emit("clip", m[1:].decode("utf-8", "replace"))
        elif t == 72:  # H: "you are on my <side>"
            new = m[1] ^ 1
            if new != self.side:
                self._go_home(0.5)
                self.side = new
                self._emit("side", new)
        elif t == 69:  # E: their devices enter this screen
            r = struct.unpack_from("<f", m, 1)[0]
            with self.lock:
                if self.forwarding:  # both can't push at once: mine come home
                    self.forwarding = False
                    self.remote_down.clear()
            self._inj_enter(r)
        elif t == 76:  # L: my pointer left their screen
            self._go_home(struct.unpack_from("<f", m, 1)[0])
        elif t == 88:  # X: their devices went home
            self._release_injected()
            self.controlled = False
            self._refresh_state()
        elif t == 77:
            dx, dy = struct.unpack_from("<hh", m, 1)
            self._inj_move(conn, dx, dy)
        elif t == 66:
            self._inj_button(m[1], m[2] != 0)
        elif t == 87:
            if self.inject:
                send_mouse(0x1000 if m[3] else 0x800, data=struct.unpack_from("<h", m, 1)[0])
        elif t == 75:
            vk, scan = struct.unpack_from("<HH", m, 1)
            up, ext = bool(m[5] & 1), bool(m[5] & 2)
            if up:
                self.keys_down.pop(vk, None)
            else:
                self.keys_down[vk] = (scan, ext)
            if self.inject:
                send_key(vk, scan, up, ext)

    # -------- files
    def send_files(self, paths, after=None):
        c = self.conn
        if c is None:
            return False
        threading.Thread(target=self._send_items, args=(c, expand_paths(paths), after), daemon=True).start()
        return True

    def _progress(self, verb):
        last = [0.0]

        def p(done, total):
            now = time.time()
            if now - last[0] > 0.15 or done == total:
                last[0] = now
                self._emit("transfer", "%s (%s) ..." % (verb, human_size(total)), 100 if not total else int(done * 100 / total))
        return p

    def _send_items(self, c, items, after=None):
        try:
            if not items:
                self._emit("transfer", "مفيش ملفات تتبعت", -1)
                return
            total = sum(s for _, _, s in items)
            what = ('"%s"' % items[0][1].split("/")[-1]) if len(items) == 1 else "%d ملف" % len(items)
            self._emit("transfer", "بيبعت %s ..." % what, 0)
            ch = self._dial((c.ip, c.peer_port))
            try:
                ch.send(self._hello("U"))
                ch.settimeout(60)
                send_files(ch, items, self._progress("بيبعت " + what))
            finally:
                ch.close()
            self._emit("transfer", "اتبعت %s (%s) للجهاز التاني" % (what, human_size(total)), -1)
        except AuthError:
            self._emit("transfer", "الإرسال فشل: الرقم السري مش مطابق", -1)
        except Exception as e:
            self._emit("transfer", "الإرسال فشل: %s" % e, -1)
        finally:
            if after:
                try:
                    after()
                except Exception:
                    pass

    def _recv_files(self, ch):
        try:
            ch.settimeout(60)
            self._emit("transfer", "بيستقبل ملفات من الجهاز التاني...", 0)
            tops, count = receive_files(ch, self.inbox, self._progress("بيستقبل ملفات"))
            self._emit("transfer", "وصل %d ملف في Downloads\\KM - ومنسوخين: دوس Ctrl+V في أي فولدر" % count, -1)
            self._emit("received", tops, count)
        except Exception as e:
            self._emit("transfer", "الاستقبال فشل: %s" % e, -1)
        finally:
            ch.close()

    # -------- discovery
    def _beacon_send(self):
        payload = json.dumps({"km": 1, "id": self.id, "port": self.port, "name": self.name}).encode("utf-8")
        while self.running:
            for ip in local_ipv4():
                try:
                    u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                    u.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                    u.bind((ip, 0))
                    u.sendto(payload, ("255.255.255.255", self.udp_port))
                    u.close()
                except OSError:
                    pass
            time.sleep(2)

    def _beacon_listen(self):
        try:
            u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            u.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            u.bind(("", self.udp_port))
            u.settimeout(1)
            self._udp = u
        except OSError:
            return
        while self.running:
            try:
                data, addr = u.recvfrom(2048)
                j = json.loads(data.decode("utf-8"))
                if j.get("km") == 1 and j.get("id") != self.id:
                    now = time.time()
                    old = self.discovered.get(addr[0])
                    self.discovered[addr[0]] = (int(j["id"]), int(j.get("port", TCP_PORT)), str(j.get("name", "?")),
                                                old[3] if old else now, now)
            except socket.timeout:
                continue
            except Exception:
                if not self.running:
                    break

    # -------- capture (my devices -> other PC)
    def _hook_thread(self, ready):
        self._hook_tid = kernel32.GetCurrentThreadId()
        self._mproc = HOOKPROC(self._mouse_cb)
        self._kproc = HOOKPROC(self._kbd_cb)
        mod = kernel32.GetModuleHandleW(None)
        hm = user32.SetWindowsHookExW(14, self._mproc, mod, 0)
        hk = user32.SetWindowsHookExW(13, self._kproc, mod, 0)
        ready.set()
        msg = wt.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            pass
        user32.UnhookWindowsHookEx(hm)
        user32.UnhookWindowsHookEx(hk)
        self._hook_tid = 0

    def _mouse_cb(self, n, w, l):
        if n >= 0:
            try:
                if not (ctypes.c_uint32.from_address(l + 12).value & 1):  # ignore injected input
                    if self._on_mouse(w, ctypes.c_int32.from_address(l).value,
                                      ctypes.c_int32.from_address(l + 4).value,
                                      ctypes.c_uint32.from_address(l + 8).value):
                        return 1
            except Exception:
                pass
        return user32.CallNextHookEx(None, n, w, l)

    def _kbd_cb(self, n, w, l):
        if n >= 0:
            try:
                flags = ctypes.c_uint32.from_address(l + 8).value
                if not (flags & 0x10) and self._on_key(ctypes.c_uint32.from_address(l).value,
                                                       ctypes.c_uint32.from_address(l + 4).value, flags):
                    return 1
            except Exception:
                pass
        return user32.CallNextHookEx(None, n, w, l)

    def _screen(self):
        now = time.time()
        if self._vs is None or now - self._vs_t > 1:
            self._vs, self._vs_t = vscreen(), now
        return self._vs

    def _at_edge(self, x, y):
        L, T, W, H = self._screen()
        s = self.side
        if s == 0 and x >= L + W - 1:
            return (y - T) / H
        if s == 1 and x <= L:
            return (y - T) / H
        if s == 2 and y <= T:
            return (x - L) / W
        if s == 3 and y >= T + H - 1:
            return (x - L) / W
        return None

    def _edge_point(self, r):
        r = min(1.0, max(0.0, r))
        L, T, W, H = vscreen()
        s = self.side
        if s == 0:
            return L + W - 3, T + int(r * H)
        if s == 1:
            return L + 2, T + int(r * H)
        if s == 2:
            return L + int(r * W), T + 2
        return L + int(r * W), T + H - 3

    def _on_mouse(self, w, x, y, data):
        if not self.forwarding and (w != WM_MOUSEMOVE or self.conn is None):
            return False  # normal local use: as fast as possible
        with self.lock:
            if not self.forwarding:
                r = self._at_edge(x, y)
                if r is not None and not any_button_down():
                    self._enter_forward(r)
                    return True
                return False
            if w == WM_MOUSEMOVE:
                if time.perf_counter() - self.enter_t < 0.03:
                    return True
                dx, dy = x - self.cx, y - self.cy
                if dx or dy:
                    self._send(_mv(max(-30000, min(30000, dx)), max(-30000, min(30000, dy))))
            elif w in (WM_LBUTTONDOWN, WM_LBUTTONUP):
                self._send(b"B" + bytes([1, w == WM_LBUTTONDOWN]))
            elif w in (WM_RBUTTONDOWN, WM_RBUTTONUP):
                self._send(b"B" + bytes([2, w == WM_RBUTTONDOWN]))
            elif w in (WM_MBUTTONDOWN, WM_MBUTTONUP):
                self._send(b"B" + bytes([3, w == WM_MBUTTONDOWN]))
            elif w in (WM_XBUTTONDOWN, WM_XBUTTONUP):
                self._send(b"B" + bytes([4 if (data >> 16) & 0xFFFF == 1 else 5, w == WM_XBUTTONDOWN]))
            elif w in (WM_MOUSEWHEEL, WM_MOUSEHWHEEL):
                d = (data >> 16) & 0xFFFF
                self._send(b"W" + struct.pack("<hB", d - 65536 if d >= 32768 else d, w == WM_MOUSEHWHEEL))
            return True

    def _on_key(self, vk, scan, flags):
        up = bool(flags & 0x80)
        if not self.forwarding:
            if up:
                self.local_down.discard(vk)
            else:
                self.local_down.add(vk)
            return False
        with self.lock:
            if not self.forwarding:
                return False
            if vk in self.pass_up:  # held here before switching: let it finish here
                if up:
                    self.pass_up.discard(vk)
                    self.local_down.discard(vk)
                    return False
                return True
            if up:
                self.remote_down.discard(vk)
            else:
                self.remote_down.add(vk)
            rd = self.remote_down
            if not up and vk == 0x51 and (0xA2 in rd or 0xA3 in rd) and (0xA4 in rd or 0xA5 in rd):
                threading.Thread(target=self._go_home, args=(0.5,), daemon=True).start()  # Ctrl+Alt+Q
                return True
            self._send(b"K" + struct.pack("<HHB", vk, scan, (1 if up else 0) | (2 if flags & 1 else 0)))
            return True

    def _enter_forward(self, r):
        self.forwarding = True
        self.enter_t = time.perf_counter()
        self.cx, self.cy = user32.GetSystemMetrics(0) // 2, user32.GetSystemMetrics(1) // 2
        user32.SetCursorPos(self.cx, self.cy)
        self.pass_up = set(self.local_down)
        self.remote_down.clear()
        if self.controlled:  # their devices were here: let go of what they pressed
            self.controlled = False
            threading.Thread(target=self._release_injected, daemon=True).start()
        self._send(b"E" + struct.pack("<f", r))
        self._status("الماوس والكيبورد بتوعك دلوقتي على الجهاز التاني  (Ctrl+Alt+Q للرجوع)")
        self._refresh_state()

    def _go_home(self, r, notify=True):
        with self.lock:
            if not self.forwarding:
                return
            self.forwarding = False
            self.remote_down.clear()
            x, y = self._edge_point(r)
        if notify:
            self._send(b"X")
        user32.SetCursorPos(x, y)
        self._status(self.connected_text() or "انقطع الاتصال - بيدوّر على الجهاز التاني...")
        self._refresh_state()

    # -------- playback (other PC's devices -> here)
    def _move_to(self, x, y):
        if self.inject:
            user32.SetCursorPos(x, y)
            send_mouse(0x1)  # counts as real input: wakes the screen, hover effects

    def _inj_enter(self, r):
        self.controlled = True
        self.fx = self.fy = 0.0
        self._move_to(*self._edge_point(r))
        self._status("الجهاز التاني بيتحكم في الجهاز ده دلوقتي")
        self._refresh_state()

    def _inj_move(self, conn, dx, dy):
        if not self.inject:
            return
        self.fx += dx * self.speed
        self.fy += dy * self.speed
        ix, iy = int(self.fx), int(self.fy)
        self.fx -= ix
        self.fy -= iy
        x, y = cursor_pos()
        L, T, W, H = vscreen()
        nx, ny = x + ix, y + iy
        if self.controlled and not self.buttons_down:
            s, ex, r = self.side, False, 0.0
            if s == 0:
                ex, r = nx > L + W - 1, (ny - T) / H
            elif s == 1:
                ex, r = nx < L, (ny - T) / H
            elif s == 2:
                ex, r = ny < T, (nx - L) / W
            else:
                ex, r = ny > T + H - 1, (nx - L) / W
            if ex:
                self._release_injected()
                self.controlled = False
                conn.send(b"L" + struct.pack("<f", r))
                self._status(self.connected_text())
                self._refresh_state()
                return
        nx = max(L, min(L + W - 1, nx))
        ny = max(T, min(T + H - 1, ny))
        if (nx, ny) != (x, y):
            self._move_to(nx, ny)

    _BTN = {1: (0x2, 0x4, 0), 2: (0x8, 0x10, 0), 3: (0x20, 0x40, 0), 4: (0x80, 0x100, 1), 5: (0x80, 0x100, 2)}

    def _inj_button(self, b, down):
        if down:
            self.buttons_down.add(b)
        else:
            self.buttons_down.discard(b)
        if self.inject and b in self._BTN:
            d, u, data = self._BTN[b]
            send_mouse(d if down else u, data=data)

    def _release_injected(self):
        for b in list(self.buttons_down):
            self._inj_button(b, False)
        keys, self.keys_down = self.keys_down, {}
        if self.inject:
            for vk, (scan, ext) in keys.items():
                send_key(vk, scan, True, ext)
