#!/usr/bin/env python3
"""jobd.py —— 把 mcp-background-job 的 JobManager 做成常驻服务（不经过 MCP 协议）。

为什么这么做（2026-12-03）：
  · 平台不支持 MCP（tool_search 查 0 个），所以 MCP server 无法被平台加载。
  · 但 MCP 只是**协议**。真正干活的是 mcp-background-job 里的 JobManager 类，
    它就是个普通 Python 类：execute_command / get_job_status / tail_job_output / kill_job。
  · 直接复用这个类，用 Unix socket 暴露成极简服务 → 不需要 MCP 宿主，也不需要平台支持。

实测对比：
  · tmux new-session -d        主命令 15ms 返回
  · JobManager.execute_command  主命令  3ms 返回，且返回结构化 job_id
  · 额外好处：状态是枚举（running/completed/failed/killed），不用 grep 文本

协议（每行一个 JSON）：
  {"cmd":"run","command":"sleep 10; echo hi"}  → {"ok":true,"job_id":"..."}
  {"cmd":"status","job_id":"..."}              → {"ok":true,"status":"running"}
  {"cmd":"tail","job_id":"...","lines":20}     → {"ok":true,"stdout":"...","stderr":"..."}
  {"cmd":"kill","job_id":"..."}                → {"ok":true}
  {"cmd":"list"}                               → {"ok":true,"jobs":[...]}
  {"cmd":"ping"}                               → {"ok":true}
"""
import asyncio
import json
import os
import sys
import time

SOCK = os.environ.get("JOBD_SOCK", "/tmp/jobd.sock")
# JobManager 来自克隆的源码；打包时会把 src 复制到技能目录
sys.path.insert(0, "/sandbox/workspace/.third_party/mcp_background_job/src")


async def handle(jm, req):
    cmd = req.get("cmd")
    if cmd == "ping":
        return {"ok": True, "pid": os.getpid()}
    if cmd == "run":
        # 实测踩坑：JobManager.execute_command 用 subprocess 的 list 模式（不经 shell），
        # 直接传 "sleep 8; echo x" 会被切成 ["sleep","8;","echo","x"]，
        # sleep 报「无效的时间间隔 'echo'」。所以必须显式交给 bash -c。
        raw = req["command"]
        jid = await jm.execute_command(f'bash -c {json.dumps(raw)}')
        return {"ok": True, "job_id": jid}
    if cmd == "status":
        st = await jm.get_job_status(req["job_id"])
        return {"ok": True, "status": getattr(st, "value", str(st))}
    if cmd == "tail":
        out = await jm.tail_job_output(req["job_id"], int(req.get("lines", 20)))
        return {"ok": True, "stdout": getattr(out, "stdout", "") or "",
                "stderr": getattr(out, "stderr", "") or ""}
    if cmd == "output":
        out = await jm.get_job_output(req["job_id"])
        return {"ok": True, "stdout": getattr(out, "stdout", "") or "",
                "stderr": getattr(out, "stderr", "") or ""}
    if cmd == "kill":
        await jm.kill_job(req["job_id"])
        return {"ok": True}
    if cmd == "list":
        jobs = await jm.list_jobs()
        return {"ok": True, "jobs": [getattr(j, "__dict__", str(j)) for j in jobs]}
    return {"ok": False, "err": f"unknown cmd {cmd}"}


async def serve():
    from mcp_background_job.service import JobManager
    jm = JobManager()
    try:
        os.unlink(SOCK)
    except OSError:
        pass

    async def client_loop(reader, writer):
        while True:
            line = await reader.readline()
            if not line:
                break
            try:
                req = json.loads(line)
                resp = await handle(jm, req)
            except Exception as e:
                resp = {"ok": False, "err": f"{type(e).__name__}: {str(e)[:150]}"}
            writer.write((json.dumps(resp, ensure_ascii=False) + "\n").encode())
            await writer.drain()
        writer.close()

    srv = await asyncio.start_unix_server(client_loop, path=SOCK)
    os.chmod(SOCK, 0o600)
    print(f"[jobd] listening {SOCK} pid={os.getpid()}", flush=True)
    async with srv:
        await srv.serve_forever()


if __name__ == "__main__":
    asyncio.run(serve())
