#!/usr/bin/env python3
"""s.py —— 极简查询客户端，只走 daemon socket，不 import 重型模块。

为什么不直接用 local_search.py：它模块级 import 了 sqlite3/urllib/argparse，
光 import 就要 513ms。而 daemon 常驻后查询本身只要几十毫秒，CLI 的启动成本
反而成了大头。这个脚本只 import socket/json/sys，冷启动 ~60ms。

用法：
  python3 s.py "关键词"              # hybrid（默认）
  python3 s.py "关键词" --mode sem   # 纯语义
  python3 s.py "关键词" --mode bm25  # 纯词面
  python3 s.py --status              # 看 daemon 状态

daemon 未启动时会给出提示（不静默降级，避免用户以为很快其实在本地算 20 秒）。
"""
import json
import os
import socket
import sys

SOCK = os.environ.get("OWN_SEARCH_SOCK", "/tmp/own-search.sock")
MODE = {"hybrid": "hybrid", "sem": "sem", "bm25": "search", "search": "search", "chunk": "sem_chunk"}


def _autostart():
    """daemon 不在时自动拉起。
    为什么必须这么做：daemon 有闲置超时（默认 1800s），闲置后自己退出；
    用户隔一段时间再查就会撞上"daemon 未启动"，体验等于每次冷启动 20 秒。
    客户端负责兜底，用户不该知道 daemon 的存在。
    只在连接失败时才会走到这里，正常查询零额外开销。"""
    import subprocess
    import time
    up = os.path.join(os.path.dirname(os.path.abspath(__file__)), "daemon_up.sh")
    if not os.path.isfile(up):
        return False
    subprocess.Popen(["bash", up], stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)
    # 等 socket 出现（预热 42587 块大约 40-70 秒，这里给足 90 秒）
    for _ in range(180):
        if os.path.exists(SOCK):
            try:
                probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                probe.settimeout(1.0)
                probe.connect(SOCK)
                probe.close()
                return True
            except Exception:
                pass
        time.sleep(0.5)
    return False


def call(req, timeout=30.0, autostart=True):
    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(timeout)
        s.connect(SOCK)
    except (FileNotFoundError, ConnectionRefusedError, OSError):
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
    args = [a for a in sys.argv[1:]]
    if not args:
        print(__doc__)
        return 4
    if "--status" in args:
        try:
            r = call({"cmd": "ping"}, 2.0, autostart=False)
            print(f"daemon 运行中 pid={r.get('pid')} model={r.get('model')}")
            return 0
        except Exception:
            print("daemon 未启动。运行：bash scripts/daemon_up.sh")
            return 1
    mode = "hybrid"
    limit = 10
    q = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--mode" and i + 1 < len(args):
            mode = args[i + 1]; i += 2; continue
        if a == "--limit" and i + 1 < len(args):
            limit = int(args[i + 1]); i += 2; continue
        q.append(a); i += 1
    query = " ".join(q).strip()
    if not query:
        print("查询为空", file=sys.stderr); return 4
    try:
        r = call({"cmd": MODE.get(mode, "hybrid"), "q": query, "limit": limit})
    except Exception:
        print("daemon 未启动，先运行：bash scripts/daemon_up.sh", file=sys.stderr)
        print("（不静默降级：本地冷启动要 20 秒以上）", file=sys.stderr)
        return 1
    if not r.get("ok"):
        print(f"查询失败：{r.get('err')}", file=sys.stderr); return 1
    rows = r.get("rows") or []
    if not rows:
        print(f"未命中「{query}」"); return 0
    print(f"=== {len(rows)} 条（{mode}）===")
    for i, x in enumerate(rows, 1):
        print(f"{i}. [{'%.3f' % x['score']}] {(x.get('title') or '')[:86]}")
        print(f"   {x.get('url', '')}")
        if x.get("snippet"):
            print(f"   ↳ {x['snippet'][:120]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
