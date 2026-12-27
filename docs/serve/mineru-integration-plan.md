# MinerU 主服务对接实现说明

状态：草案，待逐项评审拍板后动代码。
依据：`docs/serve/mineru-plan.md`（八项已拍板）、`docs/serve/run-mineru-gpu.md`（GPU 实测基准）、
`docs/serve/knowledge-plan.md`（资料域与 pending_parse）、`docs/serve/retrieval-arch.md`（元素摘要与双表示）。

MinerU 独立服务与页面 demo 已验证通过：TXT/Markdown 原生解析、Word flash 约 2.6 秒、
494 页文字版 PDF basic GPU 约 3.5 分钟、扫描件 standard 约 4.4 分钟。
本期把 demo 的适配层改造成正式对接：主服务派任务、解析服务领任务解析、结果回推入库。

## 一、目标与范围

1. 资料上传后自动进入解析：`pending_parse -> processing -> ready / failed`，员工不用手动触发。
2. 解析结果落主服务：Markdown、结构化 JSON、表格、图片与页码位置保存为元素，
   为后续切片、向量化、混合召回做准备。
3. 图片与表格生成摘要供检索，原件保留供引用核对（双表示）。
4. 失败可重试、可追溯；解析慢或崩溃不拖垮主服务。

不在本期：切片策略、Embedding、Milvus、Neo4j、混合召回、重排序、带出处回答、
语义缓存。属知识库检索接入后续批次，本文档只定解析结果交接与落库。

## 二、总体流程

```
桌面端上传资料
  -> 主服务存原文件、判权、写 documents 与 ingestion_tasks（pending_parse）
  -> 主服务把 taskId 推入 Redis 队列 savawork:parse:queue
  -> mineru-service 适配层领任务，向主服务内部接口换任务详情与签名下载地址
  -> 适配层下载原文件到临时目录，预检自动选档，调 MinerU 本体解析
  -> 适配层打包结果（Markdown/JSON/表格/图片+清单哈希），回调主服务
  -> 主服务校验 taskId/版本/哈希，落元素与文件，生成图片表格摘要，状态 ready
  -> 失败按规则重试或标 failed；主服务巡检回收超时未回推任务
```

## 三、接口契约

协议版本 `protocolVersion: 1`，任一侧升级先核对兼容。
内部接口只走内网加共享密钥鉴权（请求头 `X-Parse-Service-Key`），密钥只放服务器环境配置。

### 3.1 主服务内部接口（解析服务调用）

- `GET /internal/parse-tasks/{taskId}`：换任务详情。
  出参：documentId、documentVersion、contentHash、fileName、fileType、fileSize、
  tierCeiling（管理员封顶档位）、downloadUrl（短期签名，默认 30 分钟）、callbackUrl。
- `POST /internal/parse-tasks/{taskId}/started`：报开始，状态改 processing，记开始时间与实际档位。
- `POST /internal/parse-tasks/{taskId}/result`：回推结果。
  入参：status（succeeded/failed）、failureCode、failureReason、tier、mineruVersion、
  pageCount、elementCount、durationMs、resultPackage（清单：文件名、大小、哈希）与结果包上传方式。
- `GET /internal/parse-tasks/{taskId}` 同时供巡检查询：主服务超时未收到回调时，
  主动向解析服务查询结果（解析服务提供 `GET /tasks/{taskId}`），查到结果按回推同一路径入库。

结果包传递已拍板 B：解析服务提供短期下载地址（默认 30 分钟可配置）主服务自取，下载支持 Range 断点续传，地址过期巡检时重新换取。

### 3.2 解析服务接口（主服务调用）

- `GET /health`：适配层与 MinerU 本体健康、队列积压、最近失败。
- `GET /tasks/{taskId}`：巡检查询任务状态与结果地址。
- 页面 demo 接口保留但只在内网测试环境开启，正式环境关闭。

### 3.3 幂等与防串包

