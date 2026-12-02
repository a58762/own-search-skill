#!/usr/bin/env python3
"""safe.py —— safe.sh 的 Python 版：用 /proc 直读，绕开 shell 解析的脆弱点。

为什么值得重写（不是换 shell，是换语言）：
  bash 版 safe.sh kill 用 `ps -eo pid=,args= | awk -v pat=...` 过滤。三个真实问题：
    1. ps 输出按空白列切分，args 里带空格/制表符就会被切错；
    2. 中文/emoji 参数在不同 locale 下编码不一致，grep/awk 匹配会失灵；
    3. pattern 里含正则元字符（. * [ ]）时 awk 的 index() 与 grep -E 行为不同。
  /proc/<pid>/cmdline 是 NUL 分隔的原始字节，**不存在分隔歧义**，
  这是 Linux 上最可靠的拿命令行方式（ps 内部也是读它，然后做了有损的格式化）。

用法：
  python3 safe.py kill <pattern>     # 安全杀（排除自身、父进程、含 safe.py 的）
  python3 safe.py ps <pattern>
  python3 safe.py tx <name> "<cmd>" [log]
  python3 safe.py txwait <name> [sec] [log]
"""
import os
import signal
import sys
import time

TMUX = "/sandbox/workspace/bin/tmux"
if not os.access(TMUX, os.X_OK):
    TMUX = "tmux"


def _cmdline(pid):
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            return f.read().replace(b"\0", b" ").decode("utf-8", "replace").strip()
    except (FileNotFoundError, PermissionError, ProcessLookupError):
        return ""


def _iter_procs():
    for d in os.listdir("/proc"):
        if d.isdigit():
            pid = int(d)
            cmd = _cmdline(pid)
            if cmd:
                yield pid, cmd


def _self_chain():
    """自身 + 所有祖先进程，一个都不能杀"""
    chain = {os.getpid()}
    p = os.getppid()
    for _ in range(12):
        if p <= 1:
            break
        chain.add(p)
        try:
            with open(f"/proc/{p}/stat") as f:
                p = int(f.read().split(")")[-1].split()[1])
        except Exception:
            break
    return chain


def do_ps(pat):
    n = 0
    for pid, cmd in _iter_procs():
        if pat in cmd:
            print(f"{pid:<8}{cmd[:100]}")
            n += 1
    if not n:
        print("无匹配")
    return 0


def do_kill(pat):
    protect = _self_chain()
    targets = []
    for pid, cmd in _iter_procs():
        if pid in protect:
            continue
        # 排除所有跑 safe.py/safe.sh 的进程（包括调用链上的 shell）
        if "safe.py" in cmd or "safe.sh" in cmd:
            continue
        if pat in cmd:
            targets.append((pid, cmd))
    if not targets:
        print("无匹配进程（已排除自身与 shell）")
        return 0
    print("将结束: " + " ".join(str(p) for p, _ in targets))
    for pid, cmd in targets:
        try:
            os.kill(pid, signal.SIGKILL)
            print(f"  killed {pid}  {cmd[:60]}")
        except ProcessLookupError:
            pass
    return 0


def do_tx(name, cmd, log):
    import subprocess
    subprocess.run([TMUX, "kill-session", "-t", name],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    full = f"{cmd} > {log} 2>&1; echo '__EXIT__' >> {log}"
    subprocess.run([TMUX, "new-session", "-d", "-s", name, full], check=True)
    print(f"tmux session={name} log={log}")
    return 0


def do_txwait(name, sec, log):
    for i in range(1, sec + 1):
        try:
            with open(log, "rb") as f:
                data = f.read()
            if b"__EXIT__" in data:
                txt = data.decode("utf-8", "replace").replace("__EXIT__", "").strip()
                print(f"完成（{i}s）")
                print("\n".join(txt.splitlines()[-5:]))
                return 0
        except FileNotFoundError:
            pass
        time.sleep(1)
    print(f"超时 {sec}s")
    return 1


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 4
    mode = sys.argv[1]
    if mode == "ps":
        return do_ps(sys.argv[2])
    if mode == "kill":
        return do_kill(sys.argv[2])
    if mode == "tx":
        return do_tx(sys.argv[2], sys.argv[3], sys.argv[4] if len(sys.argv) > 4 else f"/dev/shm/tx-{sys.argv[2]}.log")
    if mode == "txwait":
        return do_txwait(sys.argv[2], int(sys.argv[3]) if len(sys.argv) > 3 else 600,
                         sys.argv[4] if len(sys.argv) > 4 else f"/dev/shm/tx-{sys.argv[2]}.log")
    print(f"未知模式 {mode}")
    return 4


if __name__ == "__main__":
    sys.exit(main())
