#!/usr/bin/env python3
"""search_daemon.py —— 常驻检索服务，把模型与数据库连接留在内存里。

为什么需要它（实测）：
  · 每次 CLI 调用都要重新加载 197MB 模型 → sem/hybrid 单次 22-27 秒
  · SQLite 在 fuse 盘上每次连接约 0.57 秒
  · 常驻后两者都只付一次，单次查询降到亚秒

协议：UNIX socket，一行一条 JSON 请求 / 一行一条 JSON 响应
  {"cmd":"search|sem|hybrid","q":"...","limit":10}  →  {"ok":true,"rows":[...]}
  {"cmd":"ping"}                                     →  {"ok":true,"pid":N,"model":"..."}

设计取舍：
  · socket 放 /tmp（沙箱重置会清，daemon 也就随之重启，可接受）
  · 单线程顺序处理——检索是毫秒级，并发收益远小于复杂度成本
  · 空闲超时自动退出（默认 1800s），避免长期占内存
"""
import json
import os
import socket
import sys
import threading
import time

SOCK = os.environ.get("OWN_SEARCH_SOCK", "/tmp/own-search.sock")
IDLE_TIMEOUT = int(os.environ.get("OWN_SEARCH_IDLE", "1800"))

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import local_search as L  # noqa: E402


