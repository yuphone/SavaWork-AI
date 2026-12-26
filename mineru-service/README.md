# MinerU 解析服务

随应AI（SavaWork）的独立文档解析服务，专门处理 MinerU 相关内容，与主服务 `server/` 分开部署、分开管理。

## 定位与边界

- 主服务负责资料上传、可见范围判权、解析任务派发，以及解析结果回来后的元素摘要、切片、向量化与入库。
- 本服务只负责领解析任务、下载原文件、调用 MinerU 解析，并把结构化结果回推主服务。
- 主服务与本服务轻量交互：队列只传任务号，不传文件本体；原文件与结果包都走短期签名地址自取（默认 30 分钟、支持 Range 断点续传）。
- 解析吃内存与算力，独立部署后可单独升级、单独换机器、横向扩多个解析节点，不拖垮主服务。
- 本服务不存员工、角色与可见范围，只认任务号与签名地址；判权只认主服务。

## 版本锁定（硬规则）

所有版本全部锁死，不自动更新，防止上游升级后接口、输出格式或模型行为变化，导致与主服务对不上：

- Python、MinerU 本体、解析模型与全部依赖包，逐个写明精确版本号，不用 `>=`、`^`、`~`、`*` 这类范围写法。
- 依赖用 uv 管理，`pyproject.toml` 写精确版本，`uv.lock` 锁文件提交进 Git；部署只按锁文件安装，不临时装最新版。
- 缺失依赖必须同步补进依赖文件与锁文件，不在服务器上单独补装了事。
- 升级走评估流程：先在测试环境换版本，用真实样本文件回归解析结果（版面、表格、图片、公式、页码出处），确认无误后才更新锁文件与本文档版本表，禁止直接在正式环境升级。
- 主服务与本服务之间的任务协议与结果格式同样带版本号（`protocolVersion: 1`），任一侧升级先核对协议版本是否兼容。

当前锁定：Python 3.12.16、MinerU 4.5.4、FastAPI 0.168.4、Uvicorn 0.58.0、Pydantic 2.14.4、
httpx 0.29.0、python-multipart 0.0.37、redis 5.2.1（队列消费新增；选 5.2.1 是为兼容开发机
Redis 服务端 6.0.16——redis-py 6+ 只支持服务端 7.2+，5.2.1 支持服务端 5.0–7.4 且兼容
Python 3.12；Redis 服务端升 7.x 时再评估升客户端）。新增 redis 后首次 `uv sync` 会更新
`uv.lock`，更新后的锁文件必须带回提交。

## 对接流程（正式任务）

接口口径以 `docs/api/internal/parse-service.yaml` 为唯一准绳，实现说明见
`docs/serve/mineru-integration-plan.md`。全流程：

1. 主服务把任务号推入 Redis 队列（约定见下节），资料状态 `pending_parse`。
2. 适配层领任务，带共享密钥头 `X-Parse-Service-Key` 调
   `GET /internal/parse-tasks/{taskId}` 换任务详情与原文件短期签名下载地址。
   详情 404（任务不存在/已取消/资料已删）直接丢弃不解析。
3. 适配层下载原文件到临时目录：Range 断点续传，签名地址过期（401/403/404）
   重新换详情取新地址，下载完校验大小与 SHA-256 哈希，对不上删掉重下。
4. 预检自动选档（沿用 demo 已验证逻辑）：文字版 PDF 图片多升 basic、扫描件
   standard、Office flash、TXT/Markdown 原生解析不进 MinerU；实际档位不超过
   管理员封顶 `tierCeiling` 与本机封顶的较低者，正式任务最高 standard。
   模型档页数超本机护栏直接失败（`PAGE_LIMIT_EXCEEDED`），不强制降 flash 牺牲质量。
5. 调 `POST /internal/parse-tasks/{taskId}/started` 报开始（实际档位与选档原因）；
   主服务回 409 说明任务已被新版本替代，适配层停止并丢弃。
6. 调 MinerU 本体 V1 Tasks 接口解析（原生文本直接转 Markdown）。解析后质量检查：
   正文为空、乱码比例超 2%、每页平均文字不足 20 字判不合格，未到封顶时自动升一档
   重解析一次；升档失败保留首轮结果交付。单任务超时按页数动态算
   （下限 30 分钟、每页预留 30 秒、封顶 2 小时，全部可配置）。
