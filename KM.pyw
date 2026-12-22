"""KM - one mouse and keyboard for two PCs on the same network.

Run the same program on both PCs:  pythonw KM.pyw   (or double-click KM.pyw)
Options:  --tray (start hidden)   --preview (demo window, nothing captured)   --make-icon out.ico
"""
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
PREVIEW = "--preview" in sys.argv
APPDIR = (os.path.join(tempfile.gettempdir(), "KM-preview") if PREVIEW
          else os.path.join(os.environ.get("APPDATA") or HERE, "KM"))
os.makedirs(APPDIR, exist_ok=True)
if sys.stderr is None or sys.stdout is None:  # pythonw: keep a log instead of losing errors
    sys.stdout = sys.stderr = open(os.path.join(APPDIR, "km.log"), "a", encoding="utf-8", buffering=1)

import km_core as core  # noqa: E402
import km_win as win  # noqa: E402
import km_window  # noqa: E402

VERSION = "4.2"
with open(os.path.join(HERE, "km_page.html"), encoding="utf-8") as _f:
    PAGE = _f.read()
STATE_NAMES = {0: "متوقف", 1: "بيدوّر على الجهاز التاني", 2: "متصل",
               3: "الماوس على الجهاز التاني", 4: "الجهاز التاني بيتحكم هنا"}


