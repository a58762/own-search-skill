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

# 2026-12-03 事故换来的名单：本沙箱 PID 1 = s6-svscan，rc.init 起 `top sleep infinity`
# 作容器保活（实测 pid 80 ppid 11 = `sleep infinity`）。杀掉它 = 容器主进程退出 =
# 平台 502/504 并重启实例。所以这些名字一律不碰，无论 pattern 怎么写。
PROTECT_SUBSTR = (
    "s6-svscan", "s6-supervise", "s6-linux-init", "rc.init",
    "sleep infinity", "containerd-shim", "dockerd",
)
# 系统目录下的通用工具（/usr/bin/sleep 之类）泛匹配风险最高：
# killexe 命中这些必须显式 --force，默认只列清单。
SYS_EXE_DIRS = ("/usr/bin/", "/bin/", "/sbin/", "/usr/sbin/")


def _protected(pid, cmd, exe=""):
    if pid <= 1:
        return "init"
    s = (cmd or "") + " " + (exe or "")
    for p in PROTECT_SUBSTR:
        if p in s:
            return f"系统关键({p})"
    return ""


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

def do_kill(pat, dry=False, hard=False):
    # 2026-12-03 加固（原来只有"自身+祖先+含 safe.py"三防，实测仍有洞）：
    #  1) 短 pattern 拒绝：pat<3 字符（如 "py"、"sh"）必然泛匹配，等于集体自杀；
    #  2) 保护 PID<=1（init/s6-svscan，杀了容器就崩）；
    #  3) 保护同进程组：`bash -c 'a & b'` 里兄弟进程与我在同一 pgid，
    #     杀掉会连带打断正在跑的命令（表现为 exit -1、后续语句不执行）；
    #  4) 默认 SIGTERM（给 DB/日志收尾机会），--hard 才 SIGKILL；
    #  5) --dry-run 只列不杀。
    if len(pat.strip()) < 3:
        print(f"拒绝：pattern 太短（{pat!r}），至少 3 个字符，避免泛匹配误杀")
        return 4
    protect = _self_chain()
    try:
        my_pgid = os.getpgid(0)
    except OSError:
        my_pgid = -1
    targets = []
    for pid, cmd in _iter_procs():
        if pid in protect or pid <= 1:
            continue
        if "safe.py" in cmd or "safe.sh" in cmd:
            continue
        why = _protected(pid, cmd)
        if why:
            continue
        try:
            if my_pgid > 0 and os.getpgid(pid) == my_pgid:
                continue
        except OSError:
            pass
        if pat in cmd:
            targets.append((pid, cmd))
    if not targets:
        print("无匹配进程（已排除自身、祖先、同进程组与 safe.*）")
        return 0
    print(("将结束(dry-run): " if dry else "将结束: ") + " ".join(str(p) for p, _ in targets))
    if dry:
        for pid, cmd in targets:
            print(f"  [dry] {pid}  {cmd[:70]}")
        return 0
    sig = signal.SIGKILL if hard else signal.SIGTERM
    for pid, cmd in targets:
        try:
            os.kill(pid, sig)
            print(f"  {'killed' if hard else 'terminated'} {pid}  {cmd[:60]}")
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
        except OSError:
            # 2026-12-03 实测：fuse 盘读日志偶发 "OSError: [Errno 5] Input/output error"，
            # 原实现直接崩，把「任务在跑」误报成「工具坏了」。重试即可。
            pass
        time.sleep(1)
    print(f"超时 {sec}s")
    return 1


def _exe_of(pid):
    try:
        return os.path.realpath(f"/proc/{pid}/exe")
    except OSError:
        return ""


def _send(pid, hard):
    try:
        os.kill(pid, signal.SIGKILL if hard else signal.SIGTERM)
        return True
    except (ProcessLookupError, PermissionError):
        return False


def do_killpid(pids, hard=False):
    """按记录的 PID 精确结束——社区一致推荐的首选路径。

    依据：HuggingFace KBench 环境文档 PROCESS_MANAGEMENT.md 原文
    "Always manage a background process by its exact recorded PID, never by a name pattern"；
    man pkill 亦说明 -f 会匹配整条命令行，含调用者自身。
    """
    protect = _self_chain()
    n = 0
    for pid in pids:
        if pid in protect or pid <= 1:
            print(f"  跳过 {pid}（自身链或 init）")
            continue
        why = _protected(pid, _cmdline(pid))
        if why:
            print(f"  跳过 {pid}（{why}）")
            continue
        if _send(pid, hard):
            print(f"  {'killed' if hard else 'terminated'} {pid}")
            n += 1
        else:
            print(f"  跳过 {pid}（不存在或无权限）")
    return 0 if n else 1


