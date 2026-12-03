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
    # 2026-12-03：小样本噪声必须显式标出来——30 条时 1 条差异就是 ±0.033，
    # 之前拿 0.733 vs 0.767 当"rerank 退化"其实在噪声内。
    print(f"query {len(queries)} 条（种子 42）  分辨率：1 条 = ±{1/len(queries):.3f}\n", flush=True)

    # 统一走 local_search 的实现，保证与线上一致
    modes = {
        "bm25(doc)":   lambda q: [(r["id"] if "id" in r else None) for r in []],
    }

    def rank_of(gid, order_urls, url2id):
        ids = [url2id.get(u) for u in order_urls]
        return ids.index(gid) + 1 if gid in ids else None

    url2id = dict(c.execute("SELECT url,id FROM docs").fetchall())

    ONLY = os.environ.get("BENCH_ONLY", "")
    # 预加载块向量与映射：原来每条 query 都从 DB 重读 42587 条（5s/q 全耗在这），
    # 测的是检索质量，不该把加载成本算进去。这也让 100 条 query 的评测变得可行。
    import numpy as _np
    _cv = c.execute("SELECT chunk_id, vec, dim FROM chunk_vectors").fetchall()
    _dim = _cv[0][2] if _cv else 768
    _mat = _np.zeros((len(_cv), _dim), dtype="float32")
    _cids = []
    for _i, (_cid, _blob, __) in enumerate(_cv):
        _mat[_i] = _np.frombuffer(_blob, dtype="float32")
        _cids.append(_cid)
    _cid2doc = dict(c.execute("SELECT id, doc_id FROM chunks").fetchall())
    _cid2text = dict(c.execute("SELECT id, text FROM chunks").fetchall())
    _meta = {i: (t, u, s_, ts) for i, t, u, s_, ts in
             c.execute("SELECT id, title, url, source, ts FROM docs").fetchall()}
    _kw = dict(mat=_mat, cids=_cids, cid2doc=_cid2doc, cid2text=_cid2text, meta=_meta)

    def run(label, fn):
        if ONLY and not any(x in label for x in ONLY.split(",")):
            return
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
        print(f"{label:<18}R@1={r1/len(queries):.3f}  R@5={r5/len(queries):.3f}  {el:.0f}ms/q", flush=True)

    run("bm25(doc)", lambda q: L._do_search(c, q, 10))
    run("chunk(语义)", lambda q: L._do_sem_chunk(c, q, 10, **_kw))
    run("chunk+rerank", lambda q: L._apply_rerank(q, L._do_sem_chunk(c, q, 10, **_kw)))
    # 实验：社区做法是 50~200 候选再重排；只给 10 条时 cross-encoder 没有翻盘空间。
    run("chunk+rerank50", lambda q: L._apply_rerank(q, L._do_sem_chunk(c, q, 50, **_kw), topn=50)[:10])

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