- 同一 taskId 重复回推，主服务只认第一次成功结果，后续直接返回已处理。
- 回推逐项核对 documentId、documentVersion、contentHash，对不上拒绝并记审计。
- 资料更新新版本产生新任务；旧任务迟到回推直接丢弃，不覆盖新版。
- 资料已逻辑删除时回推结果丢弃，不复活已删资料。

## 四、状态、重试与巡检

- 状态：`pending_parse -> processing -> ready / failed`，沿用知识库域口径。
- 自动重试 2 次共 3 次，退避 1 分钟、5 分钟；单任务超时按页数动态计算、封顶 2 小时，
  超时按临时故障重试。数字全部可配置。
- 不可重试：文件损坏、加密、格式不支持、超大小。直接 failed 并写明原因。
- 主服务巡检每分钟扫 processing 超时任务：先向解析服务查询结果，
  查不到按重试规则重新排队或标 failed，不让资料卡死在解析中。
- 管理员可手动重新处理 failed 资料，不限次数，产生新任务。
- 并发上限按部署机器定（GPU 机器默认同时 2 个，开发机 1 个），超出在队列排队。

## 五、解析与质量检查

- 预检自动选档沿用 demo 已验证逻辑：文字版 PDF 图片多升 basic、扫描件 standard、
  Office flash、TXT/Markdown 原生解析不进 MinerU；管理员封顶档位生效。
- 不强制 flash 牺牲质量（2026-12-26 拍板）。
- 质量检查：解析后文字量过少、乱码比例高、表格丢失时自动升一档重解析一次，
  实际档位与升档原因记审计。
- 页数护栏：模型档默认上限按部署机器配置（GPU 机器 1000 页，开发机 120 页），
  超限标 failed 并提示拆分，不硬跑拖死机器。

## 六、结果落库与元素摘要

- 结果文件存主服务文件存储：markdown.md、structured_content.json、middle_json.json、images/。
  存储路径按 documentId/documentVersion 分目录，逻辑删除同步清理策略沿用资料域。
- 元素落库：按 structured_content 拆元素（标题、段落、表格、图片、公式），
  每元素记页码、版面位置、所属章节、原文与文件引用，供后续切片与引用校验。
- 表格摘要：每张表生成一句话摘要（表名、行列规模、关键字段），摘要供检索、原表供引用。
- 图片摘要：每张图过视觉模型，生成画的是什么、图上文字、引脚线/箭头指向、
  圆圈序号与正文解释对应关系；摘要供检索、原图供引用核对。
  图注空泛（如「整机及部件示意」）不能单独作为检索依据。
- 摘要生成用公司指定模型；未配置时元素先落库、摘要标待生成，不阻塞 ready 状态。
  摘要生成时机已拍板 B：先 ready、摘要后台异步补；资料库徽标与问答不完整提示双透明，避免用户误认检索不稳定。
- 摘要进度对客户端可见：资料带 summary_status（pending/generating/done/failed）与已完成/总数，
  资料库列表显示「摘要生成中 x/y」徽标，生成完徽标消失；摘要未完成时资料可看可下载，
  问答检索只用已生成部分，不冒充完整；问答用到摘要未完成资料时，回答下明示「该资料图片/表格摘要生成中，回答可能不完整」。

## 七、数据库变更（增量 SQL，先评审后执行）

- `ingestion_tasks` 补字段：tier、mineru_version、page_count、element_count、
  duration_ms、attempt_count、started_at、finished_at、failure_code。
- 新增元素表 `document_elements`：document_id、document_version、element_type、
  page_no、section_path、content、summary、file_ref、position_json、逻辑删除与审计字段。
- 每表每字段 COMMENT，增量 SQL 文件 `docs/sql/006_parse.sql`，本地先行、Git 同步服务器执行。

## 八、安全与审计

