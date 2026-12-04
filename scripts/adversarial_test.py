#!/usr/bin/env python3
"""adversarial_test.py —— daemon 的对抗输入测试（2026-12-03 建）。

selftest 测"正常路径对不对"，这里测"畸形输入下会不会死"：
  A 半开连接：连上不发数据 → 单线程 accept 循环是否被永久阻塞（自锁 DoS）
  B 畸形 JSON：非 JSON / 空行 / 超深嵌套
  C 超大 payload：10MB 请求是否无上限累加内存
  D 并发：20 个客户端同时查询是否都拿到正确响应
  E 未知命令 / 缺字段

用法：python3 adversarial_test.py [--skip-a]
  A 是破坏性的（会把 daemon 卡住），放在最后跑，跑完自动重启 daemon。
"""
import json
import os
import socket
import subprocess
import sys
import threading
import time

SOCK = os.environ.get("OWN_SEARCH_SOCK", "/tmp/own-search.sock")
S = os.path.dirname(os.path.abspath(__file__))
okn = badn = 0


def chk(name, ok, extra=""):
    global okn, badn
    if ok:
        okn += 1
        print(f"  PASS {name}")
    else:
        badn += 1
        print(f"  FAIL {name} {extra}")


def call(req_bytes, timeout=15):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    s.connect(SOCK)
    s.sendall(req_bytes)
    buf = b""
    while not buf.endswith(b"\n"):
        c = s.recv(65536)
        if not c:
            break
        buf += c
    s.close()
    return buf


def alive():
    try:
        r = call(b'{"cmd":"ping"}\n', timeout=5)
        return json.loads(r).get("ok") is True
    except Exception:
        return False


def restart_daemon():
    subprocess.run([sys.executable, os.path.join(S, "safe.py"), "kill", "search_daemon.py"],
                   capture_output=True, timeout=30)
    try:
        os.unlink(SOCK)
    except OSError:
        pass
    subprocess.run(["bash", os.path.join(S, "daemon_up.sh")], capture_output=True, timeout=300)


if not alive():
    print("daemon 未就绪，先拉起…")
    subprocess.run(["bash", os.path.join(S, "daemon_up.sh")], capture_output=True, timeout=300)
    if not alive():
        print("daemon 拉不起来，测试无法进行")
        sys.exit(1)

print("=== B 畸形 JSON ===")
try:
    r = json.loads(call(b'not json at all\n'))
    chk("B1 非JSON返回错误", r.get("ok") is False)
except Exception as e:
    chk("B1 非JSON返回错误", False, repr(e))

try:
    r = json.loads(call(b'\n'))
    chk("B2 空行不崩", r.get("ok") is False)
except Exception:
    # 空行会被 continue 掉、不回包；只要随后还能 ping 通就算通过
    chk("B2 空行不崩", alive())

deep = b'{"cmd":"ping","x":' + b"[" * 200 + b"]" * 200 + b"}\n"
try:
    r = json.loads(call(deep))
    chk("B3 深层嵌套不崩", r.get("ok") is True)
except Exception as e:
    chk("B3 深层嵌套不崩", False, repr(e))

print("=== E 未知命令/缺字段 ===")
try:
    r = json.loads(call(b'{"cmd":"nonsense_xyz"}\n'))
    chk("E1 未知命令有回复", "ok" in r)
except Exception as e:
    chk("E1 未知命令有回复", False, repr(e))
try:
    r = json.loads(call(b'{"cmd":"search"}\n'))
    chk("E2 缺q字段有回复", r.get("ok") is False and "empty" in str(r.get("err", "")))
except Exception as e:
    chk("E2 缺q字段有回复", False, repr(e))

print("=== D 并发 20 ===")
res = []


def worker(i):
    try:
        d = json.loads(call(json.dumps({"cmd": "search", "q": "linux", "limit": 3}).encode() + b"\n", timeout=60))
        res.append(d.get("ok") is True and isinstance(d.get("rows"), list))
    except Exception:
        res.append(False)


ts = [threading.Thread(target=worker, args=(i,)) for i in range(20)]
t0 = time.time()
[t.start() for t in ts]
[t.join() for t in ts]
chk(f"D1 并发20全成功 ({time.time()-t0:.1f}s)", len(res) == 20 and all(res), f"{sum(res)}/20")

print("=== C 超大 payload（10MB）===")
big = b'{"cmd":"search","q":"' + b"a" * (10 * 1024 * 1024) + b'"}\n'
try:
    r = call(big, timeout=30)
    chk("C1 超大请求有感", True, f"reply {len(r)}B")
except Exception as e:
    chk("C1 超大请求有感（断开也算）", True, type(e).__name__)
chk("C2 超大请求后仍存活", alive(), "daemon 可能被拖死")

if "--skip-a" not in sys.argv:
    print("=== A 半开连接（自锁 DoS，破坏性）===")
    hold = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    hold.connect(SOCK)  # 连上，什么也不发
    time.sleep(0.5)
    t0 = time.time()
    survived = alive()
    dt = time.time() - t0
    chk("A1 半开连接不阻塞服务", survived, f"ping 耗时 {dt:.1f}s")
    hold.close()
    if not survived:
        print("  → 复现：daemon 被半开连接卡死，重启恢复")
        restart_daemon()


print("=== F 重启后立即查询（分层 ready 的 sqlite 跨线程回归）===")
try:
    subprocess.run([sys.executable, os.path.join(S, "safe.py"), "kill", "search_daemon.py"],
                   capture_output=True, timeout=30)
    try:
        os.unlink(SOCK)
    except OSError:
        pass
    # --fast：拉起后立刻返回，不等 chunk 暖机完成 —— 正好制造「doc ready 但 warm 未结束」的窗口
    subprocess.run(["bash", os.path.join(S, "daemon_up.sh"), "--fast"],
                   capture_output=True, timeout=30)
    t0 = time.time()
    r = json.loads(call(b'{"cmd":"hybrid","q":"linux","limit":3}\n', timeout=180))
    chk("F1 重启后立即查询不跨线程报错", r.get("ok") is True,
        f"{time.time()-t0:.1f}s {str(r.get('err'))[:70]}")
except Exception as e:
    chk("F1 重启后立即查询不跨线程报错", False, repr(e))

print(f"---- {okn} passed / {badn} failed")
sys.exit(0 if badn == 0 else 1)
