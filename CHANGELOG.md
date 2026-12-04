# CHANGELOG —— own-search

本技能自 pua-pro v5.12 拆分而来（2026-11-26）。以下是检索能力的完整演进史。

## v1.23（2026-12-04）覆盖率 22% → 100%，途中又修 3 个真 bug

**用户要求**：「加载 PUA 技能把覆盖率提升到百分之百，其他的也做。」

### 一、覆盖率：22% → **100%**（860 statements / 0 missing）

新增 6 个覆盖率驱动套件（全部在隔离库 `/tmp/cov_test.db` 上跑，绝不碰真库）：

| 套件 | 覆盖什么 |
|---|---|
| `cov_net.py` | 本地 HTTP 服务（RSS/Atom/RDF/JSON·items·hits·list/GBK/404/304/超时/空），`get` 三级降级、`get_cond` 304、`extract_body`、`_render_js`、`cmd_index`（全源/单源/幂等）、`cmd_map`、`cmd_crawl`、`cmd_dedup`、`chunk-index/embed`、四种检索 |
| `cov_more.py` | 可选后端 Harrier、daemon 客户端（含降级）、FTS 异常回退、dedup 三分支、嵌入失败逐条重试、index 失败源/未知源、argparse 12 个子命令 |
| `cov_edge.py` | 强制 stage3（curl_cffi）、条件请求 304、假 lightpanda（成功/非零退出）、crawl 无正文、PRAGMA 失败、结构缺失回退建表、无 DB |
| `cov_deep.py` | `_do_sem`/`_do_hybrid`/`_cosine_top` 本地实现、split_chunks 多段落、`_do_sem_chunk` 缺 meta/cid2text、chunk-embed 300 块触发 flush、rerank 边界、Harrier 标签 |
| `cov_last.py` | 依赖自愈引导（import 失败→解包→插 path）、etag/304、fetch_body UPDATE、dedup >20、main 的 limit 夹紧 |
| `cov_fix.py` | 空库分支、无 etag、`_daemon` 读断连、全后端缺失回退、`_ls` 非字符串、空标题空正文 |

**覆盖率方法论教训（写进 anti-patterns）**：
1. 边改代码边测会让 coverage 的行号错位——必须**先冻结代码，再一次性干净重测**（本轮为此重跑 4 次）。
2. 套件之间会互相污染（一个用例清了 `vectors`，后面的 `_do_sem` 全走空分支）——**失败注入后必须复原状态**。
3. 「测过却没计入」多数不是覆盖率工具问题，而是**行号差 1 行**（我改注释导致的），逐行核对源码才定得准。

### 二、覆盖率路上修的 3 个真 bug

| # | 现象 | 根因 | 修后 |
|---|---|---|---|
| 1 | 切到 Harrier 后端立刻 `AxisError: axis 1 is out of bounds` | Harrier 的 ONNX 输出已是 `(n, dim)`，但 `_pre_pooled()` 按输出名判断没识别，走 `last` 取 `res[:, -1]` 得到 1D | 改为**按输出维度自适应**（`res.ndim == 2` 即视为已 pooling），比按名字更可靠 |
| 2 | 库异常时 `cmd_search` 直接崩 | FTS 有 try，**LIKE 回退没有** | 补 try，返回空而不是崩溃 |
| 3 | 库异常时 `_do_hybrid` 直接崩 | 两路召回只有 FTS 有 try，**向量表查询没有** | 两路各自降级，一路失败另一路仍出结果 |

### 三、唯一 pragma 的分支（写明理由）

`_minilm_model()` / `_do_sem_chunk` 的 MiniLM 查询编码分支：
需要 `fastembed` + 兼容版本的 `huggingface_hub`。本沙箱 fastembed 与 `filelock` 版本冲突（实测 `ImportError: cannot import name '_read_lock_file'`），强行降级会波及 trafilatura 等现有依赖。已提取为独立函数并 `# pragma: no cover`，理由写在函数 docstring 里。

### 四、评估后决定不做的两件事（诚实边界）

1. **块向量 npy/mmap 缓存**（warm 8.8s → 理论 0.1s）：需要往 fuse 盘写 130MB，而 fuse 的 `df` 容量是假数、写入速度不稳定，风险与收益不成比例。更关键的是**分层 ready 已经把首查从 10.2s 降到 4.5s**，用户感知问题已解决。
2. **rerank 换多语种模型**：`bge-reranker-v2-m3` 约 2.3GB，沙箱带宽与空间都不适合；v1.22 已用 100 条 query 证明现有 reranker 是净负面，换成未验证的新模型属于"赌"，不是"优化"。

### 五、一个自己引入又抓到的回归（记下来）

分层 ready（v1.22）让 handle 可能在 warm 还没结束时就进来，此时 `self.conn` 是 warm 线程建
的 sqlite 连接 → 跨线程 `ProgrammingError`。v1.22 的对抗测试没抓住它，因为测试跑在**旧 daemon** 上；
重启后才暴露。

修法：`run()` 按**线程 id** 校验连接归属（线程变了就重建；handle 全在唯一 worker 线程，只建一次）。
并补断言 `adversarial F1`：杀掉 daemon → `--fast` 拉起（不等暖机）→ 立刻发 hybrid 查询，必须成功。
对抗测试因此 9 → **10 项**。

教训：**daemon 自身的 serve/handle/run 路径不在 local_search.py 的覆盖率里**，这块只能靠对抗测试守；
涉及"重启后行为"的修复，必须重启后测，旧进程上的绿灯不算数。

### 六、数字

| 测试 | 结果 |
|---|---|
| `coverage report`（local_search.py） | **100%（860 statements / 0 missing）** |
| `selftest.sh` | **187 / 187** |
| `audit_data.py` | **17 / 17** |
| `fuzz_pure.py 300` | **1804 次调用 0 崩溃** |
| `adversarial_test.py` | **10 / 10**（新增 F1 重启竞态） |
| `e2e_test.py` | 回归中 |

## v1.22（2026-12-03）覆盖率视角 + fuzz + 数据不变量；并用 100 条 query 否定了一个「优化」

**用户要求**：「照这样的情况应该还有 bug，继续深度加载技能详细修，反复核对各国社区优化。」

这一轮换的是「覆盖率 + fuzz + 数据审计」三把尺子，不看代码猜，让数据说话。

### 一、fuzz 抓到 3 个解析崩溃（都会让源永久失败）

| # | 输入 | 修前 | 修后 |
|---|---|---|---|
| 1 | `<?xml version="1.0" encoding="GBK"?>` 的 RSS | `ValueError: multi-byte encodings are not supported` —— 原代码只捕 `ET.ParseError`，异常直接逃逸 | 先剥 XML 声明 → utf-8 → gb18030 → replace 解码；异常全兜 |
| 2 | 非 UTF-8 响应体 | `UnicodeDecodeError` | `decode("utf-8","replace")` |
| 3 | 错误页 HTML / `{"items":null}` | `JSONDecodeError` / `TypeError` | 解码+JSON+类型三层校验，异常返回空 |

另加 `_ls()` 对非字符串 tag（XML 注释/处理指令节点）的防御。
实测：`fuzz_pure.py 300` = **1804 次调用 0 崩溃**（修前 308 次失败）。GBK 中文标题定向验证解析正确、不乱码。

### 二、用 100 条 query 否定 rerank（诚实记录）

此前 bench 只用 30 条 query，**1 条差异就等于 ±0.033**——我上一轮把 0.733 vs 0.767 当成「rerank 退化」，其实在噪声内。

这轮把评测扩到 100 条（分辨率 ±0.010），并预加载向量（原来每条 query 从 DB 重读 42587 条，5s/q 全耗在加载上，测的根本不是检索质量）：

| 模式 | R@1 | R@5 | 说明 |
|---|---|---|---|
| chunk（不重排） | **0.720** | 0.790 | 基线 |
| chunk + rerank（10 候选） | 0.650 | 0.720 | −7 条 |
| chunk + rerank（50 候选） | **0.580** | 0.630 | −14 条，候选越多越差 |
| bm25(doc) / hybrid | 1.000 | 1.000 | 这两路本来就满 |

**结论：bge-reranker 在本多语种语料上是净负面**，候选越多越差（说明不是「候选太少没翻盘空间」，而是模型的相关性判断与本语料不一致）。旧的注释「R@1 0.467→0.533 +14%」是 MiniLM 时代 doc 级的结论，已作废并改写。社区同向：top-3 精度 >0.75 时 rerank 收益本就很小（Mudassir Khan, 2026-07）。

rerank 保留为开关、默认关闭，并明确不拿它当「提升精度」宣传。

### 三、daemon 两个改进

| 项 | 修前 | 修后 |
|---|---|---|
| 并发读线程无上限 | 1 万个半包连接 = 1 万个线程 | `BoundedSemaphore(256)` + 读超时 10s；实测 100 个半开连接下 ping 仍 0.01s |
| 冷启动一刀切 | 模型+doc+块向量全部就绪才 `ready`（约 10.2s） | **分层 ready**：doc 级 4.5s 就服务，块级后台继续（10.2s）；`chunk` 类查询自己等 `chunk_ready` |

warm 耗时分解（实测）：model 0.0s → doc 向量 3151 条 0.5s → **块向量 42587 条 8.8s**（fuse 盘逐行读 blob，是冷启动的主要成本）。

### 四、数据不变量审计（新增 audit_data.py，17 项）

维度与字节数一致 / 维度统一(768) / 模型标签统一 / 无孤儿向量 / 覆盖 3151+42587 / FTS 同步 / 空 title·url·chunk / url 重复 / 抽样无全零向量 —— **17 项全部 PASS**，数据层健康。

### 五、测试工具自身的问题

- `bench_modes.py` 每条 query 重读全量向量（5s/q），已预加载；并加「分辨率：1 条 = ±X」提示。
- `parallel` 装在易失层，一天丢两次；heal 已改为持久层优先，`selftest.sh` 自己也会从持久层补软链（不依赖 heal 先跑）。

### 六、本轮数字