- 解析服务不接触员工账号与可见范围，只认任务号与签名地址；地址短期有效。
- 可执行文件与隔离文件不进解析队列；解析只读内容，不执行宏与脚本。
- 内部接口共享密钥鉴权，密钥不进 Git、不贴聊天；MinerU 本体只监听本机或内网。
- 每次解析记审计：任务、资料、版本、档位、MinerU 版本、耗时、结果与失败原因。
- 无权资料解析结果不进任何无权上下文，判权口径沿用知识库域。

- 元素表容量与防瓶颈：普通制度文档几百个元素，494 页大部头约一万个元素量级；
  中小企业一万份资料平均两百元素约两百万行，MySQL 单表无压力。查询一律按
  资料 ID / 元素 ID 走索引点查，不做全表扫描；图片存文件路径不存 BLOB，向量存
  Milvus 不进 MySQL；正文大字段与索引分离。资料量到十万份、元素数千万行时，
  按资料 ID 哈希分区或分表，旧版本元素定期归档清理，表结构预留分区键。

## 八点五、两种部署跑法与配置（同机 / 独立 GPU 机）

解析服务独立部署，两种跑法共用同一套代码与任务协议，切换只改配置、不改代码。

### 跑法一：与主服务同机（当前开发机 / 小企业单机）

- 主服务、MinerU 本体（8100）、适配层（8200）同在一台服务器，全部只监听 127.0.0.1。
- 主服务配置：`PARSE_SERVICE_URL=http://127.0.0.1:8200`，回调地址
  `PARSE_CALLBACK_URL=http://127.0.0.1:8000/internal/parse/callback`。
- 文件签名下载与结果下载都走本机回环地址，不出服务器。
- 档位封顶按机器算力设：CPU 小机 `SAVA_MINERU_TIER_CEILING=basic`、
  `SAVA_MINERU_MAX_MODEL_PAGES=120`；同机带 GPU 时可放宽到 standard 与更大页数。
- 适合：开发联调、小企业资料量不大、一台带 GPU 的服务器跑全部。

### 跑法二：解析服务单独 GPU 服务器（资料量大 / 扫描件多）

- 主服务在应用服务器，MinerU 本体与适配层在 GPU 服务器，两机走内网（同 VPC 或专线/VPN），
  适配层 8200 只对主服务内网 IP 放行，不开公网；MinerU 本体 8100 仍只监听 GPU 机本机。
- 主服务配置改两处：`PARSE_SERVICE_URL=http://<GPU机内网IP>:8200`，
  文件签名下载地址的域名/IP 换成主服务内网地址（解析服务能访问到即可）。
- GPU 机适配层配置：`SAVA_MINERU_TIER_CEILING=standard`、
  `SAVA_MINERU_MAX_MODEL_PAGES=1000`，回调地址指向主服务内网
  `http://<主服务内网IP>:8000/internal/parse/callback`；系统需装 libvulkan1 启用 GPU。
- Redis 队列仍在主服务侧，GPU 机适配层连主服务 Redis 领任务（内网、带密码）。
- 适合：大文件与扫描件多、解析不能抢主服务算力、后续加多台解析节点横向扩。

### 从同机切到独立 GPU 机的步骤

1. GPU 机按 `run-mineru-gpu.md` 装好本体与适配层，健康检查与 demo 小文件先验通。
2. 主服务改 `PARSE_SERVICE_URL` 与签名下载地址域名，重启主服务；旧同机解析服务先停新任务。
3. 上传一份真实文件验证全链路（派任务、下载、解析、回调、落库），再停掉同机解析服务。
4. 回滚：配置改回 127.0.0.1 重启即可，任务协议不变、无数据迁移。

## 九、拍板结果（四项已全部定完）

1. 结果包传递：已拍板 B，短期下载地址（默认 30 分钟）主服务自取，支持 Range 断点续传。
2. 图片/表格摘要时机：已拍板 B，先 ready 后台异步补，配资料库徽标与问答不完整提示。
3. 开发期联调落点：已拍板 A，开发机 CPU 小文件跑通全流程，GPU 机器只做大文件验证。
4. 元素表本期是否建：已拍板 A，本期建 document_elements 并落库；文件更新整批换版、未改元素哈希复用摘要，容量与分区预留见第六节。

