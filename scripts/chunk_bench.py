#!/usr/bin/env python3
"""chunk 级检索评测：与 doc 级同模型对比，验证 chunking 是否真的有用。

方法：
  · query = 文档标题（与 bench_one.py 同口径，可直接比）
  · chunk 级召回 top-k 块 → 按 doc 聚合（取该 doc 的最高块分）
  · 比较 doc 排名里的 R@1 / R@5
公平性：两边都用 MiniLM（384 维），只改「整篇 vs 分块」这一个变量。
"""
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import local_search as L  # noqa: E402
from bench_one import pick_sentence, recall  # noqa: E402

N_QUERY = int(os.environ.get("N_QUERY", "30"))
TOPK = int(os.environ.get("TOPK", "20"))     # 先召回多少块再聚合


def main():
    c0 = L.conn()
    vm = (c0.execute("SELECT model FROM chunk_vectors LIMIT 1").fetchone() or [""])[0] or ""
    if "Gemma" in vm:
        os.environ["QWEN3_EMB_DIR"] = "/sandbox/workspace/models/embeddinggemma300"
        os.environ["QWEN3_EMB_FILE"] = "model_q4.onnx"
        os.environ["QWEN3_POOL"] = "mean"
        os.environ["QWEN3_NOPAD"] = "1"
        QP, DP = "task: search result | query: ", ""
    else:
        os.environ["QWEN3_EMB_DIR"] = "/sandbox/workspace/models/multilingual-minilm"
        os.environ["QWEN3_EMB_FILE"] = "model_optimized.onnx"
        os.environ["QWEN3_POOL"] = "mean"
        os.environ["QWEN3_PAD"] = "right"
        QP, DP = "", ""
    print(f"块向量模型: {vm}")
    import qwen3_emb
    qwen3_emb._sess = None
    qwen3_emb._tok = None

    c = L.conn()
    rows = c.execute("SELECT id,title,body FROM docs WHERE length(body)>400 ORDER BY id").fetchall()
    rng = np.random.RandomState(42)
    idx = rng.choice(len(rows), size=min(N_QUERY, len(rows)), replace=False)
    docs = [rows[i] for i in idx]
    gold = [d[0] for d in docs]
    queries = [pick_sentence(d[2], d[1]) for d in docs]

    # 载入全部块向量
    cv = c.execute("SELECT chunk_id, vec, dim FROM chunk_vectors").fetchall()
    if not cv:
        print("没有块向量，先跑 chunk_embed_fast.py"); return 1
    dim = cv[0][2]
    M = np.zeros((len(cv), dim), dtype="float32")
    cids = []
    for i, (cid, blob, _) in enumerate(cv):
        M[i] = np.frombuffer(blob, dtype="float32")
        cids.append(cid)
    cid2doc = dict(c.execute("SELECT id, doc_id FROM chunks").fetchall())
    doc_order = {d: i for i, d in enumerate(gold)}   # 只看这 N 篇的排名

    print(f"块 {len(cv)} 条 / {dim} 维；query {len(queries)} 条\n")
    norms = np.linalg.norm(M, axis=1) + 1e-9
    results = {}
    for K in (1, 5, 10):
        hit = 0
        for qi, q in enumerate(queries):
            qv = qwen3_emb.embed([QP + q], batch=1)[0]
            qv = qv / (np.linalg.norm(qv) + 1e-9)
            sims = (M @ qv) / norms
            order = np.argsort(-sims)[:TOPK * 10]
            best = {}
            for j in order:
                d = cid2doc.get(cids[int(j)])
                if d is not None and d not in best:
                    best[d] = float(sims[int(j)])
            ranked = [d for d, _ in sorted(best.items(), key=lambda x: -x[1])]
            if gold[qi] in ranked[:K]:
                hit += 1
        results[K] = hit / len(queries)
        print(f"chunk 级 R@{K} = {results[K]:.3f}")
    print("\n对照：MiniLM doc 级 R@1=0.400/R@5=0.433；gemma doc 级 R@1=0.733/R@5=0.833")
    if results.get(1, 0) > 0.4:
        print("→ chunking 有效")
    else:
        print("→ 本语料下 chunking 无优势（文档普遍较短，1-3 块为主）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