7. 结果规范化打包：`markdown.md`、`structured_content.json`、`middle_json.json`
   （有才带）、`images/`；缺结构化 JSON 时按 Markdown 段落合成最小结构补齐。
   清单逐项记 `fileName/size/sha256`。结果包先落本地记录、再回调，回调丢失巡检可查。
8. 回调任务详情给的 `callbackUrl` 回推结果：成功带结果包短期下载地址与清单，
   主服务自取校验后落库；失败带 `failureCode/failureReason/retryable`。
   回调网络失败或 5xx 退避重试（默认共 3 次），仍失败靠主服务巡检查询兜底。
   回执 `discarded=true` 时清理本地记录与结果包；`alreadyProcessed=true` 不重复处理。
9. 临时原文件处理完必清；结果包与任务记录保留默认 24 小时供巡检换新地址，过期自动清理。
   进程重启后未完成任务记录标失败可重试，主服务巡检重新排队，不卡死。

主服务调用适配层的接口：

- `GET /health`：健康检查（带共享密钥），回报适配层与 MinerU 本体健康、队列积压、
  正在解析数、最近失败；本体或 Redis 不可用时 `ok=false` 并写明 `reason`。
- `GET /tasks/{taskId}`：巡检查询（带共享密钥）。成功任务每次查询都新签发结果包
  下载地址（默认 30 分钟），地址过期经本接口换新；无此任务或结果包已清理返回 404，
  主服务按重试规则重新排队。
- `GET /tasks/{taskId}/result-package?expires=...&token=...`：结果包短期签名地址下载，
  支持 Range 断点续传；签名过期返回 401。带正确 `X-Parse-Service-Key` 头也可直接下载。
- demo 接口保留（`/` 页面、`/api/health`、`/api/parse`、`/api/jobs/{id}`、
  `/api/results/{name}`），正式环境设 `SAVA_MINERU_DEMO_ENABLED=0` 关闭。

## 队列约定（与主服务共同遵守）

- 队列名：`savawork:parse:queue`（可经 `SAVA_MINERU_PARSE_QUEUE` 改，两端必须同步）。
- 主服务用 `LPUSH` 推入；适配层用 `BRPOPLPUSH` 原子移到处理中队列
  `savawork:parse:queue:processing`，处理完 `LREM` 确认。进程崩溃时消息留在
  处理中队列不丢，主服务巡检超时后重新排队（回推幂等，不会重复入库）。
- 消息格式推荐 JSON：`{"taskId": "ing_xxx", "protocolVersion": 1}`；
  适配层同时兼容裸 taskId 字符串。队列只放任务号、不放文件本体与权限信息。
- 格式不合法的毒消息直接确认丢弃并记日志，不堵队列。
- 并发上限 `SAVA_MINERU_WORKER_CONCURRENCY`：GPU 机默认 2、开发机 1；
  满了新消息留在队列排队，不无限制并发打满机器。
- 失败重试由主服务按 `retryable` 决定（共 3 次、退避 1/5 分钟）重新排队，
  适配层不自己无限重试同一条消息。

## 失败归类（契约十项）

不可重试（直接标 failed）：`FILE_CORRUPTED` 文件损坏、`FILE_ENCRYPTED` 文件加密、
`FORMAT_UNSUPPORTED` 格式不支持（白名单 PDF/DOCX/PPTX/XLSX/TXT/MD 之外）、
`FILE_TOO_LARGE` 超大小、`PAGE_LIMIT_EXCEEDED` 超页数护栏。

可重试（主服务自动重试）：`PARSE_TIMEOUT` 超时、`PARSE_SERVICE_UNAVAILABLE` 本体不可用、
`DOWNLOAD_FAILED` 原文件下载失败（含哈希对不上）、`RESOURCE_EXHAUSTED` 资源不足
（如内存耗尽进程被杀、连接被重置，重试须降并发或换大机器）、
`UNKNOWN_INTERNAL` 未知内部错误。`retryable` 字段与代码口径由 `app/failures.py` 统一产出。

几个口径说明：下载前就失败（超大小、格式不支持）回推的 `tier` 占位填 `flash`；
换不到任务详情（主服务不可达、密钥错误）时无从拼回推核对字段，不回调、
只落本地失败记录等主服务巡检回收；解析正文为空且升无可升归 `UNKNOWN_INTERNAL`。

