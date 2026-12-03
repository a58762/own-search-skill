#!/usr/bin/env bash
# daemon_up.sh —— 启动/等待常驻检索服务（把模型和 DB 连接留在内存里）
# 收益实测：sem 单次 22.8s → 亚秒；search 1.0s → ~0.05s
#
# 2026-12-03 修三处（均有实测证据）：
#  1) 冷缓存 warm 实测 10.1s ~ 180s+，原 10s 探测必误判失败 → 触发反复拉起僵尸实例
#     日志里堆出 pid 324/566/550/482/983/1062/490 就是这个原因。上限改 240s。
#  2) 就绪判据从「connect 成功」改为「ping 回 ready:true」：warm 期间 socket 已 listen
#     但主循环还没 accept，connect 成功≠可用（旧 _autostart 因此误报就绪，查询干等 30s）。
#  3) 加 flock 单飞 + 孤儿识别：已有实例在暖机就只等不杀；无响应才清理重启。
set -u
S=$(cd "$(dirname "$0")/.." && pwd)
export PYTHONPATH="${PYTHONPATH:-}:/opt/toolchain/pylibs"
SOCK="${OWN_SEARCH_SOCK:-/tmp/own-search.sock}"
LOG="${OWN_SEARCH_LOG:-/sandbox/workspace/.own-search/daemon.log}"
WAIT="${OWN_SEARCH_WAIT:-240}"
FAST=0
for a in "$@"; do [ "$a" = "--fast" ] && FAST=1; done
mkdir -p "$(dirname "$LOG")" 2>/dev/null

probe() {
  # 输出 pid=.. ready=true|false；连不上或回包异常则非 0
  python3 - "$SOCK" <<'PY'
import json, socket, sys
try:
    s = socket.socket(socket.AF_UNIX); s.settimeout(2); s.connect(sys.argv[1])
    s.sendall(b'{"cmd":"ping"}\n')
    d = b""
    while not d.endswith(b"\n"):
        c = s.recv(4096)
        if not c:
            break
        d += c
    r = json.loads(d)
    print(f"pid={r.get('pid')} ready={'true' if r.get('ready') else 'false'}")
    sys.exit(0 if r.get("ok") else 1)
except Exception:
    sys.exit(1)
PY
}

if probe 2>/dev/null | grep -q ready=true; then
  echo "已在运行：$(probe)"
  exit 0
fi

exec 9>"${SOCK}.up.lock"
if flock -n 9; then
  if probe >/dev/null 2>&1; then
    echo "已有实例在暖机，等待就绪…"
  else
    # 无响应：可能是孤儿 socket 或卡死实例，清理后重启
    if [ -S "$SOCK" ]; then
      python3 "$S/scripts/safe.py" kill search_daemon.py >/dev/null 2>&1
      sleep 1
      rm -f "$SOCK"
    fi
    setsid nohup python3 "$S/scripts/search_daemon.py" 9>&- >>"$LOG" 2>&1 &
  fi
else
  echo "另一实例正在启动，等待就绪…"
fi

i=0
if [ "$FAST" = "1" ]; then
  sleep 1
  if probe >/dev/null 2>&1; then echo "已拉起（不等暖机）：$(probe)"; exit 0; fi
  echo "已尝试拉起，暖机中见日志：$LOG"; exit 0
fi

while [ "$i" -lt "$WAIT" ]; do
  if probe 2>/dev/null | grep -q ready=true; then
    echo "已启动：$(probe)"
    exit 0
  fi
  i=$((i + 1))
  sleep 1
done
echo "启动超时 ${WAIT}s（未见 ready），看日志：$LOG"
tail -8 "$LOG" 2>/dev/null
exit 1