## 十、验证清单

1. 上传 PDF 制度文件，状态依次走待解析、解析中、就绪，元素与页码正确。
2. Word、PPT、Excel、TXT、Markdown 各一份，表格不拍扁、图片不丢失。
3. 扫描件与图文说明书，standard 解析、图片摘要生成、原图可引用。
4. 解析中重启解析服务，任务自动重试或标失败，不卡死、不重复入库。
5. 资料更新新版本后旧任务迟到回推被丢弃；资料删除后回推被丢弃。
6. 损坏、加密、超大文件分别标失败并写明原因；管理员手动重新处理可用。
7. 无权员工列表、详情、下载都看不到该资料。
8. 断开 MinerU 本体，健康检查报错明确，主服务聊天与资料管理不受影响。

## 十一、契约与 SQL 评审五项拍板（2026-12-26）

契约增量（`docs/api/paths/knowledge.yaml`、`docs/api/openapi.yaml`、
`docs/api/internal/parse-service.yaml`）与 `docs/sql/006_parse.sql` 起草后
逐项评审，五项全部定完：

1. 内部接口放法：同意单独放 `docs/api/internal/parse-service.yaml`，不进
   对外契约，只走内网与共享密钥，前端类型不由它生成。
2. 只补摘要：同意保留 reprocess 的 `scope=summary`，资料已解析时只对
   图片与表格元素重新生成摘要，不整份重解析（`scope` 缺省 `parse`，
   另有 `both`）。
3. 解析状态可见范围：`GET /documents/{documentId}/parse-status` 接口按
   可见权限放行（管理员或对该资料有可见权限的员工，无权返回 404）；
   但企业资料库入口只有管理员，普通员工到不了该页面，列表徽标与详情
   实际只有管理员看得到，普通员工靠聊天回答下的「摘要生成中，回答
   可能不完整」提示知悉。接口口径保留，以备后续员工端资料入口。
4. 失败代码十项：不可重试五项——`FILE_CORRUPTED` 文件损坏、
   `FILE_ENCRYPTED` 文件加密、`FORMAT_UNSUPPORTED` 格式不支持、
   `FILE_TOO_LARGE` 超大小、`PAGE_LIMIT_EXCEEDED` 超页数护栏；可重试
   五项——`PARSE_TIMEOUT` 超时、`PARSE_SERVICE_UNAVAILABLE` 本体不可用、
   `DOWNLOAD_FAILED` 原文件下载失败、`RESOURCE_EXHAUSTED` 资源不足
   （如内存被杀，重试须降并发或换大机器）、`UNKNOWN_INTERNAL` 未知
   内部错误（兜底，可重试一次）。模型未配置不归解析失败，属摘要阶段。
5. 存量已 ready 资料：对接代码上线后自动排队补一轮，不用人工逐份——
   有元素补摘要、无元素先重解析再补。006 存量修正不再把其摘要状态
   置 `done`，保持 `pending`、总数为 0 待自动补齐；修正带幂等护栏
   （总数为 0 且元素数/解析完成时间为空才置 `pending`），重复执行
   006 不会把已补完的 `done` 改回 `pending`。执行后核对
   `ready_pending_count` 应等于存量 ready 资料数，补完后自然归零。

## 十二、待办（2026-12-27）

- 摘要 worker 批次内复查删除状态：当前每轮最多取 20 个待摘要元素，
  循环内不复查资料 `deleted_at`；资料在摘要生成中被删除（进回收站）
  后，本批次剩余元素仍会继续逐个生成并回写摘要，浪费 GPU 算力。
  需改为批次内逐元素生成前复查删除状态，已删资料的元素直接跳过。
  下一批次取元素时已有 `deleted_at` 过滤，不受影响。