def find_browser():
    roots = [os.environ.get(k, "") for k in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA")]
    for rel in (r"Microsoft\Edge\Application\msedge.exe", r"Google\Chrome\Application\chrome.exe"):
        for r in roots:
            p = os.path.join(r, rel)
            if r and os.path.exists(p):
                return p
    return None


def pythonw():
    exe = sys.executable
    w = os.path.join(os.path.dirname(exe), "pythonw.exe")
    return w if os.path.exists(w) else exe


class App:
    def __init__(self):
        self.cfg_path = os.path.join(APPDIR, "settings.json")
        self.cfg = {"pin": "%06d" % secrets.randbelow(1000000), "side": 0, "peer": "", "speed": 1.0,
                    "clip": True, "running": True}
        try:
            with open(self.cfg_path, encoding="utf-8") as f:
                self.cfg.update(json.load(f))
        except (OSError, ValueError):
            pass
        self.save()
        self.node_id = secrets.randbits(62)
        self.cond = threading.Condition()
        self.v = 1
        self.status, self.state, self.ping = "", 0, None
        self.transfer = {"text": "", "pct": -1}
        self.node = None
        self.token = secrets.token_urlsafe(24)
        self.port = 0
        self.tray = None
        self.clip = None
        self.icon_dir = os.path.join(APPDIR, "icons")
        self.send_dir = os.path.join(tempfile.gettempdir(), "KM-send")
        self.preview_peer = None
        self.window = None
        self.window_lock = threading.Lock()

    # -------- state shared with the window
    def save(self):
        try:
            with open(self.cfg_path + ".tmp", "w", encoding="utf-8") as f:
                json.dump(self.cfg, f, ensure_ascii=False, indent=1)
            os.replace(self.cfg_path + ".tmp", self.cfg_path)
        except OSError:
            pass

    def bump(self):
        with self.cond:
            self.v += 1
            self.cond.notify_all()

    def wait(self, since, timeout):
        with self.cond:
            self.cond.wait_for(lambda: self.v != since, timeout)

    def snapshot(self):
        n = self.node
        c = n.conn if n else None
        return {"v": self.v, "state": self.state, "stateName": STATE_NAMES.get(self.state, ""),
                "status": self.status, "running": bool(n and n.running),
                "peer": ({"name": c.peer_name, "ip": c.ip} if c else None),
                "ping": (round(self.ping, 1) if (c and self.ping is not None) else None),
                "side": self.cfg["side"], "pin": self.cfg["pin"], "peerAddr": self.cfg["peer"],
                "speed": self.cfg["speed"], "clip": self.cfg["clip"], "autostart": self.autostart_on(),
                "name": socket.gethostname(), "ips": core.main_ipv4(), "transfer": self.transfer,
                "hotkey": bool(self.tray and self.tray.hotkey_ok) or PREVIEW, "version": VERSION,
                "preview": PREVIEW}

    # -------- node
    def start_node(self):
        self.stop_node()
        n = core.Node(self.cfg["pin"], side=int(self.cfg["side"]), peer_addr=self.cfg["peer"],
                      speed=float(self.cfg["speed"]), node_id=self.node_id,
                      port=24880 if PREVIEW else core.TCP_PORT,
                      hooks=not PREVIEW, inject=not PREVIEW, beacons=not PREVIEW)
        n.on_status = self._on_status
        n.on_state = self._on_state
        n.on_ping = self._on_ping
        n.on_transfer = self._on_transfer
        n.on_received = self._on_received
        n.on_clip = self._on_clip
        n.on_side = self._on_side
        for i in range(20):
            try:
                n.start()
                break
            except OSError:
                n.running = False
                if i == 19:
                    self._on_status("مش قادر يفتح البورت %d - غالبًا نسخة تانية من KM شغالة" % n.port)
                    return
                time.sleep(0.5)
        self.node = n
        self.bump()

    def stop_node(self):
        n, self.node = self.node, None
        if n:
            n.stop()
        self.ping = None
        self._on_state(0)
        self.status = "متوقف"
        self.bump()

    def _on_status(self, s):
        self.status = s
        self.bump()

    def _on_state(self, st):
        self.state = st
        if self.tray:
            self.tray.set_state(st)
        self.bump()

    def _on_ping(self, ms):
        self.ping = ms
        self.bump()

    def _on_transfer(self, text, pct):
        self.transfer = {"text": text, "pct": pct}
        self.bump()

    def _on_received(self, tops, count):
        if self.clip:
            self.clip.set_files(tops)
        if self.tray:
            self.tray.balloon("KM", "وصل %d ملف - دوس Ctrl+V في أي فولدر عشان تحطهم" % count)

    def _on_clip(self, text):
        if self.cfg["clip"] and self.clip:
            self.clip.set_text(text)

    def _on_side(self, s):
        self.cfg["side"] = s
        self.save()
        self.bump()

    def _local_clip(self, text):
        n = self.node
        if self.cfg["clip"] and n and n.conn:
            n.send_text(text)

    # -------- actions
    def send_paths(self, paths, after=None):
        n = self.node
        if not paths:
            return {"ok": False}
        if not (n and n.conn):
            self._on_transfer("مش متصل بالجهاز التاني لسه", -1)
            if after:
                after()
            return {"ok": False}
        n.send_files(paths, after=after)
        return {"ok": True}

    def send_copied(self):
        files = self.clip.get_files() if self.clip else []
        if not files:
            self._on_transfer("مفيش ملفات منسوخة - اعمل Copy لملفات أو فولدر الأول وبعدين Ctrl+Alt+C", -1)
            return {"ok": False}
        return self.send_paths(files)

    def autostart_on(self):
        if PREVIEW:
            return False
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run") as k:
                winreg.QueryValueEx(k, "KM")
            return True
        except OSError:
            return False

    def set_autostart(self, on):
        if PREVIEW:
            return
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", 0,
                            winreg.KEY_SET_VALUE) as k:
            if on:
                winreg.SetValueEx(k, "KM", 0, winreg.REG_SZ,
                                  '"%s" "%s" --tray' % (pythonw(), os.path.abspath(__file__)))
            else:
                try:
                    winreg.DeleteValue(k, "KM")
                except OSError:
                    pass

    def action(self, name, d):
        if name == "set":
            restart = False
            for key, val in d.items():
                if key == "pin":
                    val = str(val).strip()[:64]
                    if not val or val == self.cfg["pin"]:
                        continue
                    restart = True
                elif key == "peer":
                    val = str(val).strip()[:100]
                    if val == self.cfg["peer"]:
                        continue
                    restart = True
                elif key == "side":
                    val = int(val)
                    if val not in (0, 1, 2, 3):
                        continue
                    if self.node:
                        self.node.set_side(val)
                elif key == "speed":
                    val = min(3.0, max(0.3, float(val)))
                    if self.node:
                        self.node.speed = val
                elif key == "clip":
                    val = bool(val)
                    if self.clip:
                        self.clip.enabled = val
                elif key == "autostart":
                    self.set_autostart(bool(val))
                    continue
                else:
                    continue
                self.cfg[key] = val
            self.save()
            if restart and self.cfg["running"]:
                self.start_node()
            self.bump()
        elif name == "start":
            self.cfg["running"] = True
            self.save()
            self.start_node()
        elif name == "stop":
            self.cfg["running"] = False
            self.save()
            self.stop_node()
        elif name == "pick_files":
            return self.send_paths(win.pick_files(self.ui_hwnd()))
        elif name == "pick_folder":
            p = win.pick_folder(self.ui_hwnd())
            return self.send_paths([p] if p else [])
        elif name == "send_copied":
            return self.send_copied()
        elif name == "send_batch":
            b = "".join(ch for ch in str(d.get("b", "")) if ch.isalnum())
            folder = os.path.join(self.send_dir, b)
            if not b or not os.path.isdir(folder):
                return {"ok": False}
            tops = [os.path.join(folder, x) for x in os.listdir(folder)]
            return self.send_paths(tops, after=lambda: shutil.rmtree(folder, ignore_errors=True))
        elif name == "open_inbox":
            inbox = core.default_inbox()
            os.makedirs(inbox, exist_ok=True)
            os.startfile(inbox)
        elif name == "show":
            threading.Thread(target=self.show_ui, daemon=True).start()
        elif name == "quit":
            threading.Thread(target=self.quit, daemon=True).start()
        return {"ok": True}

    def upload(self, qs, rfile, length):
        b = "".join(ch for ch in qs.get("b", [""])[0] if ch.isalnum())[:40]
        if not b:
            raise ValueError("no batch")
        full = os.path.join(self.send_dir, b, *core.clean_rel(qs.get("n", ["file"])[0]))
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "wb") as f:
            left = length
            while left > 0:
                chunk = rfile.read(min(core.CHUNK, left))
                if not chunk:
                    raise IOError("upload cut")
                f.write(chunk)
                left -= len(chunk)

    # -------- window
    def url(self):
        return "http://127.0.0.1:%d/?t=%s" % (self.port, self.token)

    def ui_hwnd(self):
        w = self.window
        return w.hwnd if w and w.controller else win.find_ui_window()

    def show_ui(self):
        with self.window_lock:
            if self.window is None:
                self.window = km_window.Window(self.url(), os.path.join(APPDIR, "webview"), self.icon_dir)
            if self.window.open():
                return
        self.show_in_edge()

    def show_in_edge(self):  # fallback: no WebView2 runtime on this PC
        h = win.find_ui_window()
        if h:
            win.focus_window(h)
            return
        br = find_browser()
        if br:
            subprocess.Popen([br, "--app=" + self.url(), "--user-data-dir=" + os.path.join(APPDIR, "window"),
                              "--window-size=1040,760", "--no-first-run", "--no-default-browser-check",
                              "--disable-features=Translate"], creationflags=0x08000000)
        else:
            os.startfile(self.url())

    def quit(self):
        try:
            self.stop_node()
        finally:
            if self.tray:
                self.tray.close()
            time.sleep(0.3)
            os._exit(0)