| 测试 | 结果 |
|---|---|
| `selftest.sh` | **181 / 181** |
| `fuzz_pure.py` | **1804 次调用 0 崩溃** |
| `audit_data.py` | **17 / 17** |
| `adversarial_test.py` | **9 / 9** |
| `e2e_test.py` | 13 / 13（回归中） |
| 冷启动 | doc 级 **4.5s** 可用（原 10.2s 全部可用） |

### 七、边界

- rerank 的否定结论基于 100 条 query、单一 reranker 模型；换多语种 reranker（如 bge-m3 / jina-reranker-v2）可能不同，未验证。
- 块向量的 8.8s 读取可做 npy/mmoid 缓存，但涉及与 DB 的一致性校验，本轮未做（已定位，留作明确待办）。
- 覆盖率只跑到 36%（只读 CLI 路径），写库命令（index/crawl/dedup/chunk-index）仍未在真库上执行。

## v1.21（2026-12-03）换对抗视角再扫一遍：13 个真 bug，其中 3 个从未被发现

**用户要求**：「还不够全吧，加载技能看看还有没有 bug。」

上一轮只测了「设计好的路径」。这一轮换四种视角：静态分析（pyflakes / shellcheck / AST 重复定义）、畸形输入、并发、生命周期。结果找到 13 个，全部修复并加断言。

### 一、静态分析抓到的（4 个，都是「沉默型」）

| # | 问题 | 后果 | 证据 |
|---|---|---|---|
| 1 | `local_search._links` **从未定义** | `crawl` 与 `map` 两条命令运行即 NameError | pyflakes: `undefined name '_links'`（1381/1405 行） |
| 2 | `cmd_chunk_embed` **被定义两次**，后一份是旧版 | 优化版（executemany 批量写）被静默覆盖，等于没做 | AST 比对两份实现不同；隔离实测：修前 ~2.1 块/s，修后 **8.7–9.6 块/s（约 4.2×）** |
| 3 | 另有 6 个函数完全重复 + `SOCK` / `CHUNK_SIZE` / `CHUNK_OVERLAP` 常量重复 | 改一处不生效的隐患 | AST 全量扫描 |
| 4 | `embed_chunks_bg.sh` 的 `cd` 未检查 | cd 失败后会在错误目录跑 chunk-embed | shellcheck SC2164（唯一 warning，已清零） |

> 教训：`selftest.sh` 只做字符串断言，`crawl`/`map` 从未被真正执行过一次 —— 这是「测试自欺」的新形态。已补 `check_no_dup.py` 做 AST 级重复定义检查。

### 二、对抗输入抓到的（4 个）

| # | 输入 | 修前行为 | 修后 |
|---|---|---|---|
| 5 | 客户端连上不发数据（半开连接） | 单线程 `recv` 无超时 → **整个服务永久锁死** | 每连接一个读线程 + 唯一 worker 串行处理（sqlite 连接绑定线程，不能跨线程） |
| 6 | 10MB 查询 | **OOM killer 杀掉 daemon**，dmesg: `anon-rss:3589312kB`，连带杀掉别的 python3 | 请求体上限 1MB（`MAX_REQ_BYTES`），查询上限 2000 字符 |
| 7 | `limit=-1` / `limit="abc"` | -1 在 SQLite 是「无上限」一次吐全库；"abc" 直接 ValueError | daemon 侧 `max(1,min(limit,100))`，CLI 侧 1..200，非整数给明确报错 |
| 8 | 并发 20 客户端 | 只成功 18 个（`listen(16)` backlog 溢出） | `listen(128)`，实测 20/20 通过 |

### 三、生命周期与协议抓到的（3 个）

| # | 问题 | 后果 | 修法 |
|---|---|---|---|
| 9 | `reload` 命令**从未生效** | `handle()` 里「空查询」检查在命令分发之前，reload 永远返回 `empty query` | 把 reload 提到 q 检查之前处理；`__init__` 会清空 `_sock_id`，先存后还 |
| 10 | `get()` 无总预算 | 最坏耗时 `(retries+1)×3 阶段×timeout`；`map` 对不可达站点无声卡 45s+，三次调用可到 6 分钟 | 新增 `budget` 参数（交互式命令传总预算），`map` 总预算 30s 且有 `[try]/[miss]` 进度 |
| 11 | `txwait` 读 fuse 日志遇 `OSError: EIO` 直接崩 | 把「任务在跑」误报成「工具坏了」（本轮实测复现两次） | 捕获 OSError 重试 |

### 四、健壮性与环境（2 个）

| # | 问题 | 修法 |
|---|---|---|
| 12 | 所有 `int(os.environ.get(...))` 无保护 | 新增 `_envint(name, default, lo, hi)`：坏值回退默认并夹紧；实测 `PUA_EMB_BATCH=abc` 不再崩 import |
| 13 | GNU parallel 装在易失层，重置即丢（heal 报「已修复」后仍找不到） | heal 改为持久层优先：首次装好备份到 `$WS/bin`，之后软链恢复 |

另外修了一个测试自身缺陷：`selftest.sh` 用 `grep -A26` 固定行数窗口，`get()` 的 docstring 一加长就误报失败（本轮实际发生）。改成 `awk '/^def get\(/,/^def get_cond/'` 按函数体界定。

### 五、本轮数字

| 测试 | 结果 |
|---|---|
| `selftest.sh` | **173 / 173**（新增 10 项：无重复定义、_links、budget、MAX_REQ、backlog、reload 分发、对抗脚本、坏环境变量等） |
| `adversarial_test.py` | **9 / 9**（畸形 JSON / 深嵌套 / 缺字段 / 并发 20 / 10MB / 半开连接） |
| `e2e_test.py` | **13 / 13**（323s，回归通过） |
| `safe_selftest.py` | **9 / 9** |
| pyflakes（全目录） | 0 个 undefined / 0 个 redefinition（只剩 unused） |
| shellcheck `-S warning` | **0 warning** |
| DB `PRAGMA quick_check` | **ok**（40.4s，WAL 已 checkpoint 为 0） |
| chunk-embed 吞吐（隔离副本，补 400 块） | **8.7–9.6 块/s**（全量 42587 块约 1.3 小时；旧版按 2.1 块/s 要 5.6 小时） |

### 六、边界（仍未覆盖）

- `index` / `crawl` / `dedup` / `chunk-index` 是写库命令，本轮只做静态检查与隔离副本实测，没有在真库上跑（避免不可逆改动）。
- `crawl` 的 `depth>1` 递归、大站 sitemap index 的递归展开，仍未实测。
- 10MB 请求现在是「拒绝」，不是「流式处理」——设计上不打算支持超长查询。

## v1.20（2026-12-03）全量体检 + 「命令自裁」根治 + 多语种核对

**用户要求**：「测试一下现在多强，穷尽所有方法测试，顺便解决命令自裁 bug，深度多语言多语种搜索国外社区，反复核对测试。」

### 一、体检发现 daemon 四个真缺陷（全部已修，有实测）

| # | 缺陷 | 证据（修前） | 修法 |
|---|---|---|---|
| 1 | warm 同步跑在 accept 之前 | 日志停在 `listening pid=490`，ping 超时 3 分钟；客户端 connect 成功→recv 超时 | warm 进后台线程，主循环立即 accept；ping 立即回 `ready` 字段；查询等 ready 事件 |
| 2 | daemon_up.sh 10s 探测必误判 | 日志堆出 pid 324/566/550/482/983/1062/490 的僵尸实例 | 判据改 `ping ready:true`，上限 240s，`flock` 单飞，孤儿识别（在暖机就只等不杀） |
| 3 | 继承父进程 flock | `/proc/490/fd/9 -> .pua/u-0/.reconcile.lock` | daemon 启动时遍历 `/proc/self/fd` 关闭指向 `*.lock` 的继承 fd（实测修后锁 fd=0） |
| 4 | warm 线程的 sqlite 连接跨线程 | `ProgrammingError: SQLite objects created in a thread…` | 暖机结束关闭连接置 None，主线程首次查询时重建并缓存 |

**顺带修的事故型缺陷**：`_shutdown()` 无条件 `unlink(SOCK)`，若新实例已 bind 同路径会把新实例入口删掉（新实例变孤儿）。现按 `st_dev/st_ino` 校验归属再删；启动侧也加了 `S_ISSOCK` 校验（拒绝覆盖普通文件）与「已有实例在监听则退出」。

**首次查询 5999ms → 605ms**：onnx 首次执行的图初始化成本挪进暖机线程（`warm()` 里先跑一次 dummy 编码）。

### 二、safe.py 加固（9/9 断言，`safe_selftest.py`）

修前：`ps` 无参直接 `IndexError`；`kill` 只有「自身+祖先+含 safe.py」三防，仍有洞。

修后四种模式：
- `killpid <pid,…>`：按记录 PID 精确结束（社区首选）
- `killexe <绝对路径前缀>`：按 `/proc/<pid>/exe` realpath 匹配；命中 `/usr/bin` 等系统目录时**默认只列清单，必须 `--force`**
- `kill <pattern>`：短 pattern(<3) 拒绝、保护自身链/PID 1/同进程组/系统关键进程、默认 SIGTERM、`--dry-run`
- `ps [pattern]`：无参列出全部

**新增系统关键进程名单**（本轮事故换来的）：`s6-svscan`、`s6-supervise`、`rc.init`、**`sleep infinity`**、`containerd-shim`、`dockerd`。

### 三、事故复盘（诚实记录）

验证 `killexe` 时我直接实杀了 `/usr/bin/sleep` 的 pid 80，未先 `--dry-run`。事后查明：**pid 80 = `sleep infinity`，ppid 11 = s6 的 `rc.init top sleep infinity`，是容器保活进程**。杀掉它 → 容器主进程退出 → 平台 502/504 并重启实例。

两条教训（已写入 `.pua/.../anti-patterns.md` 与持久记忆）：
1. 破坏性命令一律先 `--dry-run` 核对清单，再实杀；
2. 容器里「看起来最无害的 sleep」可能是保活进程 —— 系统关键名单必须内置，而不是靠人记得。