class Server:
    def __init__(self):
        self.model = None
        self.last = time.time()
        self.conn = None
        self.mat = None      # (N, dim) float32 向量矩阵，常驻内存
        self.ids = []        # 行号 → doc_id
        self.meta = {}       # doc_id → (title, url, source, ts)
        self.cmat = None     # chunk 向量矩阵
        self.cids = []
        self.cmodel = None   # chunk 向量对应的编码器（可能是 MiniLM，与主模型不同）
        self.cid2doc = {}
        self.cid2text = {}

    def warm(self):
        """预热：模型 + DB 连接 + 全部向量一次性载入内存。
        不预热的话每次查询都要从 fuse 盘读 917 条 BLOB，实测多花 900ms。"""
        import numpy as np
        self.ensure_model()
        self.conn = L.conn()
        rows = self.conn.execute("SELECT doc_id, vec, dim FROM vectors").fetchall()
        if rows:
            dim = rows[0][2]
            self.mat = np.zeros((len(rows), dim), dtype="float32")
            self.ids = []
            for i, (doc_id, blob, _) in enumerate(rows):
                self.mat[i] = np.frombuffer(blob, dtype="float32")
                self.ids.append(doc_id)
        for doc_id, t, u, s_, ts in self.conn.execute(
                "SELECT id, title, url, source, ts FROM docs").fetchall():
            self.meta[doc_id] = (t, u, s_, ts or "")
        # chunk 向量也常驻（5892 块 × 384 维 ≈ 9MB，内存完全够）
        try:
            cv = self.conn.execute("SELECT chunk_id, vec, dim FROM chunk_vectors").fetchall()
            if cv:
                d2 = cv[0][2]
                self.cmat = np.zeros((len(cv), d2), dtype="float32")
                self.cids = []
                for i, (cid, blob, _) in enumerate(cv):
                    self.cmat[i] = np.frombuffer(blob, dtype="float32")
                    self.cids.append(cid)
                # cid→doc 与 cid→text 也缓存：每次查询重建这两个映射要查 8596 行，约 500ms
                self.cid2doc = dict(self.conn.execute("SELECT id, doc_id FROM chunks").fetchall())
                self.cid2text = dict(self.conn.execute("SELECT id, text FROM chunks").fetchall())
                print(f"[daemon] chunk vectors: {len(self.cids)} "
                      f"(cid2doc cached: {len(self.cid2doc)})", flush=True)
                vm = (self.conn.execute("SELECT model FROM chunk_vectors LIMIT 1").fetchone() or [""])[0] or ""
                if "MiniLM" in vm:
                    import qwen3_emb as qe
                    qe._sess = None; qe._tok = None
                    os.environ["QWEN3_EMB_DIR"] = "/sandbox/workspace/models/multilingual-minilm"
                    os.environ["QWEN3_EMB_FILE"] = "model_optimized.onnx"
                    os.environ["QWEN3_POOL"] = "mean"
                    os.environ["QWEN3_PAD"] = "right"
                    os.environ["QWEN3_NOPAD"] = "0"
                    _ = qe.embed(["预热"], batch=1)      # 触发加载
                    self.cmodel = qe
                    print("[daemon] chunk encoder: MiniLM warmed", flush=True)
                else:
                    # 2026-12-02 修：此前只有 MiniLM 分支，chunk 向量换成 gemma 后
                    # cmodel 恒为 None，导致 chunk / rerank 一律返回空（"块向量为空"的误报）。
                    # 块向量与主模型同源时直接复用主模型，不同源时按 model 字段判定。
                    self.cmodel = self.model
                    print(f"[daemon] chunk encoder: 复用主模型（{vm or '未知'}）", flush=True)
        except Exception as e:
            print(f"[daemon] chunk warm skipped: {e}", flush=True)
        print(f"[daemon] warmed: {len(self.ids)} vectors, {len(self.meta)} docs", flush=True)

    def ensure_model(self):
        if self.model is None:
            self.model = L._model()
        return self.model

    def handle(self, req):
        cmd = req.get("cmd")
        self.last = time.time()
        if cmd == "ping":
            return {"ok": True, "pid": os.getpid(), "model": L.EMB_MODEL_TAG()}
        if cmd == "quit":
            threading.Thread(target=self._shutdown, daemon=True).start()
            return {"ok": True, "bye": True}
        q = (req.get("q") or "").strip()
        limit = int(req.get("limit", 10))
        if not q:
            return {"ok": False, "err": "empty query"}
        try:
            return {"ok": True, "rows": self.run(cmd, q, limit)}
        except Exception as e:
            return {"ok": False, "err": f"{type(e).__name__}: {e}"}

    def _sem_rows(self, q, limit):
        import numpy as np
        m = self.ensure_model()
        qv = np.array(list(m.embed([L._query_prefix() + q]))[0], dtype="float32")
        qv /= (np.linalg.norm(qv) + 1e-9)
        norms = np.linalg.norm(self.mat, axis=1) + 1e-9
        sims = (self.mat @ qv) / norms
        order = np.argsort(-sims)[:limit]
        out = []
        for i in order:
            did = self.ids[int(i)]
            mt = self.meta.get(did)
            if mt:
                out.append({"title": mt[0], "url": mt[1], "source": mt[2], "ts": mt[3],
                            "score": float(sims[int(i)])})
        return out

    def run(self, cmd, q, limit):
        c = self.conn or L.conn()
        if cmd == "search":
            return L._do_search(c, q, limit)
        if cmd == "sem":
            return self._sem_rows(q, limit)
        if cmd in ("sem_chunk", "chunk"):
            return L._do_sem_chunk(c, q, limit, model=self._chunk_model(),
                                   mat=self.cmat, cids=self.cids, meta=self.meta,
                                   cid2doc=self.cid2doc, cid2text=self.cid2text)
        if cmd == "reload":
            self.__init__()
            self.warm()
            return {"ok": True, "reloaded": True}
        if cmd == "hybrid":
            # RRF 融合（Reciprocal Rank Fusion, K=60）：把词面与语义两路排名融合。
            # 踩坑记录：这段代码曾被误插进 _chunk_model() 的 return 之后，
            # 成了永不执行的死代码，导致 hybrid 命令返回空——"未命中"持续了整整一轮排查。
            import numpy as np
            sem = self._sem_rows(q, 30)
            bm = L._do_search(c, q, 30)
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
                    r2 = dict(r)
                    r2["score"] = score.get(r["url"], 0)
                    merged.append(r2)
            merged.sort(key=lambda x: -x["score"])
            return merged[:limit]

    def _chunk_model(self):
        """返回一个只做 query 编码的轻量包装，避免 _do_sem_chunk 内部重复重置 session"""
        if self.cmodel is None:
            return None
        qe = self.cmodel

        class _W:
            def embed(self, texts, batch_size=None):
                import numpy as np
                # 不同后端签名不一致：qwen3_emb 接受 batch=，_GemmaWrapper 不接受。
                # 2026-12-02 实测踩过：直接传 batch= 会抛 TypeError，chunk 全空。
                try:
                    return iter([np.array(v) for v in qe.embed(list(texts), batch=1)])
                except TypeError:
                    return iter([np.array(v) for v in qe.embed(list(texts))])
        return _W()

    def _shutdown(self):
        time.sleep(0.2)
        try:
            os.unlink(SOCK)
        except OSError:
            pass
        os._exit(0)

    def serve(self):
        try:
            os.unlink(SOCK)
        except OSError:
            pass
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(SOCK)
        srv.listen(16)
        os.chmod(SOCK, 0o600)
        print(f"[daemon] listening {SOCK} pid={os.getpid()}", flush=True)
        try:
            self.warm()
        except Exception as e:
            print(f"[daemon] warm failed: {e}", flush=True)

        def idle_watch():
            while True:
                time.sleep(60)
                if time.time() - self.last > IDLE_TIMEOUT:
                    print("[daemon] idle timeout, exiting", flush=True)
                    self._shutdown()
        threading.Thread(target=idle_watch, daemon=True).start()

        while True:
            conn, _ = srv.accept()
            try:
                data = b""
                while not data.endswith(b"\n"):
                    chunk = conn.recv(65536)
                    if not chunk:
                        break
                    data += chunk
                if not data.strip():
                    continue
                resp = self.handle(json.loads(data.decode()))
                conn.sendall((json.dumps(resp, ensure_ascii=False) + "\n").encode())
            except Exception as e:
                try:
                    conn.sendall((json.dumps({"ok": False, "err": str(e)[:200]}) + "\n").encode())
                except Exception:
                    pass
            finally:
                conn.close()


if __name__ == "__main__":
    Server().serve()
