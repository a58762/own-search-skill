#!/usr/bin/env python3
"""用本地 MiniLM ONNX 给 chunks 快速生成向量（384 维，~10ms/块），用于验证 chunking 是否值得。

为什么单独写：现役 gemma 逐条推理 2s/块，5892 块要 3.3 小时，无法快速验证思路。
公平对比的正确做法是「同模型比 doc 级 vs chunk 级」——MiniLM 的 doc 级基线是 R@1=0.400。
"""
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import local_search as L  # noqa: E402

D = "/sandbox/workspace/models/multilingual-minilm"
F = "model_optimized.onnx"


def main():
    os.environ["QWEN3_EMB_DIR"] = D
    os.environ["QWEN3_EMB_FILE"] = F
    os.environ["QWEN3_POOL"] = "mean"
    os.environ["QWEN3_PAD"] = "right"
    os.environ.pop("QWEN3_NOPAD", None)
    import qwen3_emb
    qwen3_emb._sess = None
    qwen3_emb._tok = None

    c = L.conn()
    todo = c.execute("""SELECT k.id, k.text FROM chunks k
                        WHERE NOT EXISTS (SELECT 1 FROM chunk_vectors v WHERE v.chunk_id=k.id)""").fetchall()
    if not todo:
        print("所有块已有向量")
        return 0
    print(f"待处理 {len(todo)} 块", flush=True)
    B = 32
    ok = fail = 0
    import time
    t0 = time.time()
    for i in range(0, len(todo), B):
        part = todo[i:i + B]
        try:
            vecs = qwen3_emb.embed([t for _, t in part], batch=B)
        except Exception as e:
            print(f"  批失败 {type(e).__name__}: {str(e)[:80]}", flush=True)
            vecs = []
            for _, t in part:
                try:
                    vecs.append(qwen3_emb.embed([t], batch=1)[0])
                except Exception:
                    vecs.append(None)
        for (cid, _), v in zip(part, vecs):
            if v is None:
                fail += 1
                continue
            a = np.array(v, dtype="float32")
            c.execute("INSERT OR REPLACE INTO chunk_vectors(chunk_id,dim,vec,model) VALUES(?,?,?,?)",
                      (cid, len(a), a.tobytes(), "MiniLM-multilingual(384d,验证用)"))
            ok += 1
        c.commit()
        if i % (B * 20) == 0:
            el = time.time() - t0
            print(f"  {i + len(part)}/{len(todo)}  {el:.0f}s", flush=True)
    el = time.time() - t0
    print(f"完成 {ok} 条（失败 {fail}），{el:.0f}s")
    return 0 if not fail else 1


if __name__ == "__main__":
    sys.exit(main())