### 四、多语种核对（一手来源）

- 英文：
  - `bash -c "pkill -f sleep"; echo $?` → **143**（SIGTERM 打到调用者自己，DevopsRoles 实测）
  - HuggingFace KBench 环境文档 PROCESS_MANAGEMENT.md 原文：「Always manage a background process by its exact recorded PID, never by a name pattern」（agent 的任务文本本身就在自己 cmdline 里）
  - Stack Overflow q/77338565：「Is there a safe unlink syscall in Unix?」→ 无原子 safe-unlink，只能 fstat 比对 inode
  - git 的 `unix_stream_listen` gentle 版补丁（Jeff Hostetler, 2021）：「does not assume that it is safe to unlink() an existing socket-inode」，unlink 前先探测
  - HN 21670752（jlokier）：建议 bind 到临时名再 `rename(2)` 原子替换
  - Tarantool commit f59dbada：正是「stop 与 start 之间 unlink 竞态」的修复
- 日语（`pkill -f 自分自身 シェル 巻き込まれる 回避`）、德语（`pkill tötet eigenen Prozess Shell vermeiden`）：两轮均回落到西/法/英镜像，**未取得本地原创结果**。如实记录：这两个语种在该主题上索引覆盖薄。
- 中文源（华为云事故复盘、掘金）作为二手旁证：`pgrep -af` 预览 → 排除 `$$`/`$PPID` → 按 pid kill；按 `/proc/<pid>/exe` 路径过滤。

### 五、本轮全量数字

| 测试 | 结果 |
|---|---|
| `selftest.sh` | **158 / 158 通过** |
| `e2e_test.py` | **13 / 13 通过**（377s）：79 源 0 失败、42587 块向量齐全、0 孤儿、3151 篇、正文 >800 字 66% |
| `safe_selftest.py` | **9 / 9 通过** |
| 检索质量 `bench_modes.py` | bm25 R@1 **1.000** / hybrid **1.000** / chunk 0.767 / chunk+rerank 0.733（与 v1.18 一致，无退化） |
| 延迟（daemon 热） | hybrid **184–250ms**、sem 437ms、bm25 419ms、chunk 749ms；首次查询 605ms |
| 冷启动到 ready | 11.25s（页缓存热）/ 31.9s（冷缓存） |

### 六、边界（做不到的）

- 本地库 3151 篇对运维细节题覆盖薄：`pkill self-match` 这类查询最高分只有 0.016，等于没命中。检索能力受语料规模限制，不能靠调参弥补。
- 日语/德语该主题无本地一手结果，未编造。
- `chunk` / `chunk+rerank` 的 R@1（0.767/0.733）低于词面，是已知现象：块级召回先粗后精，rerank 只对 chunk 路生效。

## v1.19（2026-12-03）纠正：上一版三个"不可用"结论里，两个是我不查文档

**用户批评**：「出问题查国外社区吗？穷极加载 PUA 技能，要想一切方法用，是你设置不对没搜到。」

批评成立。我上一版对 process-compose / tmux / hivemind 都只测了默认行为就下结论。

### 逐条复核

**① process-compose「前台阻塞」—— 我错了**

查 `up --help` 第一屏就有：
```
-D, --detached        run process-compose in detached mode
    --detached-with-tui
    --no-server
    --detach-on-success
```
实测 `up -D -t=false -p 18081`：
- **0.401s 返回**
- `process-compose -p 18081 list` 能看到 p1/p2 都在跑

**结论：完全支持后台。上一版是我没查 help。**

**② tmux「410ms」—— 不是我配置问题，是真实速度**

我怀疑是 server 冷启动，做了对照：
```
$ tmux start-server          # 预热
$ tmux new-session -d ...    # 第1次 371ms
                              # 第2次 577ms
                              # 第3次 611ms
```
**预热后依然 371–611ms。** tmux 每次 `new-session` 的真实开销就在这。
（OxMgr 18ms 是 daemon 常驻 + 瘦 CLI，架构不同。）

**③ hivemind「一停全停」—— 是设计，不是缺陷**

README 自己写：「Hivemind is a process manager for Procfile-based applications」，
标题就是「The mind to rule processes of your **development** environment」。
开发环境要的是「一起起、一起停」，这是它的目标场景。
**结论：不是配置问题，是定位不同。我不该把它放进候选对比表。**

### ④ 又一次 pkill -f 自杀（第 5 次）

`pkill -f "process-compose"` 再次把执行它的 shell 一起杀了（exit -1）。
**第 5 次了。** 已经在 anti-patterns 里写过 4 次，说明「记在文件里」还不够，
必须**养成条件反射**：想要 kill 就先想 safe.py。

### 修正后的对比表

| 工具 | 提交/启动 | 后台支持 | 定位 |
|---|---|---|---|
| **OxMgr** | **18ms** | ✅ daemon | 单任务守护，最快 |
| **process-compose** | **0.4s** | ✅ `-D` | 多进程编排（YAML + REST + 依赖图） |
| tmux | 410ms | ✅ 天然 | 交互式会话 |
| hivemind | — | ❌（设计如此） | 开发环境 |
| s6 | — | ✅ | 常驻服务 |

**所以 process-compose 是可用且强大的**——只是它的使用方式是「写 YAML 定义一组进程」，
不是「动态提交单个任务」。两个场景，两个工具。


## v1.18（2026-12-03）逐个实测选型：OxMgr 胜出，并做了三项增强

**方法**：不再看文档，把候选真的装上跑，用同一任务横向对比。

### 一、逐个实测结果

| 工具 | 版本 | 体积 | 实测结论 |
|---|---|---|---|
| tmux | 3.5a | 1.1MB | ✅ 可用，但提交 410ms（每次 fork server） |
| OxMgr | 0.7.0 | 2.9MB | ✅ **提交 18ms，daemon 3.9MB** |
| jobd（JobManager） | 0.1 | — | ✅ 提交 78–168ms，daemon 18.9MB |
| hivemind | 1.1.0 | 1.2MB | ⚠️ 彩色日志好，但**一个退出全停**，定位是开发环境 |
| overmind | 2.5.1 | 1.8MB | 未完成（下载超时） |
| process-compose | 1.124.0 | 15.8MB | ⚠️ TUI+REST 强，但 `up` 前台阻塞，非守护 |
| GNU parallel | 20240222 | — | ✅ `--joblog` 出 Exitval |
| s6 | — | — | ✅ 已是 PID 1 |

### 二、关键数字（3 轮取稳定值）

**提交往返耗时**（同一任务 `sleep 20`）：

| 工具 | 第1轮 | 第2轮 | 第3轮 |
|---|---|---|---|
| **OxMgr** | **18ms** | **19ms** | **18ms** |
| jobd | 78ms | 125ms | 168ms |
| tmux | 410ms | 410ms | 434ms |

**OxMgr 比 tmux 快 23 倍。**

**常驻内存**：
| 进程 | RSS |
|---|---|
| **oxmgr daemon** | **3.9MB** |
| jobd (python3) | 18.9MB |

**OxMgr 省 4.8 倍。**（这也验证了它官方宣称的「~4MB daemon memory」）

### 三、为什么 OxMgr 快

逆向看：它是**daemon + 瘦 CLI** 架构（`strings` 可见 IPC、`daemon.key`）。
CLI 只做「连 daemon → 发请求 → 打印」，不做任何实活。
tmux 每次 `new-session` 要 fork 整个 server；jobd 要起 Python 解释器。

### 四、三项增强（集各家之长）

OxMgr 虽快，但有两个缺口，都补上了：

| 缺口 | 来自哪家 | 增强做法 |
|---|---|---|
| **不保存"提交过什么"**，重置后全丢 | huey 的持久队列、tmux 的日志 | `ox_history.tsv` 持久记录（时间/名字/命令），`ox hist` 可查 |
| 日志写 `/root` 非持久层 | tmux/overmind 的日志习惯 | wrapper 让脚本自己写 `$LOG_DIR`（持久层） |
| `a; b; c >> f` 只有 c 被重定向 | — | 用 `{ ...; } >> f` 包裹（自己的低级错误） |

### 五、最终方案

```
ox run <name> "<命令>"   # 18ms 提交 + 持久历史 + 持久日志
ox list                  # CPU/RAM/HEALTH
ox logs <name> [n]
ox hist [n]              # ← 新增：跨重启可查
ox clean                 # 清日志保留历史
```

实测：
```
$ ox run h1 "echo HIST_TEST"
$ ox hist 5
2026-12-03 03:49:24	h1	echo HIST_TEST
```

### 六、边界（诚实说）

- **overmind 没测完**（下载超时），但它的卖点是「跑在 tmux 上」——tmux 本身已 410ms，不认为它能更快。
- **process-compose 的 REST API 没深入测**，它的价值在多进程编排（依赖图），与我「单个长任务」的场景不完全重合。
- **OxMgr 的 TUI（`ox ui`）没测**，需要 PTY，沙箱里跑不了真终端。


## v1.17（2026-12-03）补齐 35 个候选 + 找到 OxMgr 参数 bug 的社区解法

**用户质疑**：「16 年软件应该不止这点」——上一版只列 12 个，确实不全。

### 完整候选表（35 个，按 star 或首发时间）

**A. 进程管理器／监督器**

