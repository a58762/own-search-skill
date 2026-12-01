#!/usr/bin/env bash
# daemon_up.sh —— 启动/检查常驻检索服务（把模型和 DB 连接留在内存里）
# 收益实测：sem 单次 22.8s → 亚秒；search 1.0s → ~0.05s
set -u
S=$(cd "$(dirname "$0")/.." && pwd)
export PYTHONPATH="${PYTHONPATH:-}:/opt/toolchain/pylibs"
SOCK="${OWN_SEARCH_SOCK:-/tmp/own-search.sock}"
LOG="${OWN_SEARCH_LOG:-/sandbox/workspace/.own-search/daemon.log}"
mkdir -p "$(dirname "$LOG")"

ping() {
  python3 - "$SOCK" <<'PY' 2>/dev/null
import json, socket, sys
try:
    s = socket.socket(socket.AF_UNIX); s.settimeout(1.5); s.connect(sys.argv[1])
    s.sendall(b'{"cmd":"ping"}\n')
    d = b""
    while not d.endswith(b"\n"):
        c = s.recv(4096)
        if not c: break
        d += c
    r = json.loads(d)
    print(f"pid={r.get('pid')} model={r.get('model')}")
    sys.exit(0)
except Exception:
    sys.exit(1)
PY
}

if ping; then
  echo "已在运行：$(ping)"
  exit 0
fi

if ! python3 -c "import onnxruntime" 2>/dev/null && [ -d /opt/toolchain/pylibs ]; then
  export PYTHONPATH="/opt/toolchain/pylibs:$PYTHONPATH"
fi

setsid nohup python3 "$S/scripts/search_daemon.py" >>"$LOG" 2>&1 &
for i in 1 2 3 4 5 6 7 8 9 10; do
  sleep 1
  if ping >/dev/null; then
    echo "已启动：$(ping)"
    exit 0
  fi
done
echo "启动失败，看日志：$LOG"; tail -5 "$LOG" 2>/dev/null
exit 1
