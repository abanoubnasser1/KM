"""Self-test for km_core (no real mouse/keyboard is touched)."""
import os, queue, shutil, struct, sys, tempfile, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import km_core as k

fails = 0


def check(ok, what):
    global fails
    print(("PASS " if ok else "FAIL ") + what)
    if not ok:
        fails += 1


def wait(cond, t=15):
    end = time.time() + t
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


tmp = tempfile.mkdtemp(prefix="kmtest")
opts = dict(hooks=False, inject=False, beacons=False)
A = k.Node("123456", side=0, port=24970, node_id=100, name="A", inbox=os.path.join(tmp, "inA"), **opts)
A.start()
C = k.Node("999999", port=24974, peer_addr="127.0.0.1:24970", node_id=300, name="C", **opts)
C.start()
check(wait(lambda: C.auth_failed), "wrong PIN rejected")
check(A.conn is None, "no connection with wrong PIN")
C.stop()

B = k.Node("123456", side=3, port=24972, peer_addr="127.0.0.1:24970", node_id=200, name="B",
           inbox=os.path.join(tmp, "inB"), **opts)
got = queue.Queue()
B.on_message = lambda m: got.put(m) if m[:1] not in (b"T",) else None
B.start()
check(wait(lambda: A.conn and B.conn), "connected (no main PC)")
check(A.conn.peer_name == "B" and B.conn.peer_name == "A", "names exchanged")
check(wait(lambda: B.side == 1), "layout synced: A says B is on its right -> B sees A on its left")
B.set_side(2)
check(wait(lambda: A.side == 3), "side changed live from the other PC")

while not got.empty():
    got.get()
A._send(b"E" + struct.pack("<f", 0.25))
A._send(k._mv(-7, 12))
A._send(b"K" + struct.pack("<HHB", 0x41, 0x1E, 0))
msgs = [got.get(timeout=3) for _ in range(3)]
check([m[:1] for m in msgs] == [b"E", b"M", b"K"] and B.controlled, "input messages arrive in order")
for i in range(2000):
    A._send(k._mv(i % 50, 1))
A._send(b"B\x01\x01")
sx = sy = n = 0
while True:
    m = got.get(timeout=3)
    if m[:1] != b"M":
        break
    dx, dy = struct.unpack_from("<hh", m, 1)
    sx += dx; sy += dy; n += 1
check(sx == 49000 and sy == 2000 and m[:1] == b"B", "2000 moves merged into %d, distance exact" % n)

A.forwarding = True
B._send(b"E" + struct.pack("<f", 0.5))
check(wait(lambda: not A.forwarding and A.controlled, 3), "other PC takes over: its mouse comes to this screen")

clipA, clipB = queue.Queue(), queue.Queue()
A.on_clip, B.on_clip = clipA.put, clipB.put
big = "".join("سطر نص عربي %d\r\n" % i for i in range(20000))
check(A.send_text(big) and clipB.get(timeout=10) == big, "copied text A -> B (%d KB)" % (len(big.encode()) // 1024))
check(B.send_text("hello من اللاب") and clipA.get(timeout=5) == "hello من اللاب", "copied text B -> A")
pings = []
A.on_ping = pings.append
check(wait(lambda: pings, 5), "latency measured")

src = os.path.join(tmp, "src")
os.makedirs(os.path.join(src, "Photos", "Trip"))
open(os.path.join(src, "ملاحظات.txt"), "w", encoding="utf-8").write("أهلا")
data = os.urandom(20 * 1024 * 1024)
open(os.path.join(src, "big.bin"), "wb").write(data)
open(os.path.join(src, "Photos", "Trip", "a.jpg"), "wb").write(b"jpg")
recv = queue.Queue()
A.on_received = lambda tops, c: recv.put(c)
t0 = time.time()
B.send_files([os.path.join(src, "ملاحظات.txt"), os.path.join(src, "big.bin"), os.path.join(src, "Photos")])
check(recv.get(timeout=60) == 3, "files B -> A (20 MB in %.2fs)" % (time.time() - t0))
inA = os.path.join(tmp, "inA")
check(open(os.path.join(inA, "big.bin"), "rb").read() == data and
      os.path.exists(os.path.join(inA, "ملاحظات.txt")) and
      os.path.exists(os.path.join(inA, "Photos", "Trip", "a.jpg")), "contents, Arabic names, folders")
recvB = queue.Queue()
B.on_received = lambda tops, c: recvB.put(c)
A.send_files([os.path.join(src, "Photos")])
check(recvB.get(timeout=20) == 1, "files A -> B")
A.stop(); B.stop()

D = k.Node("1111", port=24976, peer_addr="127.0.0.1:24978", node_id=10, **opts)
E = k.Node("1111", port=24978, peer_addr="127.0.0.1:24976", node_id=20, **opts)
D.start(); E.start()
time.sleep(4)
check(D.conn and E.conn and D.conn.alive and E.conn.alive and D.conn.initiator == E.conn.initiator,
      "both dial each other at once -> they agree on one connection")
D.stop(); E.stop()
shutil.rmtree(tmp, ignore_errors=True)
print("ALL PASSED" if fails == 0 else "%d FAILED" % fails)
sys.exit(fails)
