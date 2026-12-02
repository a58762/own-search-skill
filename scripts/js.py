#!/usr/bin/env python3
"""js.py —— jobd 的极简客户端（只 import socket/json/sys，冷启动 ~50ms）。

用法：
  js.py run "sleep 30; echo done"      # 立即返回 job_id
  js.py status <job_id>                # running / completed / failed / killed
  js.py tail <job_id> [lines]          # 读输出尾部
  js.py kill <job_id>
  js.py list
  js.py --status                       # jobd 是否在跑

jobd 不在时自动拉起（与 s.py 拉 daemon 同一套逻辑）。
"""
import json
import os
import socket
import sys

SOCK = os.environ.get("JOBD_SOCK", "/tmp/jobd.sock")
PYLIBS = "/opt/toolchain/pylibs"


def _autostart():
    import subprocess
    import time
    d = os.path.dirname(os.path.abspath(__file__))
    script = os.path.join(d, "jobd.py")
    if not os.path.isfile(script):
        return False
    env = dict(os.environ, PYTHONPATH=PYLIBS + ":" + os.environ.get("PYTHONPATH", ""))
    subprocess.Popen([sys.executable, script], stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True, env=env)
    for _ in range(60):
        if os.path.exists(SOCK):
            try:
                p = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                p.settimeout(1.0)
                p.connect(SOCK)
                p.close()
                return True
            except Exception:
                pass
        time.sleep(0.2)
    return False


def call(req, timeout=20.0, autostart=True):
    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(timeout)
        s.connect(SOCK)
    except OSError:
        if not autostart or not _autostart():
            raise
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(timeout)
        s.connect(SOCK)
    s.sendall(json.dumps(req).encode() + b"\n")
    buf = b""
    while not buf.endswith(b"\n"):
        chunk = s.recv(65536)
        if not chunk:
            break
        buf += chunk
    s.close()
    return json.loads(buf)


def main():
    a = sys.argv[1:]
    if not a:
        print(__doc__)
        return 4
    if a[0] == "--status":
        try:
            r = call({"cmd": "ping"}, 2.0, autostart=False)
            print(f"jobd 运行中 pid={r.get('pid')}")
            return 0
        except Exception:
            print("jobd 未运行（首次调用会自动拉起）")
            return 1
    cmd = a[0]
    if cmd == "run":
        r = call({"cmd": "run", "command": a[1]})
        print(r.get("job_id", r))
    elif cmd == "status":
        print(call({"cmd": "status", "job_id": a[1]}).get("status"))
    elif cmd == "tail":
        r = call({"cmd": "tail", "job_id": a[1], "lines": int(a[2]) if len(a) > 2 else 20})
        print((r.get("stdout") or "").rstrip())
        if r.get("stderr"):
            print("--- stderr ---")
            print(r["stderr"].rstrip())
    elif cmd == "kill":
        print(call({"cmd": "kill", "job_id": a[1]}))
    elif cmd == "list":
        print(json.dumps(call({"cmd": "list"}), ensure_ascii=False, indent=2)[:2000])
    else:
        print(f"未知命令 {cmd}")
        return 4
    return 0


if __name__ == "__main__":
    sys.exit(main())