def do_killexe(prefix, dry=False, hard=False, force=False):
    """按 /proc/<pid>/exe 的 realpath 前缀匹配（华为云事故复盘推荐做法）。

    字符串匹配命令行会把"参数里恰好含该路径"的进程一并命中；
    比对真实可执行文件路径能把误杀面收敛到真正的那个二进制。
    2026-12-03 追加两道闸：系统关键进程名单直接跳过；/usr/bin 等系统目录下的
    通用工具（sleep 就是最典型的）默认只列清单，必须 --force 才真的动手。
    """
    if not prefix or not os.path.isabs(prefix):
        print("要求绝对路径前缀，例如 /opt/app/bin/server")
        return 4
    pre = os.path.realpath(prefix)
    hits = []
    for pid, cmd in _iter_procs():
        exe = _exe_of(pid)
        if not exe or not (exe == pre or exe.startswith(pre + os.sep) or exe.startswith(pre)):
            continue
        why = _protected(pid, cmd, exe)
        if why:
            print(f"  跳过 {pid}  {exe}（{why}）")
            continue
        hits.append((pid, exe, cmd))
    if not hits:
        print(f"无匹配可执行文件：{pre}")
        return 0
    risky = [h for h in hits if h[1].startswith(SYS_EXE_DIRS)]
    if risky and not force and not dry:
        print("命中系统目录下的通用工具，默认不动手（--force 才执行）：")
        for pid, exe, cmd in risky:
            print(f"  待确认 {pid}  {exe}  {cmd[:60]}")
        print("先 --dry-run 核对清单，确认无误再加 --force")
        return 2
    for pid, exe, cmd in hits:
        print(f"  {'[dry] ' if dry else ''}{pid}  {exe}")
        if not dry:
            _send(pid, hard)
    return 0


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 4
    mode = sys.argv[1]
    rest = sys.argv[2:]
    if mode == "ps":
        # 无参 → 列出全部进程（原来直接 sys.argv[2] 会 IndexError，是个真 bug）
        return do_ps(rest[0] if rest else "")
    if mode == "kill":
        if not rest:
            print("用法：safe.py kill <pattern> [--dry-run] [--hard]")
            return 4
        dry = "--dry-run" in rest or "-n" in rest
        hard = "--hard" in rest
        args = [a for a in rest if not a.startswith("-")]
        if not args:
            print("用法：safe.py kill <pattern> [--dry-run] [--hard]")
            return 4
        return do_kill(args[0], dry=dry, hard=hard)
    if mode == "killpid":
        if not rest:
            print("用法：safe.py killpid <pid[,pid...]> [--hard]")
            return 4
        try:
            pids = [int(x) for x in rest[0].replace(",", " ").split()]
        except ValueError:
            print("pid 必须是整数")
            return 4
        return do_killpid(pids, hard="--hard" in rest)
    if mode == "killexe":
        if not rest:
            print("用法：safe.py killexe <绝对路径前缀> [--dry-run] [--hard] [--force]")
            return 4
        return do_killexe(rest[0], dry="--dry-run" in rest or "-n" in rest,
                          hard="--hard" in rest, force="--force" in rest)
    if mode == "tx":
        if len(rest) < 2:
            print("用法：safe.py tx <name> \"<cmd>\" [log]")
            return 4
        return do_tx(rest[0], rest[1], rest[2] if len(rest) > 2 else f"/dev/shm/tx-{rest[0]}.log")
    if mode == "txwait":
        if not rest:
            print("用法：safe.py txwait <name> [sec] [log]")
            return 4
        return do_txwait(rest[0], int(rest[1]) if len(rest) > 1 else 600,
                         rest[2] if len(rest) > 2 else f"/dev/shm/tx-{rest[0]}.log")
    print(f"未知模式 {mode}")
    return 4


if __name__ == "__main__":
    sys.exit(main())