APP = None


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _reply(self, code, body=b"", ctype="application/json; charset=utf-8"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        elif isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _allowed(self):  # only this PC, only our page
        return (self.headers.get("Host", "") == "127.0.0.1:%d" % APP.port and
                (self.headers.get("X-KM-Token") == APP.token))

    def do_GET(self):
        u = urllib.parse.urlsplit(self.path)
        qs = urllib.parse.parse_qs(u.query)
        if self.headers.get("Host", "") != "127.0.0.1:%d" % APP.port:
            return self._reply(403, "")
        if u.path == "/":
            if qs.get("t", [""])[0] != APP.token:
                return self._reply(403, "افتح KM من الأيقونة اللي جنب الساعة", "text/plain; charset=utf-8")
            html = PAGE.replace("%%TOKEN%%", APP.token)
            return self._reply(200, html, "text/html; charset=utf-8")
        if u.path == "/icon.png":
            with open(win.cached_icon(APP.icon_dir, 192, None, "png"), "rb") as f:
                return self._reply(200, f.read(), "image/png")
        if u.path == "/api/state":
            if not self._allowed():
                return self._reply(403, {})
            try:
                since = int(qs.get("v", ["0"])[0])
            except ValueError:
                since = 0
            APP.wait(since, 25)
            return self._reply(200, APP.snapshot())
        self._reply(404, {})

    def do_POST(self):
        if not self._allowed():
            return self._reply(403, {})
        u = urllib.parse.urlsplit(self.path)
        length = int(self.headers.get("Content-Length") or 0)
        try:
            if u.path == "/api/upload":
                APP.upload(urllib.parse.parse_qs(u.query), self.rfile, length)
                return self._reply(200, {"ok": True})
            data = json.loads(self.rfile.read(length).decode("utf-8") or "{}") if length else {}
            if u.path.startswith("/api/"):
                return self._reply(200, APP.action(u.path[5:], data) or {"ok": True})
        except Exception as e:
            return self._reply(500, {"ok": False, "error": str(e)})
        self._reply(404, {})


def serve():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    srv.daemon_threads = True
    APP.port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    if not PREVIEW:
        with open(os.path.join(APPDIR, "window.json"), "w", encoding="utf-8") as f:
            json.dump({"port": APP.port, "token": APP.token}, f)


def poke_running_copy():
    """Another KM is running: ask it to show its window."""
    try:
        with open(os.path.join(APPDIR, "window.json"), encoding="utf-8") as f:
            j = json.load(f)
        req = urllib.request.Request("http://127.0.0.1:%d/api/show" % j["port"], data=b"{}", method="POST",
                                     headers={"X-KM-Token": j["token"], "Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=3).read()
        return True
    except Exception:
        return False


def main():
    global APP
    if "--make-icon" in sys.argv:
        out = sys.argv[sys.argv.index("--make-icon") + 1] if len(sys.argv) > sys.argv.index("--make-icon") + 1 \
            else os.path.join(HERE, "KM.ico")
        sizes = [16, 20, 24, 32, 40, 48, 64, 128, 256]
        with open(out, "wb") as f:
            f.write(win.ico_bytes([(s, win.render(s)) for s in sizes]))
        with open(os.path.splitext(out)[0] + ".png", "wb") as f:
            f.write(win.png_bytes(256, win.render(256)))
        print("wrote", out)
        return
    core.make_dpi_aware()
    core.shell32.SetCurrentProcessExplicitAppUserModelID(core.ctypes.c_wchar_p("abanoubnasser.KM"))
    if not PREVIEW and not win.single_instance("Local\\KM-python-single-instance"):
        if not poke_running_copy():
            win.message_box("KM شغال بالفعل - افتحه من الأيقونة اللي جنب الساعة.")
        return
    APP = App()
    serve()
    if not PREVIEW:
        APP.clip = win.Clipboard(APP._local_clip)
        APP.clip.enabled = APP.cfg["clip"]
        APP.tray = win.Tray(APP.icon_dir, APP.show_ui, APP.send_copied, APP.quit)
        APP.tray.set_state(APP.state)
    if APP.cfg["running"]:
        APP.start_node()
    else:
        APP.stop_node()
    if PREVIEW:  # a pretend second PC on this machine, so the window shows a live connection
        peer = core.Node(APP.cfg["pin"], side=1, port=24882, peer_addr="127.0.0.1:24880", node_id=1,
                         name="LAPTOP", hooks=False, inject=False, beacons=False)
        peer.start()
        APP.preview_peer = peer
        print(APP.url(), flush=True)
        if "--window" in sys.argv:
            APP.show_ui()
    elif "--tray" not in sys.argv:
        APP.show_ui()
    while True:
        time.sleep(3600)


if __name__ == "__main__":
    main()
