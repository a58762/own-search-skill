#!/usr/bin/env python3
"""bench_sqlite.py —— 在**本沙箱的 fuse 盘**上实测各 PRAGMA 组合的真实收益。

为什么不照抄社区参数：WAL 依赖共享内存（-shm 文件），fuse 对 mmap 与文件锁的实现
与本地盘不同，某些环境 WAL 反而更慢或直接报 disk I/O error。
所以先在 /sandbox/workspace 上跑一遍，用数字决定，不用默认值。

对照四组：
  A. 默认（journal=DELETE, synchronous=FULL, cache=2MB）
  B. 只加 busy_timeout + cache_size
  C. WAL + synchronous=NORMAL
  D. WAL + NORMAL + cache 64MB + temp_store=MEMORY（社区推荐全量）
每组写 2000 行 3KB BLOB（贴进 chunk_vectors 的真实形态），测总耗时。
"""
import os
import sqlite3
import time

DIR = "/sandbox/workspace/.own-search/_bench"
N = 2000
BLOB = os.urandom(3072)


def run(label, pragmas):
    p = os.path.join(DIR, label + ".db")
    for suf in ("", "-wal", "-shm"):
        try:
            os.remove(p + suf)
        except OSError:
            pass
    c = sqlite3.connect(p)
    t0 = time.time()
    for k, v in pragmas:
        try:
            c.execute(f"PRAGMA {k}={v}")
        except sqlite3.Error as e:
            print(f"  [warn] {k}={v} 失败: {e}")
    c.execute("CREATE TABLE t(id INTEGER PRIMARY KEY, dim INTEGER, vec BLOB)")
    c.commit()
    setup = time.time() - t0
    rows = [(i, 768, BLOB) for i in range(N)]
    t0 = time.time()
    for i in range(0, N, 256):
        c.executemany("INSERT INTO t(id,dim,vec) VALUES(?,?,?)", rows[i:i + 256])
        c.commit()
    el = time.time() - t0
    c.close()
    size = os.path.getsize(p) / 1e6
    try:
        os.remove(p)
        for suf in ("-wal", "-shm"):
            os.remove(p + suf)
    except OSError:
        pass
    return el, setup, size


CASES = [
    ("A_default", []),
    ("B_timeout_cache", [("busy_timeout", 5000), ("cache_size", -64000)]),
    ("C_wal_normal", [("journal_mode", "WAL"), ("synchronous", "NORMAL")]),
    ("D_wal_full", [("journal_mode", "WAL"), ("synchronous", "NORMAL"),
                    ("cache_size", -64000), ("temp_store", "MEMORY"),
                    ("busy_timeout", 5000)]),
]


def main():
    os.makedirs(DIR, exist_ok=True)
    print(f"写入 {N} 行 × 3KB 到 {DIR}（fuse 盘）\n")
    print(f"{'方案':<18}{'写入':>10}{'初始化':>9}{'文件MB':>9}{'相对':>8}")
    print("-" * 56)
    base = None
    for label, pr in CASES:
        try:
            el, setup, size = run(label, pr)
            if base is None:
                base = el
            print(f"{label:<18}{el:>9.2f}s{setup:>8.2f}s{size:>9.1f}{base/el:>7.1f}x")
        except Exception as e:
            print(f"{label:<18}  ERR {type(e).__name__}: {str(e)[:40]}")
    try:
        os.rmdir(DIR)
    except OSError:
        pass


if __name__ == "__main__":
    main()
