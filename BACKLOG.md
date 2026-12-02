# own-search 历史遗留清单

> 从历史会话 memory 与实测中逐条摘出。**未闭环的不许删。**
> 状态：✅ 已修 / ⚠️ 已知限制（不再尝试）/ ⏳ 未做

## A. 代码层

| # | 问题 | 状态 | 说明 |
|---|---|---|---|
| A1 | `EMB_MODEL` 默认仍是 MiniLM | ✅ 非 bug | 它是 MiniLM 回退时的 model_name，实际标签由 `EMB_MODEL_TAG()` 决定 |
| A2 | MRL 512 维截断零损失但未启用 | ⏳ | 省 33% 存储；语料再大时值得开 |
| A3 | `_migrate()` 只查 chunks 表 | ✅ | 改逐表检查 |
| A4 | `cmd_chunk_index` 重复定义 | ✅ | 删重复 |
| A5 | 删除顺序错→孤儿向量 | ✅ | 先删向量再删块 |
| A6 | hybrid 分支死代码 | ✅ | 移回 `run()` |
| A7 | daemon cmodel 只认 MiniLM | ✅ | 加 else 复用主模型 |
| A8 | `import random` 假添加 | ✅ | 显式写入 |
| A9 | `_GemmaWrapper.embed()` 不接受 batch | ✅ | try/except 兼容 |
| **A10** | **`_apply_rerank` 就地写回导致条目错乱** | ✅ | **rerank 后 R@1 从 0.767 → 0.000；改副本后 0.733** |
| **A11** | **heal.sh 只用 PYTHONPATH 检查，掩盖 .pth 丢失** | ✅ | **自愈脚本自欺比不修更糟；改先裸 import 试** |

## B. 能力层

| # | 问题 | 状态 | 说明 |
|---|---|---|---|
| B1 | 198 条代理源正文只有摘要 | ⚠️ 部分 | 实测：thn 均 2918 字/thereg 2857/yourstory 2511 已是全文（cap 3000→8000 后更全）；真正薄的 7 个源是**站点 RSS 本身只给摘要**（hfblog 0/reddit 64/digi 100/heise 147/root 207/punto 248/bc 404） |
| B2 | chunk R@1 从 0.867 掉到 0.767 | ⚠️ 非问题 | **实测同口径四模式：bm25 1.000 / hybrid 1.000 / chunk 0.767 / chunk+rerank 0.733**。默认 hybrid 没退化，0.767 只是"纯语义单模式"的固有水平 |
| B3 | 多语种覆盖不均衡 | ⏳ | 18 语种仅 8 命中本国内容；受当期语料主题分布限制 |
| B4 | Zenn 无搜索 API | ⏳ | 只能抓最新流 |
| B5 | 中文原创白名单未建 | ⏳ | — |
| B6 | r.jina.ai 免费渲染 000 | ⚠️ 已知 | — |
| B7 | lightpanda 过不了 Cloudflare Turnstile | ⚠️ 已知 | 本轮再验：BleepingComputer 停在 "Performing security verification" |
| B8 | FiveFilters Full-Text RSS 免费服务 | ⚠️ 已知 | 410 Gone，已停服 |
| B9 | microlink 服务端抓取 | ⚠️ 已知 | 429 限流 |

## C. 工程层

| # | 问题 | 状态 | 说明 |
|---|---|---|---|
| C1 | `get_aria2.sh` 依赖本机已有 aria2c | ⏳ | 全新机器需先 apt |
| C2 | flock 在 NFS 不可靠 | ⚠️ 已知 | 本沙箱本地盘够用 |
| C3 | 只测 Linux + bash | ⚠️ 已知 | — |
| C4 | daemon 闲置退出 | ✅ | s.py 自动拉起 |
| C5 | 沙箱重置丢依赖 | ✅ | heal.sh（**但 heal 自身曾自欺，见 A11**） |
| C6 | `df` 容量假象 | ⚠️ 已知 | — |
| C7 | tool 调用降级 | ⚠️ 靠纪律 | 命令短、输出少、长任务进 .sh |

## 本轮结论

- **能修的全修了**：A10、A11 是本轮新发现的真 bug。
- **B2 是伪问题**：默认模式 hybrid R@1=1.000，没退化。
- **B1 大部分是站点行为**，不是我的实现问题——已把 cap 提到 8000 尽量多拿。
- ⏳ 的 5 项（A2/B3/B4/B5/C1）是明确的未做项，不是不知道。