## 配置

复制 `.env.example` 为 `.env` 改值（`.env` 只放服务器、不进 Git），或用 systemd
`EnvironmentFile`/进程环境变量注入（环境变量优先于 `.env`）。同机与独立 GPU 机
只改配置、不改代码：

| 配置 | 同机（开发机/小企业单机） | 独立 GPU 机 |
| --- | --- | --- |
| `SAVA_MINERU_MAIN_SERVICE_URL` | `http://127.0.0.1:8000` | 主服务内网地址 |
| `SAVA_MINERU_REDIS_URL` | `redis://127.0.0.1:6379/0` | 主服务 Redis 内网地址带密码 |
| `SAVA_MINERU_PUBLIC_BASE_URL` | `http://127.0.0.1:8200` | GPU 机内网地址（主服务能访问） |
| `SAVA_MINERU_TIER_CEILING` | `basic`（CPU 小机） | `standard` |
| `SAVA_MINERU_MAX_MODEL_PAGES` | `120` | `1000` |
| `SAVA_MINERU_WORKER_CONCURRENCY` | `1` | `2` |
| `SAVA_MINERU_DEMO_ENABLED` | 联调 `1` | 正式 `0` |

其余配置（共享密钥 `SAVA_MINERU_PARSE_SERVICE_KEY` 必填且与主服务同值、结果包地址
有效期、保留期、文件大小上限、超时、下载/回调次数等）见 `.env.example` 逐项注释。
共享密钥未配置时正式接口一律 401、队列消费不启动（fail-closed），demo 接口可用。

主服务侧对应配置：`PARSE_SERVICE_URL` 指向适配层地址（同机 `http://127.0.0.1:8200`），
任务详情里的 `downloadUrl` 与 `callbackUrl` 须是适配层能访问到的地址
（相对地址适配层会以主服务地址为根补全）。

## 运行与测试

```bash
# 装依赖（按锁文件；新增 redis 后首次 sync 更新 uv.lock 并带回提交）
uv sync
# 起适配层（8200 端口；MinerU 本体 8100 另行启动，见 docs/serve/run-mineru-demo.md）
uv run uvicorn app.main:app --host 127.0.0.1 --port 8200
# 跑测试（mock 主服务、MinerU 与 Redis，不连真实服务）
uv run python -m unittest discover -s tests -v
```

目录结构：`app/config.py` 配置、`app/worker.py` 队列消费、`app/pipeline.py` 任务流水线、
`app/main_client.py` 主服务客户端与下载续传、`app/preflight.py` 预检选档、
`app/mineru_client.py` MinerU V1 客户端、`app/text_native.py` 纯文本原生解析、
`app/result_package.py` 结果打包与质检、`app/task_store.py` 任务记录与签名地址、
`app/failures.py` 失败归类、`app/main.py` 接口入口、`app/demo_page.py` demo 页面。

## 当前状态

正式对接适配层已实现：Redis 队列消费、换详情与签名下载（续传/校验）、预检选档
（双封顶/质检升档/页数护栏）、结果打包与短期地址下载（Range）、回调回推、
巡检查询、健康检查、失败十项归类、临时文件清理与超时控制；demo 页面功能保留。
单元测试覆盖队列消费、下载续传、失败归类、回调、巡检与全流程（mock 外部服务）。
待联调验证：与主服务真实队列/内部接口/回调全链路、开发机 CPU 小文件、
GPU 机大文件与扫描件（见 `docs/serve/mineru-integration-plan.md` 第十节验证清单）。

## 依据文档

- [MinerU 主服务对接实现说明](../docs/serve/mineru-integration-plan.md)：流程、部署两种跑法与拍板结果。
- [内部接口契约](../docs/api/internal/parse-service.yaml)：主服务与适配层接口唯一准绳。
- [MinerU 独立解析服务实现说明](../docs/serve/mineru-plan.md)：八项拍板与版本锁定。
- [内部数据检索架构](../docs/serve/retrieval-arch.md) 第 2 节：文档解析与多模态元素、MinerU 集成方式。
- [知识库/资料域实现说明](../docs/serve/knowledge-plan.md)：资料上传、待解析状态与判权口径。
