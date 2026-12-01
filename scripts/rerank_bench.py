#!/usr/bin/env python3
"""rerank 评测：chunk 召回 top-K → bge-reranker 重排 → 看 R@1 提升多少、代价多大。

为什么值得单独测：社区反复说 cross-encoder 能提 precision@1，但它要逐对推理，
一个 query 重排 20 条就是 20 次前向。本脚本同时给出质量与延迟两组数字，
好判断到底值不值。
"""
import os
import sys
import time

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import local_search as L  # noqa: E402
from bench_one import pick_sentence  # noqa: E402

RD = "/sandbox/workspace/models/bge-reranker"
N_QUERY = int(os.environ.get("N_QUERY", "30"))
TOPK = int(os.environ.get("TOPK", "20"))


class Reranker:
    def __init__(self):
        import onnxruntime as ort
        from tokenizers import Tokenizer
        self.tok = Tokenizer.from_file(os.path.join(RD, "tokenizer.json"))
        self.tok.enable_truncation(max_length=512)
        self.tok.enable_padding(direction="right", pad_id=1, pad_token="<pad>")
        so = ort.SessionOptions()
        so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        self.sess = ort.InferenceSession(os.path.join(RD, "onnx", "model_quantized.onnx"),
                                         sess_options=so, providers=["CPUExecutionProvider"])

    def score(self, query, passages):
        if not passages:
            return []
        pairs = [[query, p] for p in passages]
        enc = self.tok.encode_batch(pairs)
        n = len(enc)
        Ln = max(len(e.ids) for e in enc)
        ids = np.zeros((n, Ln), dtype=np.int64)
        mask = np.zeros((n, Ln), dtype=np.int64)
        for i, e in enumerate(enc):
            k = len(e.ids)
            ids[i, :k] = e.ids
            mask[i, :k] = 1
        logits = self.sess.run(None, {"input_ids": ids, "attention_mask": mask})[0].flatten()
        return list(1.0 / (1.0 + np.exp(-logits)))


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
    rows = c.execute("SELECT id,title,body FROM docs WHERE length(body)>400 ORDER BY id").fetchall()
    rng = np.random.RandomState(42)
    idx = rng.choice(len(rows), size=min(N_QUERY, len(rows)), replace=False)
    docs = [rows[i] for i in idx]
    gold = [d[0] for d in docs]
    queries = [pick_sentence(d[2], d[1]) for d in docs]

    cv = c.execute("SELECT chunk_id, vec, dim FROM chunk_vectors").fetchall()
    dim = cv[0][2]
    M = np.zeros((len(cv), dim), dtype="float32")
    cids = []
    for i, (cid, blob, _) in enumerate(cv):
        M[i] = np.frombuffer(blob, dtype="float32")
        cids.append(cid)
    cid2doc = dict(c.execute("SELECT id, doc_id FROM chunks").fetchall())
    cid2text = dict(c.execute("SELECT id, text FROM chunks").fetchall())
    norms = np.linalg.norm(M, axis=1) + 1e-9

    rr = Reranker()
    print(f"块 {len(cv)} / query {len(queries)}，重排 top-{TOPK}\n")

    def run(use_rerank, K):
        hit = 0
        t0 = time.time()
        for qi, q in enumerate(queries):
            qv = qwen3_emb.embed([q], batch=1)[0]
            qv = qv / (np.linalg.norm(qv) + 1e-9)
            sims = (M @ qv) / norms
            order = np.argsort(-sims)[:TOPK]
            # 按 doc 去重（保留该 doc 最高分块），得到候选文档
            cand, seen = [], set()
            for j in order:
                d = cid2doc.get(cids[int(j)])
                if d is None or d in seen:
                    continue
                seen.add(d)
                cand.append((d, cids[int(j)]))
            if use_rerank and cand:
                passages = [cid2text.get(cid, "") for _, cid in cand]
                sc = rr.score(q, passages)
                cand = [cand[i] for i in np.argsort(-np.array(sc))]
            ranked = [d for d, _ in cand]
            if gold[qi] in ranked[:K]:
                hit += 1
        el = time.time() - t0
        return hit / len(queries), el / len(queries) * 1000

    for label, flag in (("无重排", False), ("+bge-reranker", True)):
        r1, ms = run(flag, 1)
        r5, _ = run(flag, 5)
        print(f"{label:<16} R@1={r1:.3f}  R@5={r5:.3f}  {ms:.0f}ms/query")
    return 0


if __name__ == "__main__":
    sys.exit(main())
