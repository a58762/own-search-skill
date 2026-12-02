#!/usr/bin/env bash
# safe.sh —— 安全命令包装。把本会话反复踩的坑做成默认安全的操作。
#
# 背景（都是真实踩过的）：
#   1. pkill -f <pattern> / pgrep -f <pattern> 会匹配到**执行这条命令的 shell 自身**，
#      因为它的命令行里就含这个 pattern → 自杀，exit -1，任务莫名中断。
#   2. 长耗时 + 大输出 + 复杂命令结构 → 平台把调用降级成 orphan_tool_call（静默丢弃）。
#   3. `cmd | tail` 若 cmd 里拉起了后台进程，后台进程继承管道 → 命令假超时。
#   4. 后台任务必须 setsid 完全脱离，否则占用输出管道。
#
# 用法：
#   bash safe.sh kill <pattern>        # 安全杀进程（排除自身与父进程）
#   bash safe.sh ps <pattern>          # 安全查进程
#   bash safe.sh run "<cmd>" [lines]   # 执行并只输出最后 N 行（默认 20）
#   bash safe.sh bg <script> <log>     # 后台跑脚本（setsid 脱离）
#   bash safe.sh wait <log> <pattern> [sec]  # 轮询等待日志出现某串
set -u
# tmux 在 /usr/bin 属 apt 包，沙箱重置会丢；持久副本在 workspace/bin/tmux
TMUX=${TMUX_BIN:-/sandbox/workspace/bin/tmux}
[ -x "$TMUX" ] || TMUX=tmux

MODE=${1:-}
shift || true

case "$MODE" in
  kill)
    PAT=${1:?需要 pattern}
    # 2026-12-02 实测：只排除 $$ 和 $PPID 不够——上一层的 shell（执行 bash safe.sh 的那个）
    # 命令行里同样含这个 pattern，PID 又是另一个值，照样会被误杀。
    # 因此额外排除：命令行含 safe.sh 的（都是本工具链的 shell）、含 awk 的。
    ME=$$
    PPID_=$PPID
    PIDS=$(ps -eo pid=,args= | awk -v me="$ME" -v pp="$PPID_" -v pat="$PAT" '
      $1==me || $1==pp {next}
      /awk/ {next}
      index($0, "safe.sh") > 0 {next}
      index($0, pat) > 0 {print $1}')
    if [ -z "$PIDS" ]; then echo "无匹配进程（已排除自身与 shell）"; exit 0; fi
    echo "将结束: $(echo $PIDS | tr '\n' ' ')"
    for p in $PIDS; do kill -9 "$p" 2>/dev/null && echo "  killed $p"; done
    ;;
  ps)
    PAT=${1:?需要 pattern}
    ps -eo pid=,pcpu=,etime=,args= | awk -v pat="$PAT" '!/awk/ && index($0,pat)>0 {printf "%s | %s%% | %s | %.60s\n",$1,$2,$3,substr($0,index($0,$4))}'
    ;;
  run)
    CMD=${1:?需要命令}
    LINES=${2:-20}
    OUT=$(mktemp /dev/shm/safe.XXXXXX)
    # 不用管道接 tail：先落文件再读，避免后台进程占住管道造成假超时
    if eval "$CMD" > "$OUT" 2>&1; then RC=0; else RC=$?; fi
    tail -n "$LINES" "$OUT"
    rm -f "$OUT"
    exit $RC
    ;;
  bg)
    SCRIPT=${1:?需要脚本路径}
    LOG=${2:-/dev/shm/bg.log}
    setsid nohup bash "$SCRIPT" > "$LOG" 2>&1 < /dev/null &
    echo "started pid=$! log=$LOG"
    ;;
  tx)
    # tmux 后台执行（2026-12-02 实测：主命令 0.015s 返回，比 setsid nohup 更干净）
    # 为什么更可靠：tmux 有独立 server 进程与会话，子进程不继承调用方的任何 fd，
    # 因此不存在"父 shell 退出/管道未关导致挂住"的可能；任务结束自动回收 session。
    # 用法: safe.sh tx <session名> "<命令>" [日志]
    NAME=${1:?需要 session 名}
    CMD=${2:?需要命令}
    LOG=${3:-/dev/shm/tx-$NAME.log}
    "$TMUX" kill-session -t "$NAME" 2>/dev/null || true
    "$TMUX" new-session -d -s "$NAME" "$CMD > $LOG 2>&1; echo '__EXIT__' >> $LOG"
    echo "tmux session=$NAME log=$LOG"
    ;;
  txls)
    "$TMUX" ls 2>&1 | head -20
    ;;
  txwait)
    # 等 tmux 任务结束（检测 __EXIT__ 标记）
    NAME=${1:?需要 session 名}
    SEC=${2:-600}
    LOG=${3:-/dev/shm/tx-$NAME.log}
    for i in $(seq 1 "$SEC"); do
      if grep -qa "__EXIT__" "$LOG" 2>/dev/null; then
        echo "完成（${i}s）"; tail -5 "$LOG" | grep -v __EXIT__; exit 0
      fi
      sleep 1
    done
    echo "超时 ${SEC}s"; tail -10 "$LOG" 2>/dev/null; exit 1
    ;;
  wait)
    LOG=${1:?需要日志路径}
    PAT=${2:?需要匹配串}
    SEC=${3:-300}
    for i in $(seq 1 "$SEC"); do
      if grep -qa "$PAT" "$LOG" 2>/dev/null; then
        echo "命中（${i}s）"; grep -a "$PAT" "$LOG" | tail -3; exit 0
      fi
      sleep 1
    done
    echo "超时 ${SEC}s 未出现「$PAT」"; tail -5 "$LOG" 2>/dev/null; exit 1
    ;;
  *)
    sed -n '2,20p' "$0" | sed 's/^# \{0,1\}//'
    exit 4
    ;;
esac
