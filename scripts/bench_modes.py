#!/usr/bin/env python3
"""bench_modes.py —— 在**同一批 query** 上比较四种实际检索模式的 R@1/R@5。

为什么需要它：chunk_bench 只测「纯块语义」，但用户实际用的是 hybrid（默认）或 chunk+rerank。
如果 hybrid/rerank 能把 R@1 拉回 0.85+，那 0.767 就不是问题，只是"单一模式"的固有水平。

口径与 chunk_bench 一致：query 取标题，doc 不含标题，随机种子 42，避免评测泄漏。
"""
import os
import sys
import time

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import local_search as L  # noqa: E402
from bench_one import pick_sentence, recall  # noqa: E402

N_QUERY = int(os.environ.get("N_QUERY", "30"))


def main():
    c = L.conn()
    rows = c.execute("SELECT id,title,body FROM docs WHERE length(body)>400 ORDER BY id").fetchall()
    rng = np.random.RandomState(42)
    idx = rng.choice(len(rows), size=min(N_QUERY, len(rows)), replace=False)
    docs = [rows[i] for i in idx]
    gold = [d[0] for d in docs]
    queries = [pick_sentence(d[2], d[1]) for d in docs]
    print(f"query {len(queries)} 条（种子 42，与 chunk_bench 同口径）\n")

    # 统一走 local_search 的实现，保证与线上一致
    modes = {
        "bm25(doc)":   lambda q: [(r["id"] if "id" in r else None) for r in []],
    }

    def rank_of(gid, order_urls, url2id):
        ids = [url2id.get(u) for u in order_urls]
        return ids.index(gid) + 1 if gid in ids else None

    url2id = dict(c.execute("SELECT url,id FROM docs").fetchall())

    def run(label, fn):
        t0 = time.time()
        r1 = r5 = 0
        for qi, q in enumerate(queries):
            try:
                res = fn(q)
            except Exception as e:
                print(f"  [{label}] q{qi} 异常 {type(e).__name__}: {str(e)[:50]}")
                continue
            urls = [r.get("url") for r in res]
            ids = [url2id.get(u) for u in urls]
            if gold[qi] in ids[:1]:
                r1 += 1
            if gold[qi] in ids[:5]:
                r5 += 1
        el = (time.time() - t0) / max(1, len(queries)) * 1000
        print(f"{label:<18}R@1={r1/len(queries):.3f}  R@5={r5/len(queries):.3f}  {el:.0f}ms/q")

    run("bm25(doc)", lambda q: L._do_search(c, q, 10))
    run("chunk(语义)", lambda q: L._do_sem_chunk(c, q, 10))
    run("chunk+rerank", lambda q: L._apply_rerank(q, L._do_sem_chunk(c, q, 10)))

    def _hybrid(q):
        bm = L._do_search(c, q, 30)
        sem = L._do_sem_chunk(c, q, 30)
        K = 60
        score = {}
        for rank, r in enumerate(bm):
            score[r["url"]] = score.get(r["url"], 0) + 1.0 / (K + rank + 1)
        for rank, r in enumerate(sem):
            score[r["url"]] = score.get(r["url"], 0) + 1.0 / (K + rank + 1)
        seen, merged = set(), []
        for group in (bm, sem):
            for r in group:
                if r["url"] in seen:
                    continue
                seen.add(r["url"])
                merged.append(dict(r, score=score.get(r["url"], 0)))
        merged.sort(key=lambda x: -x["score"])
        return merged[:10]

    run("hybrid(RRF)", _hybrid)
    return 0


if __name__ == "__main__":
    sys.exit(main())
