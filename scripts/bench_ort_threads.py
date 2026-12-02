#!/usr/bin/env python3
"""bench_ort_threads.py —— ONNX Runtime 线程参数在本沙箱的真实收益。

社区说（Manticore 官方博客 onnx-embeddings-speedup、cloudai.pt）：
  - intra_op_num_threads 默认 0 = 每物理核一线程
  - ORT 的 intra-op 线程池**默认 spinning**，小批量高并发时白烧 CPU
  - 对比四组：默认 / 固定 3 / 固定 3 + 关 spinning / 固定 2 + 关 spinning

注意：本机只有 3 核，关 spinning 的收益取决于批大小与调用间隔，必须实测。
"""
import os
import sys
import time

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
GEMMA_DIR = os.environ.get("PUA_GEMMA_DIR", "/sandbox/workspace/models/embeddinggemma300")
MODEL = os.path.join(GEMMA_DIR, "onnx", "model_q4.onnx")
TOK = os.path.join(GEMMA_DIR, "tokenizer.json")

TEXTS = [
    "Rust async runtime comparison tokio vs async-std performance benchmark",
    "Samsung begins mass production of HBM4 memory for AI accelerators",
    "欧盟人工智能法案对开源模型的影响分析",
    "Kubernetes operator pattern for stateful database pods",
    "Сравнение производительности SQLite и PostgreSQL для встраиваемых систем",
    "SQLite WAL モードによる書き込み性能の改善手法",
    "Die Auswirkungen von Quantisierung auf Embedding-Modelle",
    "Postgres 17 incremental backup improvements explained",
] * 4


def build(threads, spin):
    import onnxruntime as ort
    from tokenizers import Tokenizer
    so = ort.SessionOptions()
    so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    so.intra_op_num_threads = threads
    so.inter_op_num_threads = 1
    if not spin:
        so.add_session_config_entry("session.intra_op.allow_spinning", "0")
    sess = ort.InferenceSession(MODEL, sess_options=so, providers=["CPUExecutionProvider"])
    tok = Tokenizer.from_file(TOK)
    tok.enable_truncation(max_length=512)
    tok.enable_padding(pad_id=0, pad_token="<pad>", length=128)
    return sess, tok


def encode(sess, tok, texts, batch=8):
    out = []
    for i in range(0, len(texts), batch):
        enc = tok.encode_batch(texts[i:i + batch])
        ids = np.array([e.ids for e in enc], dtype=np.int64)
        mask = np.array([e.attention_mask for e in enc], dtype=np.int64)
        feed = {"input_ids": ids, "attention_mask": mask}
        names = [x.name for x in sess.get_inputs()]
        if "token_type_ids" in names:
            feed["token_type_ids"] = np.zeros_like(ids)
        h = sess.run(None, feed)[0]
        m = mask[..., None].astype(np.float32)
        pooled = (h * m).sum(1) / np.clip(m.sum(1), 1e-9, None)
        pooled /= np.clip(np.linalg.norm(pooled, axis=1, keepdims=True), 1e-9, None)
        out.append(pooled)
    return np.vstack(out)


def main():
    if not os.path.isfile(MODEL):
        print("模型不存在:", MODEL)
        return 1
    cases = [("默认(intra=0,spin)", 0, True), ("intra=3,spin", 3, True),
             ("intra=3,nospin", 3, False), ("intra=2,nospin", 2, False)]
    print(f"{len(TEXTS)} 条文本 / batch=8 / 3 核\n")
    print(f"{'配置':<20}{'耗时':>9}{'条/秒':>9}{'相对':>8}")
    print("-" * 48)
    base = None
    ref = None
    for label, th, spin in cases:
        sess, tok = build(th, spin)
        encode(sess, tok, TEXTS[:8])          # 预热
        t0 = time.time()
        v = encode(sess, tok, TEXTS)
        el = time.time() - t0
        if base is None:
            base, ref = el, v
        # 数值一致性：与默认配置的余弦相似度（确认调参没有改变结果）
        sim = float((v * ref).sum(1).mean())
        print(f"{label:<20}{el:>8.2f}s{len(TEXTS)/el:>9.1f}{base/el:>7.2f}x  cos={sim:.5f}")


if __name__ == "__main__":
    sys.exit(main() or 0)
