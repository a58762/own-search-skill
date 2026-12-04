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
# 单请求上限 1MB：实测 10MB 查询会把 4GB 容器打 OOM（dmesg 有 anon-rss 3.5GB 记录）
MAX_REQ_BYTES = int(os.environ.get("OWN_SEARCH_MAX_REQ", str(1 << 20)))

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import local_search as L  # noqa: E402


def _close_inherited_locks():
    """关闭从父进程继承来的锁文件 fd（本轮实测的真凶之一）。

    2026-12-03 实证：boot.sh 用 flock 持有 .pua/u-0/.reconcile.lock，
    bash 启动子进程时不关低号 fd，daemon 就把这把锁继承走了。
    长活子进程 = 锁永久被占 —— 之后每次 boot.sh 对账都在 flock 处静默退出，
    输出全 noop 看似正常，实际什么也没做（pid 490 的 fd 9 就指向该锁）。
    """
    try:
        for name in os.listdir("/proc/self/fd"):
            try:
                fd = int(name)
            except ValueError:
                continue
            if fd <= 2:
                continue
            try:
                tgt = os.readlink(f"/proc/self/fd/{name}")
            except OSError:
                continue
            if tgt.endswith(".lock") or "/.pua/" in tgt or ".reconcile" in tgt:
                try:
                    os.close(fd)
                    print(f"[daemon] closed inherited fd {fd} -> {tgt}", flush=True)
                except OSError:
                    pass
    except OSError:
        pass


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
        # 2026-12-03 修：warm 可能耗时 10s~数分钟（fuse 盘冷缓存时实测 3 分钟）。
        # 此前 warm 同步跑在 accept 之前，监听已开却无人 accept：
        # 客户端 connect 成功 → recv 超时（假死）；daemon_up.sh 10s 探测必判失败
        # → 反复拉起新实例、互相 unlink socket，日志里堆出 pid 324/566/550/482…
        # 现在 warm 进后台线程，主循环立刻 accept；查询类命令等 ready 事件。
        self.ready = threading.Event()       # doc 级（search/sem/hybrid）可用
        self.chunk_ready = threading.Event()  # 块级（chunk/rerank）可用，比 ready 晚约 9s
        self._sock_id = None  # (st_dev, st_ino)：退出时校验，防止删掉新实例的 socket

    def warm(self):
        """预热：模型 + DB 连接 + 全部向量一次性载入内存。
        不预热的话每次查询都要从 fuse 盘读 917 条 BLOB，实测多花 900ms。"""
        import numpy as np
        _t0 = time.time()
        self.ensure_model()
        print(f"[warm] model ready {time.time()-_t0:.1f}s", flush=True)
        # 2026-12-03 实测：warm 完成后第一次 hybrid/sem 查询要 5999ms（onnx 图首次执行），
        # 之后稳定在 184~250ms。把这笔成本放进暖机线程，用户的第一条查询就不用等。
        try:
            list(self.model.embed([L._query_prefix() + "warmup"]))
        except Exception as e:
            print(f"[daemon] warmup encode skipped: {e}", flush=True)
        self.conn = L.conn()
        _t1 = time.time()
        rows = self.conn.execute("SELECT doc_id, vec, dim FROM vectors").fetchall()
        print(f"[warm] doc vectors {len(rows)} {time.time()-_t1:.1f}s", flush=True)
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
        # 2026-12-03 分层就绪：doc 级此时已可用（实测 0.5s），块向量还要再读 8.8s。
        # 让普通搜索先服务，chunk 查询自己等 chunk_ready。
        self.ready.set()
        # chunk 向量也常驻（5892 块 × 384 维 ≈ 9MB，内存完全够）
        try:
            _t2 = time.time()
            cv = self.conn.execute("SELECT chunk_id, vec, dim FROM chunk_vectors").fetchall()
            print(f"[warm] chunk vectors {len(cv)} {time.time()-_t2:.1f}s", flush=True)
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
        self.chunk_ready.set()

    def ensure_model(self):
        if self.model is None:
            self.model = L._model()
        return self.model

    def handle(self, req):
        cmd = req.get("cmd")
        self.last = time.time()
        if cmd == "ping":
            return {"ok": True, "pid": os.getpid(), "model": L.EMB_MODEL_TAG(),
                    "ready": self.ready.is_set(),
                    "chunk_ready": self.chunk_ready.is_set()}
        if cmd == "quit":
            threading.Thread(target=self._shutdown, daemon=True).start()
            return {"ok": True, "bye": True}
        if cmd == "reload":
            # 2026-12-03 修：reload 原先写在 run() 里，而 handle() 在分发到 run() 之前
            # 就因 q 为空返回 "empty query" —— 这条命令从来没有生效过。
            # 另外 __init__ 会清空 _sock_id，重载后退出就分不清 socket 归属，先存后还。
            _sid = self._sock_id
            self.__init__()
            self._sock_id = _sid
            threading.Thread(target=self._warm_bg, daemon=True).start()
            self.ready.wait(timeout=180)
            return {"ok": True, "reloaded": True, "ready": self.ready.is_set()}
        q = (req.get("q") or "").strip()
        # 2026-12-03 对抗测试（adversarial_test.py）实测三件事，全在这里兜住：
        #  1) 10MB 查询 → FTS5 对超长短语展开导致 anon-rss 3.6GB，触发全局 OOM，
        #     dmesg 明确记录 "Killed process python3 ... anon-rss:3589312kB"；
        #  2) limit=-1 在 SQLite 里是"无上限"，会一次吐回全库；
        #  3) limit 传 "abc" 会 ValueError。
        if len(q) > 2000:
            return {"ok": False, "err": f"query too long: {len(q)} > 2000"}
        if not q:
            return {"ok": False, "err": "empty query"}
        try:
            limit = int(req.get("limit", 10))
        except (TypeError, ValueError):
            limit = 10
        limit = max(1, min(limit, 100))
        # 暖机中收到查询：等就绪，而不是返回空结果（空结果会被当成"库里没有"）
        wait_ev = self.chunk_ready if cmd in ("sem_chunk", "chunk") else self.ready
        if not wait_ev.wait(timeout=float(os.environ.get("OWN_SEARCH_WARM_WAIT", "120"))):
            return {"ok": False, "err": "warming"}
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
        # 2026-12-04 修回归：分层 ready 让 handle 可能在 warm 还没结束时就进来，
        # 此时 self.conn 是 warm 线程建的 → 跨线程抛 ProgrammingError。
        # 按线程 id 校验：线程变了就重建（handle 全在唯一的 worker 线程，只建一次）。
        _tid = threading.get_ident()
        if self.conn is None or getattr(self, "_conn_tid", None) != _tid:
            self.conn = L.conn()
            self._conn_tid = _tid
        c = self.conn
        if cmd == "search":
            return L._do_search(c, q, limit)
        if cmd == "sem":
            return self._sem_rows(q, limit)
        if cmd in ("sem_chunk", "chunk"):
            return L._do_sem_chunk(c, q, limit, model=self._chunk_model(),
                                   mat=self.cmat, cids=self.cids, meta=self.meta,
                                   cid2doc=self.cid2doc, cid2text=self.cid2text)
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
        # 2026-12-03 修「自裁」隐蔽形态：旧实例退出时无条件 unlink(SOCK)，
        # 若此刻新实例已 bind 同一路径，就把新实例的入口删了 —— 新实例成孤儿，
        # 客户端全部连不上，表现为"刚重启就挂"。按 inode 校验归属再删。
        try:
            st = os.stat(SOCK)
            mine = self._sock_id
            if mine and (st.st_dev, st.st_ino) != mine:
                print("[daemon] socket 已属于新实例，保留不删", flush=True)
            else:
                os.unlink(SOCK)
        except OSError:
            pass
        os._exit(0)

    def _warm_bg(self):
        """后台暖机。异常也必须 set ready，否则查询会永久阻塞。
        注意：warm 在子线程里建的 sqlite 连接不能给主线程用
        （sqlite3 默认 check_same_thread=True，实测 2026-12-03 直接抛 ProgrammingError）。
        所以暖机结束就把连接关掉置 None，由主线程按需重建并缓存。"""
        try:
            self.warm()
        except Exception as e:
            print(f"[daemon] warm failed: {e}", flush=True)
        finally:
            # 不在这里 close：分层 ready 后 handle 可能已重建了自己的连接，
            # close 会误关别人的。只置 None，warm 线程的连接交给 GC/进程退出释放。
            self.conn = None
            self.ready.set()
            self.chunk_ready.set()

    def serve(self):
        _close_inherited_locks()
        # 启动侧加固（2026-12-03，依据见 CHANGELOG v1.19 的社区核对）：
        #  a) 路径存在但不是 socket → 拒绝覆盖。unlink 一个普通文件是不可逆损失。
        #  b) 已有活实例在监听 → 本实例直接退出，绝不 unlink 别人的 socket
        #     （SO q/77338565：Unix 没有原子 safe-unlink；gavv.net / Tarantool 都栽在这）。
        #  flock 单飞在 daemon_up.sh 里，这里是第二道锁，防直接 exec 本脚本的情况。
        try:
            import stat as _stat
            if os.path.exists(SOCK) and not _stat.S_ISSOCK(os.stat(SOCK).st_mode):
                print(f"[daemon] {SOCK} 存在且不是 socket，拒绝覆盖", flush=True)
                sys.exit(1)
        except OSError:
            pass
        try:
            _p = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            _p.settimeout(1)
            _p.connect(SOCK)
            _p.close()
            print("[daemon] 已有实例在监听，本实例退出（保留对方 socket）", flush=True)
            sys.exit(0)
        except OSError:
            pass
        try:
            os.unlink(SOCK)
        except OSError:
            pass
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(SOCK)
        srv.listen(128)  # 原来是 16：对抗测试里 20 个并发就溢出，2 个连接被拒
        os.chmod(SOCK, 0o600)
        try:
            _st = os.stat(SOCK)
            self._sock_id = (_st.st_dev, _st.st_ino)
        except OSError:
            self._sock_id = None
        print(f"[daemon] listening {SOCK} pid={os.getpid()}", flush=True)
        threading.Thread(target=self._warm_bg, daemon=True).start()

        def idle_watch():
            while True:
                time.sleep(60)
                if time.time() - self.last > IDLE_TIMEOUT:
                    print("[daemon] idle timeout, exiting", flush=True)
                    self._shutdown()
        threading.Thread(target=idle_watch, daemon=True).start()

        # 2026-12-03 读写分离（对抗测试 A1 换来）：
        #   旧：单线程串行 accept+recv+handle。一个半开连接（连上不发数据）
        #       就能把整个服务锁死；仅把 recv 超时设 30s 也只是让所有人陪它等 30s。
        #   新：每个连接一个读线程；真正的 handle 交给唯一 worker 串行执行。
        #       串行是必须的 —— sqlite 连接绑定创建它的线程，不能跨线程用。
        import queue
        jobs = queue.Queue(maxsize=128)
        # 2026-12-03：每连接一线程必须配上上限——否则 1 万个半包连接=1 万个线程，
        # 内存/调度直接爆掉（比原来的单线程锁死更糟）。128 与 listen backlog 一致。
        slots = threading.BoundedSemaphore(256)

        def _worker():
            while True:
                conn, data = jobs.get()
                try:
                    resp = self.handle(json.loads(data.decode()))
                    conn.sendall((json.dumps(resp, ensure_ascii=False) + "\n").encode())
                except Exception as e:
                    try:
                        conn.sendall((json.dumps({"ok": False, "err": str(e)[:200]}) + "\n").encode())
                    except Exception:
                        pass
                finally:
                    try:
                        conn.close()
                    except Exception:
                        pass

        threading.Thread(target=_worker, daemon=True).start()

        def _read(conn):
            try:
                # 10s 足够本地 unix socket 发完任何请求；半开连接最多占槽 10s 就回收
                conn.settimeout(10)
                data = b""
                while not data.endswith(b"\n"):
                    chunk = conn.recv(65536)
                    if not chunk:
                        break
                    data += chunk
                    if len(data) > MAX_REQ_BYTES:
                        conn.sendall(b'{"ok": false, "err": "request too large"}\n')
                        conn.close()
                        return
                if not data.strip():
                    conn.close()
                    return
                jobs.put((conn, data))
            except Exception:
                try:
                    conn.close()
                except Exception:
                    pass
            finally:
                slots.release()

        while True:
            conn, _ = srv.accept()
            if not slots.acquire(blocking=False):
                # 并发读线程已满：直接关掉新连接，保住服务本体
                try:
                    conn.close()
                except Exception:
                    pass
                continue
            threading.Thread(target=_read, args=(conn,), daemon=True).start()


if __name__ == "__main__":
    Server().serve()
