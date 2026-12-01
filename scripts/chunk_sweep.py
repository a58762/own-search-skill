#!/usr/bin/env python3
"""块大小扫描：在同一批文档上试 300/450/600/800 四档，看哪档 R@1 最高。

为什么值得扫：450 是社区通用推荐值（Firecrawl 500 token 块配 50-100 重叠），
但我们的语料是多语种新闻/博客，长度分布与英文技术文档不同，最优值可能偏移。

公平性：所有档位用同一个模型（MiniLM，快）、同一批 query、同一套聚合逻辑。
"""
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import local_search as L  # noqa: E402
from bench_one import pick_sentence  # noqa: E402

N_DOC = int(os.environ.get("N_DOC", "150"))
N_QUERY = int(os.environ.get("N_QUERY", "30"))
SIZES = [int(x) for x in os.environ.get("SIZES", "300,450,600,800").split(",")]
OVERLAP_RATIO = 0.2


def main():
    os.environ["QWEN3_EMB_DIR"] = "/sandbox/workspace/models/multilingual-minilm"
    os.environ["QWEN3_EMB_FILE"] = "model_optimized.onnx"
    os.environ["QWEN3_POOL"] = "mean"
    os.environ["QWEN3_PAD"] = "right"
    os.environ["QWEN3_NOPAD"] = "0"
    import qwen3_emb
    qwen3_emb._sess = None
    qwen3_emb._tok = None

    c = L.conn()
    rows = c.execute("SELECT id,title,body FROM docs WHERE length(body)>400 ORDER BY id LIMIT ?",
                     (N_DOC,)).fetchall()
    rng = np.random.RandomState(42)
    idx = rng.choice(len(rows), size=min(N_QUERY, len(rows)), replace=False)
    docs = [rows[i] for i in idx]
    gold = [d[0] for d in docs]
    queries = [pick_sentence(d[2], d[1]) for d in docs]
    gold_pos = {g: i for i, g in enumerate(gold)}

    print(f"语料 {len(rows)} 篇 / query {len(queries)} 条，overlap=20%\n")
    print(f"{'size':>6} {'块数':>6} {'块/篇':>6} {'R@1':>7} {'R@5':>7} {'R@10':>7}")
    print("-" * 46)
    best = None
    for size in SIZES:
        ov = int(size * OVERLAP_RATIO)
        # 切分
        chunks, owner = [], []
        for d in rows:
            pieces = L.split_chunks(((d[1] or "") + "\n\n" + (d[2] or "")), size=size, overlap=ov)
            for p in pieces:
                chunks.append(p)
                owner.append(d[0])
        V = qwen3_emb.embed(chunks, batch=32)
        V = np.array(V, dtype="float32")
        V /= (np.linalg.norm(V, axis=1, keepdims=True) + 1e-9)
        norms = np.linalg.norm(V, axis=1) + 1e-9

        res = {}
        for K in (1, 5, 10):
            hit = 0
            for qi, q in enumerate(queries):
                qv = np.array(qwen3_emb.embed([q], batch=1)[0], dtype="float32")
                qv /= (np.linalg.norm(qv) + 1e-9)
                sims = (V @ qv) / norms
                order = np.argsort(-sims)[:300]
                best_doc, seen = [], set()
                for j in order:
                    d = owner[int(j)]
                    if d in seen:
                        continue
                    seen.add(d)
                    best_doc.append(d)
                    if len(best_doc) >= K:
                        break
                if gold[qi] in best_doc:
                    hit += 1
            res[K] = hit / len(queries)
        print(f"{size:>6} {len(chunks):>6} {len(chunks)/len(rows):>6.1f} "
              f"{res[1]:>7.3f} {res[5]:>7.3f} {res[10]:>7.3f}")
        if best is None or res[1] > best[1]:
            best = (res[1], size)
    print(f"\n最优 size={best[1]}（R@1={best[0]:.3f}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