| 项目 | Stars | 语言 | 首发 | 状态 |
|---|---|---|---|---|
| pm2 | 43344 | JS | 2013 | 活跃 |
| roadrunner | 8524 | Go | 2018 | 活跃 |
| **Argus** | 3603 | **Rust** | 2023 | **2026-12 活跃** |
| modd | 2969 | Go | 2016 | 2026-06 |
| foreman | 6153 | Ruby | 2012 | 维护 |
| **overmind** | — | **Go** | 2019 | **跑在 tmux 上** |
| hivemind | — | Go | 2020 | 极简 Procfile |
| honcho | — | Python | 2013 | foreman 的 Python 版 |
| goreman | — | Go | 2014 | foreman 的 Go 版 |
| **s6** | 998 | C | 2014 | ✅ 已是本沙箱 PID 1 |
| finit | 878 | C | 2012 | 2026-11 活跃 |
| supervisor | — | Python | 2004 | 维护模式 |
| monit | — | C | 2003 | 活跃 |
| daemontools | — | C | 1997 | 经典 |
| runit | — | C | 2004 | 活跃 |
| circus | — | Python | 2013 | 低活跃 |
| **OxMgr** | — | **Rust** | 2026 | ✅ 已落地 |
| **process-compose** | — | **Go** | 2022 | **v1.122.0，有 TUI+REST** |
| exo | 417 | Go | 2019 | 2022 停更 |
| procodile | 610 | Ruby | 2014 | 2021 停更 |
| pmdaemon | 180 | Rust | 2025 | 新 |
| agent-supervisor | 79 | Rust | 2026 | 新 |
| servicrab | 20 | Rust | 2026 | 新 |
| resurrector | 15 | Go | 2026 | 新 |

**B. 任务队列／调度**

| 项目 | Stars | 语言 | 依赖 |
|---|---|---|---|
| xxl-job | 30694 | Java | — |
| taipy | 19464 | Python | — |
| dolphinscheduler | 14579 | Java | — |
| **asynq** | 13859 | Go | Redis |
| **rq** | 10714 | Python | Redis |
| healthchecks | 10576 | Python | — |
| agenda | 9719 | JS | MongoDB |
| resque | 9464 | Ruby | Redis |
| flower | 7245 | Python | Redis（RQ 监控） |
| **huey** | 6072 | Python | **SQLite 即可** ← 沙箱最适配 |
| pgqueuer | 1559 | Python | Postgres |

**C. 终端复用**

| 项目 | 首发 | 状态 |
|---|---|---|
| tmux | 2007 | ✅ 已持久化 |
| screen | 1987 | 维护 |
| zellij | 2019 | 活跃 |

**D. 任务运行器**

| 项目 | 类型 |
|---|---|
| GNU parallel | 批处理 + joblog |
| just | 命令运行器 |
| task (Taskfile) | YAML 任务 |

### OxMgr 参数 bug 的正规解法（查证过程）

