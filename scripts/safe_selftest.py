#!/usr/bin/env python3
"""safe.py 防自杀/防误杀 自测（2026-12-03 建立，修复前后对照用）。

覆盖：
  T1 ps 无参不崩（原 IndexError: list index out of range）
  T2 短 pattern 拒绝（原会泛匹配同归于尽）
  T3 目标进程被杀（正常功能没坏）
  T4 同进程组兄弟受保护（bash -c 'a & safe.py kill a' 不应连带打断 shell）
  T5 调用链自身受保护（pattern 出现在自己的命令行里也不杀自己）
  T6 --dry-run 只列不杀
  T7 inode 归属校验：旧实例退出不删新实例 socket（daemon 侧，见 count_daemon 部分）
"""
import os
import subprocess
import sys
import time

SP = "/sandbox/workspace/skills/own-search/scripts/safe.py"
PY = sys.executable
ok = bad = 0


def chk(name, cond, extra=""):
    global ok, bad
    if cond:
        ok += 1
        print(f"  PASS {name}")
    else:
        bad += 1
        print(f"  FAIL {name} {extra}")


def run(args):
    return subprocess.run([PY, SP] + args, capture_output=True, text=True, timeout=30)


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


# T1 ps 无参
r = run(["ps"])
chk("T1 ps 无参", r.returncode == 0 and ("python" in r.stdout or "无匹配" in r.stdout), r.stderr[-120:])

# T2 短 pattern
r = run(["kill", "py"])
chk("T2 短pattern拒绝", r.returncode == 4 and "太短" in r.stdout, r.stdout[-80:])

# T3 正常击杀（setsid 保证独立进程组，与 safe.py 不同组）
p = subprocess.Popen(["sleep", "731"], start_new_session=True)  # 测试自身修正：命令行 setsid 会 fork，p.pid 不是目标
time.sleep(0.4)
r = run(["kill", "sleep 731"])
time.sleep(0.6)
# 测试自身修正：Popen 未 wait 时子进程是僵尸，os.kill(pid,0) 对僵尸仍返回成功。
# 必须用 poll() 让内核 reap 后再判断。
dead = p.poll() is not None
chk("T3 目标被杀", dead and "terminated" in r.stdout, f"rc={p.poll()} {r.stdout[-80:]}")

# T4 同进程组兄弟保护：每边各起一个独立 shell，内含 sleep 与 safe.py，两者同 pgid
cmd = (f"setsid bash -c 'sleep 732 & {PY} {SP} kill \"sleep 732\" >/tmp/_t4.out 2>&1; "
       f"sleep 0.4; kill -0 $! 2>/dev/null && echo SIBLING_ALIVE >/tmp/_t4.res || echo SIBLING_DEAD >/tmp/_t4.res'")
subprocess.run(cmd, shell=True, timeout=30)
res = open("/tmp/_t4.res").read().strip() if os.path.exists("/tmp/_t4.res") else "NOFILE"
chk("T4 同进程组受保护", res == "SIBLING_ALIVE", res)

# T5 自身链保护：pattern 是本 shell 命令行里出现的唯一串
r = subprocess.run([PY, SP, "kill", "UNIQUE_T5_MARKER"], capture_output=True, text=True, timeout=30)
chk("T5 自身链保护", r.returncode == 0 and "无匹配" in r.stdout, r.stdout[-80:])

# T6 dry-run
p = subprocess.Popen(["sleep", "733"], start_new_session=True)
time.sleep(0.4)
r = run(["kill", "sleep 733", "--dry-run"])
time.sleep(0.3)
chk("T6 dry-run不杀", alive(p.pid) and "dry-run" in r.stdout, f"alive={alive(p.pid)}")
os.kill(p.pid, 9)


# T7 系统目录下的通用工具默认不动（--force 才执行）
r = run(["killexe", "/usr/bin/sleep"])
chk("T7 系统目录需--force", r.returncode == 2 and ("待确认" in r.stdout or "跳过" in r.stdout), r.stdout[-100:])

# T8 非系统目录的正常结束（用 workspace 里的副本，避开系统目录闸门）
_t8 = "/sandbox/workspace/.own-search/_t8bin"
p = subprocess.Popen([_t8, "734"], start_new_session=True)
time.sleep(0.4)
r = run(["killexe", _t8])
time.sleep(0.6)
chk("T8 非系统目录可杀", (p.poll() is not None) and str(p.pid) in r.stdout, f"rc={p.poll()} {r.stdout[-80:]}")

# T9 killpid：PID 1 受保护 + 指定 pid 精确结束
p = subprocess.Popen(["sleep", "735"], start_new_session=True)
time.sleep(0.4)
r1 = run(["killpid", "1"])
r2 = run(["killpid", str(p.pid)])
time.sleep(0.5)
chk("T9 killpid精确杀", ("跳过 1" in r1.stdout) and (p.poll() is not None),
    f"r1={r1.stdout[-40:]} r2={r2.stdout[-40:]}")

print(f"---- {ok} passed / {bad} failed")
sys.exit(0 if bad == 0 else 1)
