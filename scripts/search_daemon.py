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
        if cmd == "hybrid":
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
        raise ValueError(f"unknown cmd {cmd}")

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