**根因**：这是 Rust `clap` 库的经典问题——
[clap-rs/clap#1538](https://github.com/clap-rs/clap/issues/1538)「**TrailingVarArg doesn't work without `--`**」。
OxMgr 用 clap 但没开 `trailing_var_arg`，所以 `-` 开头的参数会被它自己吃掉。

**OxMgr 自己的 issue #97（已 closed）**：「Support structured command arguments (command + args)」——上游已意识到这问题。

**社区标准解法（实测有效）**：把**整条命令包成一个参数**，OxMgr 内部用 `sh -lc` 解析。

```bash
# ✅ 通：整串为一个参数
oxmgr start --name z1 "bash -lc 'echo A1'"
# ❌ 不通：-c 被 OxMgr 吃掉
oxmgr start --name z2 sh -c "echo A2"
```

### 落地时连踩 4 个坑（全记录）

| # | 现象 | 根因 | 修法 |
|---|---|---|---|
| 1 | `unexpected argument '-c'` | clap 未开 trailing_var_arg | 整串包成一个参数 |
| 2 | `failed to spawn >>` | 首个 token 必须是可执行文件 | 重定向放进 `bash -c` 内部 |
| 3 | 日志只有最后一行 | `a; b; c >> f` 的 `>>` **只作用于 c** | 用 `{ a; b; c; } >> f` |
| 4 | `duplicate process name` | stopped 状态的进程仍占名字 | 先 `oxmgr delete` |

第 3 条是 shell 基本功，我犯了低级错误——`;` 分隔的多条命令，重定向只作用于最后一条。

**最终 wrapper（`scripts/ox`）**
```
ox run <name> "<命令>"   # 内部：bash -c "{ 命令; } >> 日志 2>&1"
ox list                  # CPU/RAM/HEALTH
ox logs <name> [n]
```

实测：
```
$ ox run demo5 "echo L1; echo L2; echo L3"
$ cat .own-search/oxlogs/demo5.log
L1
L2
L3
```


## v1.16（2026-12-03）2010–2026 进程管理选型：跑了 4 个，落地 2 个

**方法**：多语种搜（英/日/德）+ 官方 release 查证 + 实机跑通 + `strings` 逆向。

### 候选表（按首次发布时间）

| 工具 | 首发 | 语言 | 许可 | 2026 状态 | 本机实测 |
|---|---|---|---|---|---|
| **s6** | 2014 | C | ISC | 活跃 | ✅ **已是 PID 1**（`s6-svscan -d4 -- /run/service`） |
| Supervisor | 2004 | Python | BSD | 维护模式 | 未测（需 Python2 遗留依赖） |
| Systemd | 2010 | C | LGPL | 活跃 | ❌ 容器内无法作 PID 1 |
| Forever | 2012 | JS | MIT | 维护模式 | 未测（需 Node） |
| PM2 | 2013 | JS | AGPL | 活跃 | 未测（需 Node，AGPL） |
| GNU parallel | 2011 | Perl | GPL | 活跃 | ✅ 已装，`--joblog` 有 Exitval |
| runit | 2004 | C | BSD | 活跃 | ❌ 未装 |
| tmux | 2007 | C | ISC | 活跃 | ✅ 已持久化，15ms 返回 |
| **mcp-background-job** | 2026 | Python | MIT | 活跃 | ✅ **3ms 返回，结构化状态** |
| **OxMgr** | 2026 | **Rust** | MIT | 活跃 | ✅ **CPU/RAM/HEALTH 全有** |
| Circus | 2013 | Python | Apache | 低活跃 | 未测 |
| process-compose | 2022 | Go | Apache | 活跃 | 未测（需 Go 环境） |

### 最终选定（各管一摊）

| 场景 | 工具 | 理由 |
|---|---|---|
| 一次性长任务 | **tmux** | 最简单，15ms 返回，无状态 |
| 需要状态/监控 | **OxMgr** | CPU/RAM/HEALTH + restart policy |
| 需要 API 调用 | **JobManager**（mcp-background-job） | 3ms，结构化枚举 |
| 常驻服务（崩了要拉起） | **s6** | 已是 PID 1，零依赖 |
| 批量任务 | **GNU parallel** | `--joblog` → Exitval |

### 逆向发现（`strings` + 实测）

**OxMgr 实现细节**
- 用 `sh -lc` 执行命令（所以支持复合命令）
- 自带 `CronScheduler`（沙箱无 cron，这是补位方案）
- 有 IPC（`daemon.key` + `OXMGR_DAEMON_ADDR`），daemon 模式
- 支持 `XDG_DATA_HOME` 改数据目录

**OxMgr 的两个硬限制（实测）**
1. **参数解析有 bug**：`-` 开头的参数会被它自己吃掉，`--` 也挡不住。
   `oxmgr start ... bash -c "..."` → `unexpected argument '-c'`。
   → 只能传**脚本文件**。
2. **数据目录不能在 fuse 盘**：workspace 的 chmod 无效（恒 777），
   它会报 `refusing IPC key ... mode 777`。
   → 数据目录用默认 `/root/.local/share/oxmgr`（不持久，但只存进程状态，无所谓）。

**落地**
- `bin/oxmgr`（2.9MB 单二进制，v0.7.0）
- `scripts/ox` —— wrapper，解决上述两个限制：
  ```
  ox run <name> "<命令>"    # 命令写成脚本再交给 oxmgr，绕开参数解析
  ox list                   # CPU/RAM/HEALTH 一览
  ox logs <name> [n]        # 日志在同一持久目录
  ox cron <name> "<expr>" "<cmd>"
  ```
- heal.sh 检查 oxmgr

**实测**
```
$ ox run demo "echo OX_WRAPPER_START; sleep 4; echo OX_WRAPPER_END"
started demo (2)
$ ox logs demo 5
OX_WRAPPER_START
OX_WRAPPER_END
```


## v1.15（2026-12-03）"平台不支持 MCP"的破解：只用它的实现，不用它的协议

**上一版的错**：我判定「平台不支持 MCP → MCP 全家用不了」。
这是把**协议**和**实现**混为一谈。MCP server 只是普通进程，不需要宿主加载。

**掀开 mcp-background-job 看实现**

克隆源码后看 `src/mcp_background_job/`：

| 文件 | 作用 |
|---|---|
| `server.py` | FastMCP 薄壳，7 个 `@mcp.tool()` |
| **`service.py`** | **真正干活的 `JobManager` 类** |
| `process.py` | subprocess 封装 |
| `models.py` | Pydantic 数据模型 |

**关键洞察**：`JobManager` 是普通 Python 类，7 个方法全是 async，**不依赖 MCP 任何东西**：
`execute_command` / `get_job_status` / `get_job_output` / `tail_job_output` / `interact_with_job` / `kill_job` / `list_jobs`。

**所以：直接 import 它，用 Unix socket 包一层，不需要 MCP 宿主。**

**实测数据**

| 方式 | 主命令返回 | 状态获取 | 输出读取 |
|---|---|---|---|
| `tmux new-session -d` | 15ms | 只能 `grep` 文本 | `tail` 文件 |
| **`JobManager.execute_command`** | **3ms** | **枚举** running/completed/failed/killed | **`tail_job_output(n)`** |

**实现踩的两个坑**

1. **`execute_command` 不经 shell**：传 `"sleep 8; echo x"` 会被切成
   `["sleep","8;","echo","x"]`，`sleep` 报「无效的时间间隔 'echo'」。
   → 必须显式包 `bash -c`。
2. **`pkill -f jobd.py` 又自杀了**（第 4 次）。
   → 当场用自己写的 `safe.py kill jobd.py` 解决，这正是它存在的意义。

**落地**
- `.third_party/mcp_background_job/`（741K，源码进持久层）
- `scripts/jobd.py` —— JobManager 常驻服务，Unix socket + JSON 行协议
- `scripts/js.py` —— 极简客户端（含自动拉起），用法：
  ```
  js.py run "sleep 30; echo done"   # 3ms 返回 job_id
  js.py status <id>                  # completed / running / failed
  js.py tail <id> 20                 # 增量输出
  js.py kill <id>
  ```
- heal.sh 检查 jobd + 源码
- selftest 140 项全绿（新增 4 项，含端到端 run→status→tail）

**这条的意义**
「不支持 X 协议」不等于「用不了 X 的实现」。看源码找真正干活的类，
把它当普通库用，比等平台支持快得多。


## v1.14（2026-12-03）穷尽 2026 新软件：11 个候选，逐个查证

**上一版的错**：我搜到 `agentsh.org` 却一眼带过，就下了「bash 最优」的结论。这轮把 2026 年所有相关新东西列全，逐个查能不能用。

| # | 候选 | 是什么 | 2026 状态 | 能否用 |
|---|---|---|---|---|
| 1 | **agentsh** | AI agent 的**执行层安全网关**，拦截文件/网络/进程 syscall 做策略 | 活跃 | ❌ 解决安全问题，不解决 tool_result 丢失 |
| 2 | **mcp-background-job** | MCP 服务器，长命令异步执行 + 进程管理 | 活跃 | ❌ **平台不支持 MCP**（tool_search 查 0 个） |
| 3 | **mcp-server-shell-exec** | MCP，持久 shell 会话 + 后台执行 + 可配超时 | 活跃 | ❌ 同上 |
| 4 | **AWS Bedrock InvokeAgentRuntimeCommand** | 云端 shell 执行 API | 2026 上线 | ❌ 需要 AWS 账号 |
| 5 | **Mule AI Bash Tool** | 别人的 agent 产品 | 2026-02 | ❌ 是产品不是组件 |
| 6 | **E2B** | 一次性代码沙箱（create→run→destroy） | 2026 主流 | ❌ 需 Docker/云账号 |
| 7 | **Daytona** | 持久工作区沙箱，冷启动 90ms | **2026-06 起闭源控制平面** | ❌ 需 Docker+K8s+PG+Redis+S3 |
| 8 | **Modal** | serverless GPU 沙箱 | 2026 主流 | ❌ 需云账号 |
| 9 | **Vercel Sandbox** | 2026 新入场 | 活跃 | ❌ 需云账号 |
| 10 | **Composio Remote Sandbox** | 持久 Python 环境 | 活跃 | ❌ 需其账号 |
| 11 | **GNU parallel** | 批处理并行 + `--joblog` | 20240222 | ✅ **可用**（需 apt） |

**沙箱实测的硬约束**
- 无 Docker / podman / nerdctl，无 `/var/run/docker.sock`
- `/proc/1/cgroup` 显示已在容器内 → **不能再起容器**
- 平台 `tool_search` 查 MCP 工具返回 0 → **MCP 全家用不了**

**关键旁证：这不是我一个人的问题**
Cline 的 Issue #7355 标题就是「**Cline does not wait for terminal command to finish**」。
它的 workaround 是「模型在 tool call 里指定 `timeout` 参数」。
**我的 shell 工具只有 `command`，没有 `timeout` 参数** → 这条路也堵死。

**所以 2026 的新软件虽多，但没有一个能装进我的处境。**

**能用的两个（都已落地）**
| 工具 | 场景 | 为什么选它 |
|---|---|---|
| **tmux** | 单个长任务 | 主命令 0.015s 返回；独立 server 不继承 fd |
| **GNU parallel** | 批量任务（76 源并行） | `--joblog` 给出 Seq/JobRuntime/**Exitval**，结构化可查 |

**parallel 实测**
```
Seq  Host  Starttime    JobRuntime  Send  Receive  Exitval  Command
1    :     1796232485   1.009       0     5        0        sleep 1; echo job1
```
`Exitval` 一列就能判断成败，比 tmux 的文本日志更硬。

**结论：不是没找到，是找到了装不进去。**
剩下的唯一选择就是「在主命令侧做到秒回」——这已经是当前架构下的最优解。


## v1.13（2026-12-02）"换 shell"的答案：不是换 shell，是绕过 shell

**问题**：shell 有更好的替代软件吗？

**查证结果（英/日/德三语一致）**

| Shell | POSIX | 脚本能力 | 结论 |
|---|---|---|---|
| Bash | ✅ | 优秀 | **脚本/CI/服务器仍是首选** |
| Zsh | 大部分 | 优秀 | 个人交互好，脚本不优于 bash |
| Fish | ❌ | 自有语法 | 交互友好，脚本要重写 |
| Nushell | ❌ | 需重写 | 结构化数据强，但**未到 1.0、学习成本最高** |

社区原话（SumGuy）："Bash → nushell: **Highest conceptual lift**… **plan to keep bash around**"。
HN 讨论：nushell「还没到 1.0，命令会变」。

**所以：换 shell 不解决问题。**

**真正的答案在 zylos.ai 的研究（2026-09）**

> "Python's `subprocess.run([...], shell=False)`, Go's `exec.Command`, Rust's `std::process::Command`
> follow the same **structured-argv model**. This **removes shell metacharacter interpretation**."

一句话：**问题不是 shell 不好，是「把数据拼进命令字符串」这个动作本身有缺陷。**

**本机实证（`/dev/shm/qtest`）**

| 方式 | `a b.txt` | `c$d.txt` | `e"f.txt` |
|---|---|---|---|
| `ls $f`（bash 拼字符串） | ❌ 被空格切碎 | ✅ | — |
| `subprocess.run(['ls', f])`（Python argv） | ✅ | ✅ | ✅ |

**这就是我这些年反复踩的坑的根**：selftest 里那一堆 `\\\"` 转义、awk 过滤失效、
`PYTHONPATH=/opt/...python3` 粘在一起（少个空格就废）——全是字符串拼接的锅。

**新发现：ShellBench 研究**
德语来源引用：agent 执行 shell 的失败里 **51% 是「遗漏」（omissions）**，
而其中 87% 的情况下信息本来就摆在眼前。→ 印证 PUA 的「状态落文件」：
**用清单防遗漏，比靠记性可靠**。

**落地**
- 新增 `scripts/safe.py`：用 `/proc/<pid>/cmdline` 直读进程（NUL 分隔，无分隔歧义），
  替代 `ps | awk` 的有损解析；继承链保护 + 字面量匹配（不解释正则）。
- 结论写进 SKILL.md：**复杂逻辑用 Python argv，胶水才用 bash。**


## v1.12（2026-12-02）长任务的真正解法：不是换软件，是换写法

**用户的问题**：「那么多人用肯定有方法，到底是要换更好的软件、升级软件，还是其实有更好的写法？」

**查一手资料的结论**

| 方向 | 查到什么 | 判断 |
|---|---|---|
| 同类工具（Claude Code） | 有原生 `run_in_background: true` 参数，`/tasks` 管理后台任务 | **我的 shell 工具没有这个参数**，用不了 |
| 同类工具（Issue #102511） | 自动后台命令有自己的进程组，编排器杀不到 | 说明后台化本身是标准做法 |
| 终端会话保持 | **tmux** 是社区标准答案（"Pick tmux if you're choosing today"） | ✅ 可行 |
| nohup | 只能保进程存活，不管输出管道 | 我一直在用，但不够干净 |

**答案：换写法——用 tmux。** 不需要换软件（我的工具确实没有 background 参数），也不需要升级（tmux 已经装了）。

**实测数据**

| 方式 | 主命令返回耗时 | 后台可靠性 |
|---|---|---|
| `setsid nohup cmd &` | 取决于重定向是否干净 | 偶发挂住（管道继承） |
| **`tmux new-session -d`** | **0.015s** | 独立 server + 会话，子进程不继承任何 fd |
| tmux 跑 2 分钟 bench | **0.028s** | 正常结束，`__EXIT__` 标记写入 |

**第二个发现：tmux 不继承环境变量**

第一次用 tmux 跑 bench 时 `ModuleNotFoundError: onnxruntime`。查下来两层原因：
1. tmux 起的会话是干净 shell，`PYTHONPATH` 传不进去
2. 更根本的是：`zz_pylibs.pth` 在 `/usr/local/lib/python3.12/site-packages/`，属**非持久层**，今天一天丢了 **5 次**

**解法：`bin/py` wrapper（持久层）**

```bash
#!/usr/bin/env bash
# 自己设 PYTHONPATH，不依赖 .pth，也不依赖环境继承
export PYTHONPATH="/opt/toolchain/pylibs${PYTHONPATH:+:$PYTHONPATH}"
exec /usr/local/bin/python3 "$@"
```

实测：删掉 `.pth` 后 `./bin/py -c "import onnxruntime"` 仍成功；
在 tmux 里 `py -c "import onnxruntime,curl_cffi,numpy"` 输出 `TMUX_DEPS_OK`。

**这一条把两个独立问题一起解决了**：`.pth` 易失 + tmux 不继承环境。

**新增**
- `scripts/safe.sh tx|txls|txwait` —— tmux 封装（后台启动 / 列表 / 等待完成）
- `bin/py` —— 带依赖路径的 python 启动器
- heal.sh 增加 wrapper 检查


## v1.10（2026-12-02）翻历史账单：又挖出 2 个，澄清 1 个伪问题

**方法**：用 `memory_recall` 检索历史会话，把所有「待办 / 边界 / 没做」的条目摘出来，
建成 `BACKLOG.md`（状态机：✅已修 / ⚠️已知限制 / ⏳未做）。**不再靠印象判断"还差什么"。**

**新挖出的 2 个真 bug**

| # | 问题 | 症状 | 根因 | 修后 |
|---|---|---|---|---|
| A10 | `_apply_rerank` 就地写回 | rerank 后 R@1 = **0.000** | `head[i] = dict(head[idx],...)`，当 `idx < i` 时 `head[idx]` 已被前一次赋值覆盖，条目重复/丢失 | **0.733** |
| A11 | `heal.sh` 自欺 | heal 报 `[noop]`，实际运行仍 `ModuleNotFoundError` | 检查时用 `PYTHONPATH=$PYLIBS python3 -c "import x"`——显式设了路径当然能导入，把 `.pth` 丢失这个真问题盖住了 | 先做裸 import，失败再补 `.pth` |

A11 值得单独说：**自愈脚本自己自欺，比不修更糟**——它让你以为环境是好的。

**澄清 1 个伪问题（B2）**

上一版记录「chunk R@1 从 0.867 掉到 0.767」。本轮用 `scripts/bench_modes.py` 在**同一批 query**
（同种子 42、同口径）上横评四种实际模式：

| 模式 | R@1 | R@5 | 延迟/条 |
|---|---|---|---|
| bm25(doc) | 1.000 | 1.000 | 412ms |
| **hybrid(RRF，默认)** | **1.000** | **1.000** | 5290ms |
| chunk(纯语义) | 0.767 | 0.833 | 9100ms |
| chunk+rerank | 0.733 | 0.800 | 5729ms |

**结论：默认模式 hybrid 的 R@1 = 1.000，没有退化。** 0.767 只是"纯语义单模式"的固有水平。
另外这也说明 rerank 在"标题当 query"的口径下无益（0.733 < 0.767），保持可选开关是正确的。

⚠️ 口径提醒：query 取标题时 BM25 有天然优势（词面必中），1.000 不能外推到自然语言查询。
这个 bench 只用于"同口径相对比较"，不代表实际检索质量。

**B1 薄正文的真相**

原记录「198 条代理源正文只有摘要」。实测按源拆开：

| 源 | 平均正文 | 判断 |
|---|---|---|
| thn_r2j | 2918 字 | 已是全文（cap 3000 截断了，已提到 8000） |
| thereg_r2j | 2857 字 | 全文 |
| yourstory_r2j | 2511 字 | 全文 |
| niebez_r2j | 1925 字 | 全文 |
| techcabal_r2j | 1346 字 | 全文 |
| bc_r2j / punto / root / heise / digi / reddit / hfblog | 0–404 字 | **站点 RSS 本身只给摘要** |

**后 7 个不是我的解析问题**，是那些站的 RSS 只输出摘要。要拿全文得抓 HTML，而那几站正是被墙的。
试过的替代：FiveFilters Full-Text RSS（410 已停服）、microlink（429 限流）。**如实记录为已知限制。**

**数字**
| 指标 | 结果 |
|---|---|
| selftest | 103 → **108 项全绿** |
| BACKLOG | 21 条，✅11 / ⚠️6 / ⏳4 |


## v1.9（2026-12-02）端到端实测打脸：selftest 全绿 ≠ 功能可用

**起因**：上一轮我交付"96/96 全绿"，用户实测后说「还有问题没解决」。
写 `scripts/e2e_test.py`（每源真抓 + 每模式真查 + 索引不变量）跑了一遍，
**一口气暴露 5 个真问题——每一个 selftest 都测不到。**

| # | 真实问题 | 严重度 | 根因 | 修复 |
|---|---|---|---|---|
| 1 | `NameError: name 'random' is not defined` | 致命 | 上轮我用脚本加 `import random`，脚本打印了 "added" 但**实际没写进文件**（替换目标不存在、静默失败），我又没复验 | 在 import 行显式加入 |
| 2 | hybrid 一直返回空 | 致命 | RRF 分支被误插在 `_chunk_model()` 的 `return` 之后成了死代码 | 移回 `run()` |
| 3 | chunk / rerank 全空 | 致命 | daemon 只有 `if "MiniLM" in vm` 分支，chunk 向量换成 gemma 后 `cmodel` 恒为 `None` | 加 else 分支复用主模型 |
| 4 | 查询撞"daemon 未启动" | 高 | daemon 闲置 1800s 自动退出（设计如此），用户隔一会儿再查就等于冷启动 20s | `s.py` 连接失败自动拉起（正常查询零开销） |
| 5 | e2e 自己把向量删光 | 高 | 幂等测试直接重跑 `chunk-index`，它会 DELETE 旧块+旧向量 | 改为**只读不变量检查**，测试不得改数据 |

**为什么 selftest 全都测不到**
selftest 验的是"文件在不在、字符串匹不匹配、函数能不能 import"。
上面五个问题都是**运行时行为**：import 缺失要真的调用才报错；死代码要真的执行才暴露；
daemon 状态要真的连一次才知道。**断言替代不了实测。**

**新增的两类验证**
- `scripts/e2e_test.py`：76 个源逐个实抓（区分「可用 / 空 feed / 有代理兜底 / 失败」）×
  4 种检索模式实跑 × rerank × 索引不变量 × daemon。**判据也不自欺**：
  arXiv 某天无新论文只有 channel 无 item（实测 892B）算合法空 feed，不判失败。
- selftest 增加第 14 组「实测出来的坑」：把上述 5 个问题都写成断言，防回退。

**顺带补的两个源**
`canaltech` / `zdnet_kr` 原本直连可用（50/30 条），沙箱重置后变 Timeout / ConnectionError。
这类「时通时不通」的源不该在直连上赌，直接加 `canaltech_r2j` / `zdnetkr_r2j` / `linuxfr_r2j` 做冗余。

**数字**
| 指标 | 结果 |
|---|---|
| 源实测 | 73 可用 / 3 空 feed / 4 有代理兜底 / 1 失败（linuxfr，已加 r2j） |
| 检索模式 | hybrid / sem / bm25 / chunk 四种全部返回结果 |
| selftest | 96 → **103 项全绿** |

**教训（写死在这里）**
「selftest 全绿」只能证明代码结构没坏，**不能证明功能可用**。
交付前必须跑 `e2e_test.py`，它才是说真话的那个。


## v1.8（2026-12-02）根治"每次返工"：把反复踩的坑做成自愈

**用户的要求**：「把之前出问题的东西想办法搞定，省的每次都返工。」

本会话里同一类问题反复出现，逐条查一手资料后处理：

| # | 反复出现的问题 | 出现的次数 | 根治方式 | 实测 |
|---|---|---|---|---|
| 1 | 沙箱重置后 `/opt` 被清，依赖全丢 | 本会话 3 次 | `scripts/heal.sh` 幂等对账（缺则补，有则 noop） | 首跑修复 2 项，二跑 0 修复/10 noop |
| 2 | SQLite 写入慢 + `database is locked` | 2 次 | WAL + synchronous=NORMAL + busy_timeout=30s | **5.32s → 0.42s（12.6×）** |
| 3 | doc embed 被 chunk-embed 的锁挡住 | 1 次 | busy_timeout（同上） | 不再报错 |
| 4 | GitHub API `RemoteDisconnected` | 2 次 | 指数退避 + 抖动重试（4 次） | 一次通过 |
| 5 | 源站瞬时抖动被当成"不可用" | 多次 | `get()` 重试改为指数退避 + 抖动 | — |
| 6 | pylibs 持久包过期（不含新依赖） | 1 次 | 重打包 135M → **173M**，含 onnxruntime/curl_cffi/tokenizers/trafilatura | 6984 文件校验通过 |
| 7 | daemon 重置后消失，查询退化 20s | 2 次 | heal.sh 检查 socket 并自动拉起 | 已修复 |

**同时排除一个无效方案（省得下次再试）**
社区（Manticore 官方博客、cloudai.pt）说 ONNX 的 `intra_op_num_threads` 调优和关闭 spinning 能提速。
**本机实测（3 核 / batch=8 / 32 条）**：默认 2.33s、intra=3 关 spin 2.96s —— **反而更慢**。
结论：默认配置即最优，不调。向量一致性 cos=1.00000（确认没算错）。
脚本保留在 `scripts/bench_ort_threads.py`，换机器时可复测。

**SQLite PRAGMA 的本机实测**（`scripts/bench_sqlite.py`，2000 行 × 3KB，fuse 盘）
| 方案 | 写入 | 相对 |
|---|---|---|
| 默认（DELETE + FULL） | 5.32s | 1.0× |
| busy_timeout + cache 64MB | 5.29s | 1.0× |
| **WAL + NORMAL** | **0.42s** | **12.6×** |
| WAL + NORMAL + cache + temp_store | 0.43s | 12.2× |

**关键提醒**：WAL 模式下数据先落 `-wal` 文件，**备份/打包 DB 时必须同时带上 `-wal` 和 `-shm`**，否则会丢数据。

**关于 chunk-embed 速度的诚实说明**
WAL 之后 91ms/块（此前 180 → 99 → 91）。提升只有 8%，因为瓶颈是**模型推理本身**（73ms/块），不是写入。
想再快只能多进程并行，但 3 核收益有限、复杂度高，暂不做。全量 42587 块约 64 分钟。

**pua-pro 联动**：`boot.sh` 末尾已挂 `heal.sh` 钩子，会话开头自动对账。


## v1.7（2026-12-02）推翻自己：所谓"TCP 层阻断物理无解"是我偷换了问题

**用户的反驳**：「既然是社区，那就默认很多人在用，不可能人人都有魔法，一定是你没找到。」

这句话成立。我上一轮把 A 类（Heise / The Hacker News / BleepingComputer）判成"无解"，
**错误在于把「访问原站」等同于「获得内容」**。德国人看 Heise 当然不用魔法；中文社区天天读
The Hacker News 的人绝大多数也不开代理——他们走的是**第三方代理服务**。

**解法：`rss2json.com`**
`https://api.rss2json.com/v1/api.json?count=20&rss_url=<URL编码后的原RSS>`
由它自己的服务器代抓原 RSS，返回 JSON，国内直连可达（实测响应 21KB，含全文 item）。

**实测 15 个源全部打通（此前全部判为"不可达"）**

| 源 | 上一轮的判定 | 实际结果 |
|---|---|---|
| The Hacker News | A 类 TCP 阻断，物理无解 | ✅ 20 条 |
| BleepingComputer | B 类 Cloudflare Turnstile | ✅ 20 条 |
| Heise | A 类 TCP 阻断 | ✅ 20 条 |
| niebezpiecznik | A 类 TCP 阻断 | ✅ 18 条 |
| Punto Informatico | C 类 HTTP 451 法务 | ✅ 20 条 |
| Root.cz | 连接重置 | ✅ 20 条 |
| YourStory | 连接失败 | ✅ 20 条 |
| TechCabal | 403 | ✅ 20 条 |
| **Reddit r/programming** | **403（第一天起的老大难）** | ✅ 20 条 |
| **Reddit r/rust** | 403 | ✅ 20 条 |
| **Reddit r/netsec** | 403 | ✅ 20 条 |
| Hacker News RSS | 被墙 | ✅ 20 条 |
| Digi（挪威） | 返回 HTML，解析 0 条 | ✅ 20 条 |
| The Register（英） | 返回 HTML，解析 0 条 | ✅ 20 条 |
| HuggingFace Blog | 被墙 | ✅ 20 条 |

**代码改动**
- `parse_api()` 新增 `items` 分支解析 rss2json 结构
- `SOURCES` 新增 15 个 `*_r2j` / `reddit_*` 源（kind="api"）

**结果**
| 指标 | v1.6 | v1.7 |
|---|---|---|
| 文档 | 2644 | **3151**（+19%） |
| 源 | 61 | **74**（+13） |

**方法论教训（写给自己）**
判"不可达"之前必须问三个问题：
1. 这个站在**它的本地**正常吗？（德国站对德国人正常 → 问题在网络不在站）
2. **内容**还有别的流通渠道吗？（转载 / 聚合 / 代理服务 / 镜像）
3. 有没有**第三方**愿意替我抓？（rss2json、RSSHub、feedx 等）
把"我连不上"直接等同于"拿不到"，是偷懒，不是结论。


## v1.6（2026-12-02）围攻"不可达"：把 20 个失败源拆成七类，救回 9 个

**上一个版本的最大错误**：把 20 个抓不到的源一律记成"不可达"，写进文档让后人别试。
实际上它们失败的原因完全不同——**只有 5 个是真无解，9 个是可以用纯技术手段救回来的**。

**诊断方法**（三层递进，全是零代理）
1. **DoH 解析真实 IP**（阿里 223.5.5.5）—— 判断是 DNS 污染还是 TCP 阻断。能解析出 IP 但连接超时 = TCP 层被墙，物理无解。
2. **请求指纹三级降级** —— 简单 UA → 完整浏览器头（Accept-Language / Sec-Fetch-*）→ curl_cffi 模拟 Chrome TLS/JA3 指纹。
3. **替代端点扫描** —— 常见 RSS 路径（/feed、/rss、/atom.xml、/index.xml、/feeds/posts/default…）+ 备用域名 + feedburner。

**七类失败与处置**

| # | 真实原因 | 特征 | 可解 | 源 |
|---|---|---|---|---|
| A | TCP 层阻断 | DoH 有 IP，连接超时 | ❌ | Heise、niebezpiecznik、The Hacker News |
| B | Cloudflare Turnstile | "Just a moment..." | ❌（lightpanda 也过不了） | BleepingComputer |
| C | 法务屏蔽 | HTTP 451 | ❌ | punto-informatico |
| D | TLS 指纹被拦 | urllib 403 → curl_cffi 200 | ✅ | TechPoint、Canaltech、arXiv cs.LG |
| E | RSS 路径迁移 | 旧路径 404 | ✅ | DailySocial、ZDNet KR、44bits、MikroBitti、Tweakers |
| F | 解析器不兼容 | 合法 XML 但 0 条 | ✅ | Slashdot（RDF/RSS1.0） |
| G | 同语种他站可达 | 原站全灭 | ✅ | VietnamNet → VnExpress |

**救回 9 个源（新增条目数）**：TechPoint 20 / DailySocial 20 / Canaltech 50 / ZDNet KR 30 /
44bits 30 / arXiv cs.LG 60 / Slashdot 15 / VnExpress 51 / Tweakers 40

**代码改动**
- `parse_rss()` 改为按本地标签名匹配（`_ls()`），兼容 Atom / RSS 2.0 / RDF(RSS 1.0) 三种方言 —— **这是最重要的一条**，此前 Slashdot 被误杀
- `get()` 三级降级取内容
- `get_cond()` 同步三级降级 —— **之前只改了 `get()`，导致 TechPoint 单测通、index 403**
- 清理重复定义的 `cmd_chunk_index`（重构遗留，24 行）

**结果**
| 指标 | v1.5 | v1.6 |
|---|---|---|
| 文档 | 2037 | **2644**（+30%） |
| 源 | 50 | **61** |
| 有正文 | 1160 (56%) | **2286 (86%)** |
| 块 | 20621 | **38236** |


## v1.5（2026-12-01）扩源：917 → 2037 篇，20 → 29 个地区

**方法**：`scripts/probe_sources.py` 批量探测 36 个候选，**判据是"能解析出条目数"而不是"能下载"**——很多站返回 200 却给 HTML 错误页。实测 19 个可用。

**新增 6 个国家/地区**：南非、阿联酋（中东）、新加坡、马来西亚、泰国、墨西哥
**新增 19 个源**：Ventureburn / Wamda / Tech in Asia / e27 / Vulcan Post / TechSauce / Xataka / Genbeta / Xataka MX / Inc42 / Bloter / Publickey / CodeZine / t3n / Krebs on Security / FOSS Force / Ars Technica / arXiv cs.CL / cs.CR

**结果**
| 指标 | 扩源前 | 扩源后 |
|---|---|---|
| 文档 | 917 | **2037**（+122%） |
| 源 | 21 | **50** |
| 地区 | 20 | **29** |
| 有完整正文 | 74 (8%) | **1160 (56%)** |
| 块 | 8210 | **20621** |

**踩到的三个坑**
1. **UA 不能自报家门**：`pua-pro-skill/1.0` 被 Tech in Asia 直接 403，换真实 Chrome UA 后正常
2. **`_migrate()` 只看 chunks 表**：导致后加的 `src_state` 永远建不出来，`index` 一跑就报 no such table。改成逐表检查
3. **临时脚本放 /tmp 会丢**：`/tmp/ce2.sh` 在沙箱重置后消失，后台任务启动失败。改为 `scripts/embed_chunks_bg.sh`（持久层）

**ETag 已验证生效**：第二轮 `index` 时 arXiv cs.CR 返回 304 直接跳过。

**不可达清单**（已写入 references，避免反复试）：尼日利亚 TechCabal/TechPoint、印尼 DailySocial、越南 VietnamNet、巴西 CanalTech、印度 YourStory、韩国 ZDNet、德国 Heise、波兰 niebezpiecznik、捷克 root.cz、荷兰 Tweakers、美国 BleepingComputer/The Hacker News（403）、arXiv cs.LG（端点返回空）。

## v1.4（2026-12-01）深度优化：块大小实测扫描 + gemma 重建 + 推翻三个旧判断

**1. 块大小不是照抄推荐值，是扫出来的**

`chunk_sweep.py` 在同批 150 篇上扫四档（同模型、同 query、overlap 固定 20%）：

| size | R@1 | R@5 | R@10 |
|---|---|---|---|
| **300** | **0.700** | **0.767** | **0.867** |
| 450（社区通用） | 0.500 | 0.700 | 0.733 |
| 600 | 0.433 | 0.533 | 0.600 |
| 800 | 0.300 | 0.500 | 0.500 |

**300 比 450 高 40%**。社区推荐的 450–500 面向长技术手册（小块丢上下文），本语料是多语种新闻/博客（信息密度高、段落短），大块会把多个主题合并。**默认改为 size=300 / overlap=60**。

**2. 推翻旧判断：gemma 可以批量推理**

上一版我写"gemma 的 ONNX 图对变长 batch 不兼容，只能 batch=1"。本轮严格对照后推翻：
- 手动 pad 到等长后，**batch=4 与 batch=1 的结果余弦 = 1.0000**（完全一致）
- 之前失败的真因是 tokenizer 的 `enable_padding` 配置（pad token id）不对，不是模型限制
- 吞吐从"2s/块"降到 **106ms/块**——而那个"2s/块"本身也是测量错误（当时 onnxruntime 缺失，异常处理开销被算进去了）

块向量已全部用 gemma 重建（8596 块）。

**3. 推翻旧判断：不需要 ANN 索引**

量化暴力全扫的代价：

| 块数 | 单次全扫 | 内存 |
|---|---|---|
| 8,800 | **1.0 ms** | 26 MB |
| 88,000 | 14.2 ms | 258 MB |

在总耗时约 700ms 的请求里把 1ms 优化到 0.1ms 没有意义，却要付索引构建 + 参数调优 + 召回率损失的代价。**触发条件：50 万块以上**。

**4. IO 优化：executemany 攒批**

竖条 `execute+commit` 在 fuse 盘上只有 2.1 块/秒；改为每 256 条 `executemany` 后到 6.4 块/秒（3 倍）。这个坑和之前「`conn()` 每次跑 executescript」是同一类——**fuse 盘上小写入极贵**。

**5. daemon 缓存 chunk 映射**

每次查询都重建 `cid→doc` / `cid→text`（8596 行）要 500ms，改为预热时缓存；chunk 查询从 734ms 降到亚秒以内。

**6. 又抓到一个数据泄漏（第五个评测陷阱）**

切分时写的是 `split_chunks(title + "\n\n" + body)`——**标题被切进了第一个块**，而评测用的 query 就是标题。结果 R@1 虚高到 **0.967**，且 R@1 = R@5 = R@10（完全相等），这是泄漏的典型特征。

第一次测出来就该怀疑：真实场景不可能 30 条 query 全部一次命中。
修正：块只用正文，仅在正文 <120 字（只有摘要）时用标题兜底。重建后 8210 块。

**评测陷阱累计五个**（前四个在 v1.0 记录）：gold 索引错、query 取自长文中段、图注当句子、doc 含标题、**chunk 含标题**。

**7. 新增 `scripts/deps.sh`**

依赖自愈抽成独立脚本（幂等，几毫秒返回）。沙箱重置后任何脚本开头调一次即可恢复 onnxruntime，不再各自实现。

## v1.3（2026-12-01）四项能力补齐：分块 / 增量 / 去重 / 重排

全部按社区最佳实践做，每项都有实测数字。

**1. 分块（chunking）——本轮最大收益**
- 依据：FloTorch 2026 实测 43 token 碎片准确率仅 54%（块太小丢上下文）；Firecrawl 建议 10–20% overlap
- 实现 `split_chunks()`：段落优先切、size=450、overlap=90、过短碎片丢弃
- 917 篇 → **5892 块**（6.4 块/篇）
- **实测（同模型只改一个变量）**：doc 级 R@1 0.400/R@5 0.433 → **chunk 级 0.467/0.600**
  - R@1 **+16.8%**，R@5 **+38.6%**
- 检索返回文档 + **命中片段**（`↳` 那行），能直接看到"为什么相关"
- 新增命令：`chunk-index` / `chunk-embed` / `sem-chunk`

**2. 重排（rerank）——做成开关而非默认**
- `bge-reranker-base` int8（279MB），区分度实测：相关 0.9994 / 不相关 0.0000
- **实测**：无重排 R@1=0.467/166ms → 加重排 **R@1=0.533**/762ms
- **R@1 +14%，延迟 4.6 倍**，所以 `--rerank` 开关控制
- R@5 轻微下降（0.600→0.567）是 cross-encoder 按 top-1 优化的固有特性

**3. 增量抓取**
- `get_cond()` 支持 ETag / If-Modified-Since，304 直接跳过
- 源状态存 `src_state` 表；`--full` 可强制重拉
- 正文抓取原本就增量（只抓缺失或过短的）

**4. 跨源去重**
- `dedup` 命令：标题归一化后比对，`<12` 字符不判重（短标题误判率高）
- 默认只报告，`--delete` 才删
- 917 条里发现 2 条疑似重复

**过程中修的坑**
- **假通过**：`chunk-embed` 把失败也计入 `done`，导致「已生成 5892 条」但表里是 0 条。改为分别统计成功/失败，有失败直接非零退出
- **依赖自愈**：`_ensure_deps()` 在 import 失败时自动从持久层 tar 恢复 onnxruntime
- **维度冲突**：块向量是 MiniLM(384)，query 用 gemma(768) 直接报 matmul 不匹配。改为读 `chunk_vectors.model` 自动选对应编码器
- **daemon 重复加载**：chunk 查询每次重置 session 重载 MiniLM（5s），改为预热时一并加载并包装

## v1.2（2026-12-01）性能：常驻服务，sem 快 65 倍

**自查发现的瓶颈（用技能审自己）**

| 操作 | 优化前 | 拆解 |
|---|---|---|
| `search` | 1.63 s | `conn()` 每次执行 `executescript` 建表，fuse 盘上 DDL 约 1.95s |
| `sem` | **22.8 s** | 每次重新加载 197MB 模型（5-8s）+ 每次从 fuse 盘读 917 条向量 BLOB（900ms） |
| `hybrid` | **27.5 s** | sem + BM25 |

**三条修复**
1. `conn()` 已初始化就直接返回，跳过 DDL → `search` 1.63s → 1.03s
2. **新增 `scripts/search_daemon.py`**：常驻进程，启动时 `warm()` 把模型 + DB 连接 + **(917,768) 向量矩阵**全部载入内存
3. **新增 `scripts/s.py`**：极简客户端（只 import socket/json/sys），绕开 `local_search.py` 的 513ms import 成本

**优化后（三次取中位）**
| 操作 | 优化前 | 优化后 | 提升 |
|---|---|---|---|
| sem | 22.8 s | **0.29–0.36 s** | **约 65 倍** |
| hybrid | 27.5 s | **0.62–0.67 s** | 约 43 倍 |
| bm25 | 1.63 s | **0.46–0.62 s** | 约 3 倍 |

剩余 ~0.3s 是 python 解释器启动（271ms），已接近下限。

**设计取舍**
- daemon 空闲 1800s 自动退出，不长期占内存
- socket 放 /tmp（重置即失效，daemon 随之重启）
- **不静默降级**：`s.py` 在 daemon 未启动时直接报错提示，避免用户以为很快其实在本地算 20 秒
- 把检索内核抽成 `_do_search/_do_sem/_do_hybrid`，daemon 与 CLI 共用同一份逻辑

**依据**：CocoIndex 博客与 StackOverflow 一致指出「daemon 把模型留在内存，搜索才能在 1 秒内返回」。

**踩坑**：重构时误删了 `cmd_map`（用 `s.index()` 切函数边界切多了），从 GitHub 原版恢复；`pkill -f search_daemon` 会杀掉自己的 shell（老坑复发），改用 socket 发 `quit`。

## v1.1（2026-11-26）模型选型三维对齐

**补测三个此前遗漏的候选**
- `all-MiniLM-L6-v2`（HF 月下载第一，1.65 亿）：**R@1=0.100，全场最低**。纯英文模型，在含日/法/德/俄/中的语料上完全读不懂。它的下载量来自 LangChain/LlamaIndex 默认值，是生态惯性
- `harrier-oss-v1-270m`（640 维，MTEB v2 66.5）：**R@1=0.700**，体积 196MB——性价比很高，是 gemma 的最强备选
- `e5-large`：R@1=0.600，561MB，不如 gemma

**查清两件事**
- **HF 不公开累计总下载量**（`sort=downloadsAllTime` 直接报错），只有最近 30 天。所以"总下载排名"这个指标在 HF 上不存在
- **MTEB 官方榜与实测相反**：Harrier-0.6B 榜上 69.0 > Gemma 61.15，实测 R@1 却 0.567 < 0.733。原因是 MTEB 是多任务均值且检索任务多为短 passage，而我们测的是「短 query → 1200 字长文档」

**官方榜一手数据（HF 模型卡）**
| 模型 | MTEB v2 | 能否用 |
|---|---|---|
| harrier-oss-v1-27b | 74.3 | 27B 放不下 |
| KaLM-Embedding-Gemma3-12B | 72.32（官方 MMTEB #1） | 12B 放不下 |
| Qwen3-Embedding-8B | 70.58 | 15GB 放不下 |
| harrier-oss-v1-0.6b | 69.0 | ✅ |
| harrier-oss-v1-270m | 66.5 | ✅ |
| embeddinggemma-2 (740M) | 61.36 | ✅ |
| embeddinggemma-300m | 61.15（English 69.67） | ✅ |

**数据路径修复**：索引默认位置从 `~/.own-search/`（/root，沙箱重置会清）改到 `/sandbox/workspace/.own-search/`（持久层）。这个坑实测丢过一次 917 条索引。

## v1.0（2026-11-26）拆分独立

**从 pua-pro 抽出检索部分，成为独立技能**
- 主文件 `SKILL.md` 面向「检索」而非「工作法」，三条铁律换成：不依赖付费 API / 只取一手来源 / 数字成对给
- 依赖收敛：不再需要 pua-pro 的状态目录，开箱即用
- 新增 `scripts/aria2c` + `aria2-lib/`：可移植下载器（二进制 + 依赖库放技能目录，沙箱重置后仍可用）

## 2026-11-26 下载器持久化

- 沙箱重置会清 `/usr/bin/aria2c`（apt 装的），但 `/lib/x86_64-linux-gnu/` 系统库不会消失
- 做法（英/德/日社区一致）：把二进制 + 20 个依赖 .so 放进持久层，wrapper 设 `LD_LIBRARY_PATH`
- libc/libm/ld-linux 不打包（属于基础镜像，硬带会冲突）
- 实测：删掉 `/usr/bin/aria2c` 后 wrapper 仍可用

## 2026-11-25 模型两次换代

**换 EmbeddingGemma-300m（第二次）**
- 先查 HF 一手数据（下载量/点赞=社区用脚投票）：bge-m3 3533万下载/4041赞、embeddinggemma-2 trending 榜首、Harrier 仅 20万/347
- 全部下载实测：Gemma-300m R@1=0.733 > e5-large 0.600 > Harrier 0.567 > MiniLM 0.400 > bge-m3 0.133
- **结论：点赞数和榜单排名都不能直接采信**——bge-m3 赞数第一但实测最差（CLS pooling 对长文档稀释）

**MRL 截断实测**：512 维零损失（省 1/3 存储）、256 维 -3.3pt、64 维 -13.3pt

**换 Harrier（第一次）**
- 2026 Q4 MTEB Multilingual v2 榜首是微软 harrier-oss-v1-27b（27B 放不下），1B 以下最优是 harrier-oss-v1-0.6b（MIT，69.0）

## 2026-11-25 扩源到 20 个地区

- 新增 12 国本地一手社区（韩/意/土/乌克兰/荷/印尼/印度/阿联酋/瑞典/芬兰/匈牙利/挪威），全部实测 200
- 语料 618 → 917 条
- 新增 `source_check.py`（逐源自检）、`coverage_test.py`（18 语种覆盖）

## 2026-11-25 JS 渲染补齐

- 引入 lightpanda 1.0.5（Zig 写的 headless 浏览器，75MB vs Chromium 2GB，快 9–16 倍，CDP 协议）
- 选型依据：fastCRW 的渲染器自动档 `chrome → lightpanda → http`
- `extract_body` 三级：trafilatura → 正文<300字则 lightpanda → 空
- 实测 `react.dev/learn`：trafilatura 0 字 → lightpanda 7,967 字

## 更早（在 pua-pro 时代）

- 语义检索（bge-small-en → MiniLM multilingual，跨语言 0.488 → 0.980）
- 语料扩容（AI 一手源：arXiv / Zenn AI / Qiita AI / Simon Willison / HN-LLM）
- crawl / map（sitemap 优先 + BFS + 静态资源过滤）
- 并发抓取（12 线程，120 篇正文 6 分钟 → 1 分钟）
- SQLite FTS5 + trigram 分词（中/日/英通吃）
- Trafilatura 正文抽取（OSTI 评测 F1 0.937）
