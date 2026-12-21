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

VERSION = "4.0"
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
            return self.send_paths(win.pick_files(win.find_ui_window()))
        elif name == "pick_folder":
            p = win.pick_folder(win.find_ui_window())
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

    def show_ui(self):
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
    elif "--tray" not in sys.argv:
        APP.show_ui()
    while True:
        time.sleep(3600)


PAGE = r"""<!DOCTYPE html>
<html lang="ar" dir="rtl"><head><meta charset="utf-8">
<title>KM</title>
<link rel="icon" href="/icon.png">
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
:root{--bg:#f3f4fb;--card:#fff;--ink:#1e1b4b;--muted:#6b7280;--line:#e5e7f2;--acc:#5b5bf0;--acc2:#7c3aed;
 --ok:#22c55e;--warn:#f59e0b;--cyan:#06b6d4;--vio:#a855f7;--off:#94a3b8;--r:16px}
*{box-sizing:border-box}
html,body{margin:0;height:100%}
body{font-family:"Segoe UI",Tahoma,sans-serif;background:var(--bg);color:var(--ink);font-size:14px;overflow:auto}
header{background:linear-gradient(120deg,#6d6af6,#4f46e5 55%,#7c3aed);color:#fff;padding:18px 26px;display:flex;
 align-items:center;gap:14px;box-shadow:0 6px 24px rgba(79,70,229,.25)}
header img{width:46px;height:46px;border-radius:12px;box-shadow:0 4px 14px rgba(0,0,0,.18)}
header h1{margin:0;font-size:24px;letter-spacing:.5px}
header p{margin:2px 0 0;opacity:.85;font-size:13px}
.pill{margin-inline-start:auto;background:rgba(255,255,255,.16);border:1px solid rgba(255,255,255,.28);
 border-radius:999px;padding:7px 14px;display:flex;align-items:center;gap:8px;font-weight:600;white-space:nowrap}
.dot{width:10px;height:10px;border-radius:50%;background:var(--off);flex:none}
.s1 .dot,.dot.s1{background:var(--warn);animation:pulse 1.4s infinite}
.s2 .dot,.dot.s2{background:var(--ok)}
.s3 .dot,.dot.s3{background:var(--cyan)}
.s4 .dot,.dot.s4{background:var(--vio)}
@keyframes pulse{50%{opacity:.35}}
main{display:grid;grid-template-columns:1fr 1fr;gap:18px;padding:20px 22px;max-width:1120px;margin:0 auto}
@media(max-width:820px){main{grid-template-columns:1fr}}
.col{display:flex;flex-direction:column;gap:18px;min-width:0}
.card{background:var(--card);border-radius:var(--r);padding:18px 20px;box-shadow:0 1px 2px rgba(30,27,75,.05),0 8px 24px rgba(30,27,75,.06);border:1px solid var(--line)}
.card h2{margin:0 0 12px;font-size:15px;display:flex;align-items:center;gap:8px}
.card h2 .ic{width:26px;height:26px;border-radius:8px;display:grid;place-items:center;background:#eef0ff;color:var(--acc);font-size:15px}
.status{display:flex;gap:14px;align-items:center}
.big{width:52px;height:52px;border-radius:14px;display:grid;place-items:center;background:#f1f5f9;flex:none}
.big .dot{width:16px;height:16px}
.status b{font-size:16px;display:block}
.status small{color:var(--muted);display:block;margin-top:3px;line-height:1.5}
.row{display:flex;gap:10px;align-items:center;flex-wrap:wrap}
.kv{display:grid;grid-template-columns:auto 1fr;gap:8px 14px;align-items:center;margin:2px 0 14px}
.kv span{color:var(--muted)}
.kv code{font-family:Consolas,monospace;background:#f5f6fb;border-radius:6px;padding:2px 7px;direction:ltr;unicode-bidi:isolate}
label.f{display:block;font-weight:600;margin:12px 0 6px}
.hint{color:var(--muted);font-size:12.5px;margin-top:6px;line-height:1.55}
input[type=text],input[type=password]{width:100%;padding:10px 12px;border:1px solid var(--line);border-radius:10px;font:inherit;
 background:#fafbff;outline:none;transition:.15s;direction:ltr;text-align:right}
input:focus{border-color:var(--acc);box-shadow:0 0 0 3px rgba(91,91,240,.15);background:#fff}
.inp{position:relative}
.inp button{position:absolute;inset-inline-end:6px;top:50%;transform:translateY(-50%);border:0;background:none;cursor:pointer;
 color:var(--muted);font-size:13px;padding:6px}
.btn{border:0;border-radius:10px;padding:10px 16px;font:inherit;font-weight:600;cursor:pointer;background:#eef0ff;color:var(--acc);
 transition:.15s;display:inline-flex;align-items:center;gap:7px}
.btn:hover{filter:brightness(.96);transform:translateY(-1px)}
.btn.primary{background:linear-gradient(120deg,var(--acc),var(--acc2));color:#fff;box-shadow:0 6px 16px rgba(91,91,240,.28)}
.btn.danger{background:#fff1f2;color:#e11d48}
.btn:disabled{opacity:.45;cursor:default;transform:none}
.picker{direction:ltr;display:grid;grid-template-columns:repeat(3,1fr);grid-template-rows:repeat(3,58px);gap:8px;max-width:330px;margin:6px auto 0}
.slot{border:2px dashed #d7dbf0;border-radius:12px;background:#fafbff;cursor:pointer;display:grid;place-items:center;color:var(--muted);
 font:inherit;font-size:12.5px;transition:.15s}
.slot:hover{border-color:var(--acc);color:var(--acc)}
.slot.on{border:2px solid var(--acc);background:linear-gradient(120deg,#eef0ff,#f5efff);color:var(--acc);font-weight:700}
.me{grid-column:2;grid-row:2;border-radius:12px;background:linear-gradient(120deg,#6d6af6,#7c3aed);color:#fff;display:grid;place-items:center;font-weight:700}
.t{grid-column:2;grid-row:1}.l{grid-column:1;grid-row:2}.r{grid-column:3;grid-row:2}.b{grid-column:2;grid-row:3}
.drop{border:2px dashed #cfd3f2;border-radius:14px;padding:22px 14px;text-align:center;background:#fafbff;transition:.15s;color:var(--muted)}
.drop b{display:block;color:var(--ink);font-size:15px;margin:6px 0 4px}
.drop .em{font-size:30px}
.drop.over{border-color:var(--acc);background:#eef0ff;color:var(--acc)}
.drop.dis{opacity:.6}
.bar{height:8px;background:#eef0f7;border-radius:99px;overflow:hidden;margin-top:12px}
.bar i{display:block;height:100%;width:0;background:linear-gradient(90deg,var(--acc),var(--acc2));transition:width .2s}
.xfer{min-height:20px;margin-top:8px;color:var(--muted);font-size:13px}
.tg{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:10px 0;border-bottom:1px solid var(--line)}
.tg:last-child{border-bottom:0}
.tg small{display:block;color:var(--muted);font-size:12px;margin-top:2px}
.sw{position:relative;width:44px;height:24px;flex:none}
.sw input{opacity:0;width:0;height:0}
.sw i{position:absolute;inset:0;background:#d6d9e8;border-radius:99px;cursor:pointer;transition:.2s}
.sw i:before{content:"";position:absolute;width:18px;height:18px;top:3px;right:3px;background:#fff;border-radius:50%;transition:.2s;box-shadow:0 1px 3px rgba(0,0,0,.2)}
.sw input:checked+i{background:var(--acc)}
.sw input:checked+i:before{transform:translateX(-20px)}
input[type=range]{width:160px;accent-color:var(--acc)}
.keys{display:grid;gap:9px}
.keys div{display:flex;justify-content:space-between;gap:10px;align-items:center}
kbd{font-family:Consolas,monospace;background:#f5f6fb;border:1px solid var(--line);border-bottom-width:2px;border-radius:7px;padding:2px 8px;direction:ltr;white-space:nowrap}
.off{position:fixed;inset:0;background:rgba(243,244,251,.9);display:none;place-items:center;font-size:16px;font-weight:600}
.off.show{display:grid}
.ok{color:var(--ok)}
</style></head>
<body>
<header>
 <img src="/icon.png" alt="">
 <div><h1>KM</h1><p>ماوس وكيبورد واحد للجهازين - من غير جهاز رئيسي</p></div>
 <div class="pill" id="pill"><span class="dot"></span><span id="pillTxt">...</span></div>
</header>
<main>
 <div class="col">
  <section class="card">
   <h2><span class="ic">⚡</span>الحالة</h2>
   <div class="status" id="stBox"><div class="big"><span class="dot"></span></div>
    <div><b id="stName">...</b><small id="stText"></small></div></div>
   <div class="row" style="margin-top:14px">
    <button class="btn primary" id="startBtn">تشغيل</button>
    <button class="btn danger" id="stopBtn">إيقاف</button>
    <span class="hint" id="pingTxt"></span>
   </div>
  </section>
  <section class="card">
   <h2><span class="ic">🖥️</span>الجهاز ده</h2>
   <div class="kv"><span>الاسم</span><code id="hn"></code><span>الـ IP</span><code id="ips"></code></div>
   <label class="f" for="pin">الرقم السري</label>
   <div class="inp"><input type="password" id="pin" autocomplete="off" spellcheck="false"><button id="eye" type="button">إظهار</button></div>
   <div class="hint">لازم يبقى <b>نفس الرقم</b> على الجهازين. الاتصال كله متشفّر بيه.</div>
   <label class="f" for="peer">IP الجهاز التاني <span class="hint">(اختياري)</span></label>
   <input type="text" id="peer" placeholder="سيبه فاضي - الجهازين بيلاقوا بعض لوحدهم" spellcheck="false">
  </section>
  <section class="card">
   <h2><span class="ic">🧭</span>الجهاز التاني فين؟</h2>
   <div class="picker">
    <button class="slot t" data-s="2">فوق</button>
    <button class="slot l" data-s="1">شمال</button>
    <div class="me">الجهاز ده</div>
    <button class="slot r" data-s="0">يمين</button>
    <button class="slot b" data-s="3">تحت</button>
   </div>
   <div class="hint" style="text-align:center">تقدر تغيّره والبرنامج شغال - والجهاز التاني بيتظبط لوحده.</div>
  </section>
 </div>
 <div class="col">
  <section class="card">
   <h2><span class="ic">📁</span>نقل الملفات</h2>
   <div class="drop" id="drop"><div class="em">⇅</div><b>اسحب ملفات أو فولدرات هنا</b>وهتتبعت للجهاز التاني</div>
   <div class="row" style="margin-top:12px">
    <button class="btn" id="pickF">اختار ملفات</button>
    <button class="btn" id="pickD">اختار فولدر</button>
    <button class="btn" id="sendC">ابعت المنسوخ <kbd>Ctrl+Alt+C</kbd></button>
   </div>
   <div class="bar"><i id="barI"></i></div>
   <div class="xfer" id="xfer"></div>
   <div class="hint">اللي بيوصل بيتحفظ في <b>Downloads\KM</b> وبيتنسخ لوحده - دوس <kbd>Ctrl+V</kbd> في أي فولدر.
    <a href="#" id="inbox">افتح الفولدر</a></div>
  </section>
  <section class="card">
   <h2><span class="ic">⚙️</span>الإعدادات</h2>
   <div class="tg"><div>نسخ ولصق النص بين الجهازين<small>انسخ هنا والزق هناك، والعكس</small></div>
    <label class="sw"><input type="checkbox" id="clip"><i></i></label></div>
   <div class="tg"><div>يشتغل مع الويندوز<small>يفتح لوحده جنب الساعة</small></div>
    <label class="sw"><input type="checkbox" id="auto"><i></i></label></div>
   <div class="tg"><div>سرعة الماوس على الجهاز ده<small>لما ماوس الجهاز التاني يتحرك هنا</small></div>
    <div class="row"><input type="range" id="speed" min="0.5" max="3" step="0.1"><b id="speedV"></b></div></div>
  </section>
  <section class="card">
   <h2><span class="ic">⌨️</span>اختصارات</h2>
   <div class="keys">
    <div><span>رجّع الماوس والكيبورد لجهازك</span><kbd>Ctrl+Alt+Q</kbd></div>
    <div><span>ابعت الملفات اللي عملتلها Copy</span><kbd>Ctrl+Alt+C</kbd></div>
    <div><span>لو قفلت الشباك</span><span class="hint" style="margin:0">البرنامج بيفضل شغال جنب الساعة</span></div>
   </div>
   <div class="hint" id="hkWarn" style="display:none;color:#e11d48">Ctrl+Alt+C مستخدم من برنامج تاني (غالبًا نسخة KM.exe القديمة) - اقفله واقفل KM وافتحه تاني.</div>
   <div class="row" style="margin-top:14px;justify-content:space-between">
    <span class="hint" id="ver"></span><button class="btn danger" id="quit">خروج من البرنامج</button>
   </div>
  </section>
 </div>
</main>
<div class="off" id="off">البرنامج مقفول - افتحه تاني من KM.pyw</div>
<script>
const T="%%TOKEN%%";let S=null,V=0;
const $=id=>document.getElementById(id);
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
async function api(n,d){const r=await fetch('/api/'+n,{method:'POST',headers:{'X-KM-Token':T,'Content-Type':'application/json'},body:JSON.stringify(d||{})});return r.json()}
function setIf(el,val){if(document.activeElement!==el&&el.value!==val)el.value=val}
function render(s){S=s;
 document.body.className='s'+s.state;
 for(const el of [$('pill'),$('stBox')])el.className=el.className.replace(/\bs\d\b/g,'').trim()+' s'+s.state;
 $('pillTxt').textContent=s.stateName;$('stName').textContent=s.stateName;
 $('stText').textContent=(s.status&&s.status!==s.stateName)?s.status:(s.state==1?'شغّل KM على الجهاز التاني بنفس الرقم السري':'');
 $('pingTxt').textContent=s.ping!=null?('سرعة الاستجابة: '+s.ping+' ms'):'';
 $('startBtn').disabled=s.running;$('stopBtn').disabled=!s.running;
 $('hn').textContent=s.name;$('ips').textContent=(s.ips||[]).join('  ');
 setIf($('pin'),s.pin);setIf($('peer'),s.peerAddr);
 document.querySelectorAll('.slot').forEach(b=>b.classList.toggle('on',+b.dataset.s===s.side));
 $('clip').checked=s.clip;$('auto').checked=s.autostart;
 if(document.activeElement!==$('speed'))$('speed').value=s.speed;$('speedV').textContent=(+s.speed).toFixed(1)+'×';
 const t=s.transfer||{};if(!busy){$('xfer').textContent=t.text||'';$('barI').style.width=(t.pct>=0?t.pct:(t.text?100:0))+'%'}
 const con=!!s.peer;for(const id of ['pickF','pickD','sendC'])$(id).disabled=!con;$('drop').classList.toggle('dis',!con);
 $('ver').textContent='KM '+s.version+(s.preview?'  (معاينة)':'');
 $('hkWarn').style.display=s.hotkey?'none':'block';
}
async function loop(){for(;;){try{const r=await fetch('/api/state?v='+V,{headers:{'X-KM-Token':T}});if(!r.ok)throw 0;const s=await r.json();V=s.v;$('off').classList.remove('show');render(s)}catch(e){$('off').classList.add('show');await sleep(1500)}}}
$('startBtn').onclick=()=>api('start');$('stopBtn').onclick=()=>api('stop');
$('eye').onclick=()=>{const p=$('pin');const h=p.type==='password';p.type=h?'text':'password';$('eye').textContent=h?'إخفاء':'إظهار'};
for(const id of ['pin','peer']){const el=$(id);const go=()=>api('set',{[id]:el.value});el.addEventListener('change',go);el.addEventListener('keydown',e=>{if(e.key==='Enter')el.blur()})}
document.querySelectorAll('.slot').forEach(b=>b.onclick=()=>api('set',{side:+b.dataset.s}));
$('clip').onchange=e=>api('set',{clip:e.target.checked});$('auto').onchange=e=>api('set',{autostart:e.target.checked});
$('speed').oninput=e=>$('speedV').textContent=(+e.target.value).toFixed(1)+'×';$('speed').onchange=e=>api('set',{speed:+e.target.value});
$('pickF').onclick=()=>api('pick_files');$('pickD').onclick=()=>api('pick_folder');$('sendC').onclick=()=>api('send_copied');
$('inbox').onclick=e=>{e.preventDefault();api('open_inbox')};
$('quit').onclick=()=>{if(confirm('تقفل KM خالص؟ الماوس والكيبورد هيبطلوا يتشاركوا.'))api('quit')};
let busy=false;const dz=$('drop');
dz.addEventListener('dragover',e=>{e.preventDefault();dz.classList.add('over')});
dz.addEventListener('dragleave',()=>dz.classList.remove('over'));
document.addEventListener('dragover',e=>e.preventDefault());document.addEventListener('drop',e=>e.preventDefault());
dz.addEventListener('drop',async e=>{e.preventDefault();dz.classList.remove('over');
 if(!S||!S.peer){$('xfer').textContent='لازم الجهازين يكونوا متصلين الأول';return}
 const entries=[...e.dataTransfer.items].map(i=>i.webkitGetAsEntry&&i.webkitGetAsEntry()).filter(Boolean);
 const files=[];
 async function walk(en,path){if(en.isFile){files.push([path+en.name,await new Promise((a,b)=>en.file(a,b))])}
  else if(en.isDirectory){const rd=en.createReader();let part;do{part=await new Promise((a,b)=>rd.readEntries(a,b));for(const c of part)await walk(c,path+en.name+'/')}while(part.length)}}
 busy=true;try{for(const en of entries)await walk(en,'');
  if(!files.length){$('xfer').textContent='مفيش ملفات';return}
  const b=Date.now().toString(36)+Math.random().toString(36).slice(2,8);let i=0;
  for(const [n,f] of files){i++;$('xfer').textContent='بيجهز الملفات '+i+' / '+files.length+' ...';$('barI').style.width=(i*100/files.length)+'%';
   const r=await fetch('/api/upload?b='+b+'&n='+encodeURIComponent(n),{method:'POST',headers:{'X-KM-Token':T},body:f});if(!r.ok)throw new Error('upload')}
  busy=false;await api('send_batch',{b});
 }catch(err){$('xfer').textContent='حصلت مشكلة في تجهيز الملفات'}finally{busy=false}});
loop();
</script></body></html>
"""

if __name__ == "__main__":
    main()
