# 知识库/资料域实现说明

先文档后代码：本文档评审确认、第十节八条已拍板，契约小改与增量 SQL 先行，执行后再动代码。契约与建表已先行，本文档写清本期怎么做、哪里对不上要先补、前端怎么接、怎么测。

依据文件：

- 接口契约：`docs/api/paths/knowledge.yaml`（6 个路径、9 个接口）
- 建表 SQL：`docs/sql/001_init.sql` 第 105 行 `files`、第 208 行 `document_categories`、第 222 行 `document_families`、第 236 行 `documents`、第 264 行 `document_versions`、第 282 行 `document_visibility_roles`、第 297 行 `document_visibility_users`、第 312 行 `document_elements`、第 337 行 `document_chunks`、第 367 行 `ingestion_tasks`，及第 147 行 `role_members`、第 183 行 `access_grants`、第 730 行 `audit_logs`
- 检索专题：`docs/serve/retrieval-arch.md`（MinerU 解析、元素摘要、切片、Milvus/Neo4j、混合检索与测评的完整方案）
- 权限域已实现：`server/app/modules/permissions/`（部门角色、员工、申请审批、个人授权），实现说明 `docs/serve/permissions-plan.md`
- 服务端骨架：`server/app/modules/knowledge/` 四文件目前为空占位，路由已在 `server/app/main.py` 第 235 行挂到 `/api/v1`
- 前端现状：`client/desktop/src/renderer/features/admin/AdminPage.vue` 企业资料库子页面（第 203 行起逻辑、第 1292 行起模板），目前全部是演示数据；管人、权限审批已接真实接口


> 澄清（2026-12-25）：可执行文件的原意场景是员工在聊天框发送可执行文件询问（这是什么、是否有害、代码逻辑如何），须允许发送，系统只以文本方式解读内容、绝不执行；不是管理员把可执行文件上传进知识库。知识库一期管理员上传与更新版本在前端只允许六类：TXT（.txt）、Word（.doc/.docx）、PPT（.ppt/.pptx）、PDF（.pdf）、Excel（.xls/.xlsx）、Markdown（.md/.markdown），选文件 accept 加提交前逐个校验扩展名，不合规逐个提示失败可叉掉。服务端暂不改白名单（契约仍格式不限），其可执行识别与隔离（`files.quarantined=1`）只作防改后缀冒充文档的兜底，不作为知识库收可执行文件的入口；下文「格式不限、可执行隔离」均按此口径理解。

## 一、目标与范围

本期只做资料管理，不涉及大模型，解决六件事：

1. 上传资料：管理员上传原文件，必须选可见范围，可选分类；文件落文件存储，元数据落 MySQL。
2. 可见范围四档：`company` 全公司、`roles` 指定部门角色、`users` 指定人、`admin_only` 仅管理员。上传时必选，之后可改，改完立即按新范围判权。
3. 资料列表与详情：管理员列表支持状态、分类、可见范围筛选与名称搜索，页码分页；详情管理员或有可见权限的员工可看，无权返回 404 不暴露存在。
4. 更新版本：上传新文件替换内容，版本号加一，旧版本逻辑保留可追溯。
5. 逻辑删除、回收站与重新处理：删除只打标记进回收站保留 30 天，用户与 AI 不可见不可检索，保留期内可恢复或手动物理删除、期满自动物理删除（口径见 `docs/serve/recycle-bin-plan.md`）；重新处理把资料重新排入解析队列。
6. 下载原文件：管理员或有可见权限的员工可下载，下载记审计含来源端。

明确不在本期范围（大模型相关，后期先写部署文档、去 GPU 服务器部署大模型/Embedding/重排序模型，再接代码）：

- MinerU 解析服务与 MCP 管道、表格/图片元素摘要、切片（`document_elements`、`document_chunks` 本期不写数据）。
- Embedding 向量化、Milvus 向量索引、Neo4j 图谱、BM25、混合检索、重排序、语义缓存。
- 聊天问答引用资料、无权内容不进上下文的检索过滤（聊天域，本期只把判权口径定死并在详情/下载上先行验证）。
- 音视频、代码文件解析与数据源自动同步（共享盘、飞书钉钉），检索专题已定后期补充。
- 版本族生效/废止判定（`document_families`、`effective_at`、`deprecated_at`、`is_current_version` 本期只留表不启用，见第四节）。

上传后处理状态已拍板（第十节第 1 条）：契约状态枚举增加 `pending_parse`（待解析）一档——本期上传完成状态为待解析，表示原文件已入库可管理、可下载，但还没解析向量化、不能被问答引用；后期解析流水线接上后，待解析 → processing（解析中）→ ready（可引用）/ failed（失败）。这样状态不撒谎：不把没解析的资料标成 ready，也不让它永远卡在 processing 像处理卡死。`ingestion_tasks` 本期就写一条 parse 任务排队（queued），后期消费端接上直接消费，不用回头补数据。

## 二、接口清单

全部挂 `/api/v1`，成功直接返回数据，出错统一 Error（code/message/requestId/details），字段小驼峰，ID 字符串，时间 ISO 8601 带时区。列表页码分页：page 从 1 开始，pageSize 可选 10/20/30/50/100 默认 10，响应 items/total/page/pageSize。

| 方法 | 路径 | 权限 | 说明 | 成功响应 |
| --- | --- | --- | --- | --- |
| GET | /documents | 管理员 | 资料列表，status/category/visibilityType 筛选、keyword 名称搜索，分页 | 200 分页 Document |
| POST | /documents | 管理员 | 上传资料，multipart：file + visibility（JSON 字符串）必填，category 可选；格式不限，单文件上限 200MB，可执行文件隔离存放不执行 | 201 Document；未选范围/超大小 400 |
| GET | /documents/categories | 管理员 | 已有分类去重列表，供上传与筛选选择 | 200 {items: string[]} |
| GET | /documents/{documentId} | 登录用户判权 | 资料详情，无权 404 不暴露存在 | 200 Document；无权或不存在 404 |
| PATCH | /documents/{documentId} | 管理员 | 改名称、分类、可见范围 | 200 Document；不存在 404 |
| DELETE | /documents/{documentId} | 管理员 | 逻辑删除进回收站保留 30 天 | 204；不存在 404 |
| GET | /documents/recycle-bin | 管理员 | 回收站列表，分页，带到期与剩余天数 | 200 分页 RecycleBinDocument |
| POST | /documents/{documentId}/restore | 管理员 | 恢复回收站资料，名单一并恢复、任务不复活 | 200 Document；不存在 404；未删除 409 |
| DELETE | /documents/{documentId}/purge | 管理员 | 手动立即物理删除回收站资料 | 204；不存在 404；未删除 409 |
| PUT | /documents/{documentId}/content | 管理员 | 上传新文件更新版本，版本号加一 | 200 Document；不存在 404 |
| POST | /documents/{documentId}/reprocess | 管理员 | 重新处理，状态回待解析/处理中 | 200 Document；处理中重复触发 409 |
| GET | /documents/{documentId}/download | 登录用户判权 | 下载当前版本原文件，记审计 | 200 文件流；无权或不存在 404 |

鉴权口径：未登录或令牌无效 401；已登录但不是管理员调管理员接口 403；详情与下载不分管理员/员工，统一走判权（第五节），无权一律 404，与不存在同响应，不暴露资料存在。复用账号域 `get_current_user` 与权限域管理员校验依赖（以数据库当前 role/status 判权，不信令牌旧值）。

主要出入参结构（契约 schema）：

- VisibilityScope：type（company/roles/users/admin_only）；type=roles 时 roleIds 必填非空；type=users 时 userIds 必填非空；company/admin_only 不带名单，带了也忽略并清空旧名单。
- Document：id、name、size、category、status（pending_parse/processing/ready/failed）、failureReason、chunkCount、version、visibility、uploadedBy{id,name}、uploadedAt、updatedAt、platform。
- 上传 visibility 是 multipart 里的 JSON 字符串（如 `{"type":"roles","roleIds":["rol_..."]}`），服务端解析失败按 400 处理并在 details 指出问题。

## 三、业务规则逐条

### 上传与文件校验

1. 上传必选可见范围，不选、选 roles/users 但名单为空、名单里有不存在或已删除的角色/已注销员工，整单 400 并在 details 指出问题 ID，不入库。指定人名单里含停用员工允许（恢复后生效），与权限域成员口径一致。
2. 格式不限、单文件上限 200MB（第十节第 2 条拍板），前后端双重校验大小，超限 400。服务端仍查真实内容识别可执行文件（扩展名加文件头魔数，如 PE/ELF/Mach-O/脚本头），识别结果只决定是否隔离，不因格式陌生拒绝；解析阶段 MinerU 再逐格式适配。本期不引入新依赖，用标准库实现识别。
3. 可执行文件（exe、dll、sh、bat、msi、jar 等及魔数命中可执行格式）隔离存放、不执行（第十节第 2 条拍板）：资料记录照常创建，文件落存储隔离区，`files.quarantined=1`，不排解析任务、不进问答引用，服务端任何环节不执行它；下载仍按可见范围判权并记审计，审计标注隔离文件。
4. 资料名称取上传文件名（含扩展名），去路径分隔符与首尾空格；同名资料允许并存，靠 id 区分，不做名称唯一。内容哈希 sha256 落 `files.sha256` 与 `documents.content_hash`，重复内容允许重复上传、各自独立记录与范围，不做物理去重（第十节第 4 条拍板）。
5. 上传成功同一事务落四处：`files` 一行（category=document，可执行文件 quarantined=1）、`documents` 一行、`document_versions` 第一版一行、可见名单行（roles/users 时）、`ingestion_tasks` 一条 parse 排队任务（隔离文件不排），并写审计。文件本体先落存储再写库，写库失败删掉刚落的文件，不留孤儿文件。
6. 上传后状态为 pending_parse 待解析（第十节第 1 条拍板）；chunkCount 本期恒为 0（无切片），failureReason 本期为空。

### 可见范围与判权

7. 可见范围四档互斥，一份资料同一时刻只有一档。roles 档可多选部门角色（任一角色成员可见），users 档可多选指定人；不能 roles 与 users 混选，也不能 admin_only 再叠加角色——管理员本来就能看全部资料。前端演示版「财务部 / 高管」是多角色同档，属 roles 档；演示版把全公司、各角色、仅管理员放同一多选框，联调时改为四档单选加名单多选（第七节）。
8. 改可见范围（PATCH 带 visibility）整体替换名单：旧名单行逻辑删除、新名单行插入，曾删后加回的复活旧行（唯一键不含 deleted_at，与权限域成员关系同口径）。改范围立即生效，详情/下载下一次请求即按新范围判权；后期同步 Milvus/Neo4j/缓存，同步失败进重试队列，本期无派生索引只改 MySQL。
9. 判权口径（详情、下载共用，后期检索过滤同口径）：管理员全可见；company 全体在职员工可见；roles 档员工所属任一未删除部门角色在名单内可见（角色被删后名单记录保留但不再匹配任何人）；users 档员工本人在名单内可见；admin_only 员工不可见。个人授权（access_grants）叠加判权（第十节第 3 条拍板）：有未撤销未到期、target_type=document 且 target_id 指向本资料的授权即可见可下载，包括 admin_only 资料，否则批准了也看不了，申请流程走不通。
10. 无权与不存在同为 404，响应体一致；列表接口仅管理员，员工没有资料列表入口，接触资料只经问答出处、详情与下载，不暴露全公司文档名。

### 分类

11. 分类是自由文本：上传或修改时填写即建（`document_categories` 按名称找、没有就新建），去首尾空格，长度上限 100（库表 varchar(100)）。分类列表接口返回未删除资料实际用到的分类去重并按名称排序；没人用的空分类不展示。分类改名、删除、排序本期不做（契约无接口），写错分类改资料的 category 即可。清空分类口径：PATCH category 传空字符串清空、不传不动（第十节第 6 条拍板）。

### 版本

12. 更新版本（PUT content）：新文件走与上传相同校验，`document_versions` 新增一行 version_no 加一，`documents.current_version_id` 指向新版，状态回待解析并新排一条 parse 任务，旧版本行与旧文件逻辑保留可追溯。下载永远下当前版本（本期即最新上传版）；后期解析流水线接上后，问答引用在新版 ready 前继续用旧版、ready 后原子切换，检索版本与下载版本的区分在解析阶段实现，本期 current_version_id 只表达最新版。
13. 更新版本时资料名称与文件类型都可换，名称随新文件变（第十节第 5 条拍板），下载文件名用新资料名。版本号 version 出参取当前版本 version_no，从 1 起。
14. 版本族、生效/废止时间本期不启用：family_id、effective_at、deprecated_at、is_current_version 留空/默认值，不出现在接口里。同一制度多份文件并存时靠管理员删旧留新；版本冲突默认最新有效版的完整机制随检索阶段做。

### 删除、回收站与重新处理

15. 删除是逻辑删除进回收站：`documents` 打 deleted_at，可见名单行一并逻辑删除，`ingestion_tasks` 未完成任务一并逻辑删除；版本行与原文件保留 30 天（`DOCUMENT_RECYCLE_RETENTION_DAYS` 可配置）。删除后列表、详情、下载全部不可见（详情/下载 404），后期同步向量与图墓碑。保留期内管理员可恢复（可见名单随删除一并删的行一并复活、删除前已移出的不复活，任务不复活，处理中状态回待解析）或手动立即物理删除；期满后台巡检自动物理删除。物理删除范围：全部版本原文件与解析产物磁盘文件、`document_elements`、`document_versions`、可见名单、`ingestion_tasks`、`files` 记录与 `documents` 本行，审计与申请/授权记录保留；先删磁盘文件全部成功才删库记录，失败不丢记录可重试。完整口径见 `docs/serve/recycle-bin-plan.md`。指向该资料的个人授权与待审批申请保留：批准时校验资料已删返回 409（物理删除后同口径），已有授权因资料已删自然失效（第十节第 8 条拍板），恢复后申请可批准、授权重新生效。重复删除返回 404；未删除资料恢复或物理删除返回 409。
16. 重新处理：把状态置回待解析（拍板后口径）并新排一条 parse 任务，旧任务保留。已在待解析且已有排队任务时重复触发返回 409 说明已在队列；后期 processing 执行中同样 409。failed 资料重新处理清 failureReason。本期没有消费端，重新处理只是重新排队，前端文案须说清「已排队，解析服务接入后处理」，不假装处理完成。

### 列表、详情与下载

17. 列表仅管理员，默认按 updatedAt 倒序；keyword 对资料名称模糊匹配；status、category、visibilityType 三个筛选可组合；已删除不出现。分页口径与权限域一致。列表每行带可见范围完整结构（含 roleIds/userIds），前端按角色/员工名单映射展示名，角色已删显示「已删除角色」不报错。
18. 下载走鉴权后文件流：服务端读存储文件以附件形式返回，文件名用资料名称，中文文件名按 RFC 5987 编码；Content-Type 用落库 mime_type。下载记审计（含来源端、资料 id、版本号）。存储文件丢失或不可读返回 500 并记日志，不返回空文件。临时链接方案（对象存储预签名）等 S3 接入时再做，本期直出文件流。
19. size 出参取当前版本文件大小，uploadedBy 取上传人 id 与当前姓名（上传人改名后展示新名），uploadedAt 取资料创建时间，updatedAt 取最近一次改信息/更新版本/改范围时间，platform 取上传来源端。

### 通用

20. 来源端：每请求带 X-Client-Platform（desktop/web/mobile），写入各表 created_platform/updated_platform、资料 platform 出参、审计 platform。缺失或非法回落 desktop，与账号域、权限域一致。
21. 审计：本域每个写操作与下载写一条 `audit_logs`，含操作人、来源端、IP、目标。动作名统一前缀：knowledge.document_upload、document_update、document_visibility_update（改范围单独记新旧范围）、document_delete、document_restore、document_purge（detail 记释放字节与 manual/auto）、document_version_update、document_reprocess、document_download、document_upload_rejected（超大小/范围校验拒绝）。detail 记关键变更（文件名、大小、范围新旧、版本号、分类），不记文件内容。审计与业务变更同一事务。
22. ID 前缀：资料 doc_、文件 fil_（与头像一致）、版本 ver_、分类 cat_、可见角色 dvr_、可见人员 dvu_、入库任务 ing_，均加 32 位十六进制不超 varchar(36)（doc_/fil_/ver_/cat_/ing_ 为 36 位，dvr_/dvu_ 为 36 位）。
23. 并发：改范围、更新版本、删除都以未删除为条件更新，后到者影响行数为 0 返回 404，不出现删了又被改活。上传不做全局锁，多人同时上传各自落文件与记录；后期解析队列削峰。

## 四、契约与库表对不上的地方（动代码前先补）

核对发现以下不一致。需要改契约或增量 SQL 的，按本地先行规则先改文档、提交 Git、服务器执行，再写代码；纯映射口径的在实现里对齐并写注释。

1. 处理状态缺待解析档：契约 status 原只有 processing/ready/failed，库表注释同。已按第十节第 1 条拍板补齐：契约枚举加 pending_parse，增量 SQL `003_knowledge.sql` 改 documents 与 document_versions 两处 status 注释（status 是 varchar(16)，pending_parse 13 字符放得下，不改类型）。
2. 字段名与存放位置对不上（映射对齐，不改表）：契约 name 对库表 `documents.title`；category 是字符串，库表是 `category_id` 外键到 `document_categories`；size 不在 documents 表，在当前版本 `files.size_bytes`；failureReason 对 `documents.process_error`（与 `document_versions.process_error` 重复存一份，口径定为 documents 为准、版本表同步写）；chunkCount 无列，后期按 `document_chunks` 未删除行数统计，本期恒 0；version 对当前版本 `document_versions.version_no`（documents.version_label 是版本标识文本，本期不用）；uploadedBy 对 `uploader_user_id` 加 users 姓名；platform 对 `created_platform`。
3. 名称长度：契约 PATCH name 上限原为 200，库表 title varchar(500)、files.original_name varchar(500)，前后不一致。契约小改已把 PATCH name 上限放宽到 500 与库表一致。
4. 可见范围示例 ID 对不上：契约 visibility 示例 roleIds 原写 `role_sales`，实际角色 ID 是权限域定的 `rol_` 前缀。契约小改已把示例改成 rol_ 开头，避免联调照抄报错。
5. 分类清空没出口：契约 PATCH category 是可选字符串。已按第十节第 6 条拍板写进契约说明：传空字符串清空、不传不动。
6. 文件类型口径冲突：契约上传说明原写「文件类型不支持 400、可执行文件不入库只隔离」，检索专题定「上传格式不限、解析层逐格式适配」。已按第十节第 2 条拍板统一：格式不限、单文件 200MB、可执行文件隔离存放不执行，契约说明与本文档已同步改对。
7. 前端演示版与契约对不上（前端改，第七节）：筛选是文件类型（PDF/Word/Excel…），契约筛选是状态/分类/可见范围，没有类型筛选；可见范围是多选拼接字符串，契约是四档结构且有指定人档，演示版没有指定人选择；上传多文件一次提交，契约单文件接口；没有分类输入、没有下载按钮、没有改名/改分类入口；状态文案是「已入库/处理中/处理失败」演示字符串，契约是结构化 status。
8. 库表预留字段本期不用：documents 的 family_id、version_label、effective_at、deprecated_at、is_current_version、summary，document_categories 的 sort_order。files 的 quarantined 本期启用，标可执行隔离文件。其余留空不删，后期启用不迁表。

除此之外表结构够用：documents/document_versions/可见名单/files/ingestion_tasks 字段齐，audit_logs 已建好本域直接写，不需要新增表。增量 SQL `docs/sql/003_knowledge.sql` 只改两处 status 注释加 pending_parse，执行命令见 `docs/serve/run-knowledge-sql.md`。

## 五、表关系与判权口径

```
users（账号，账号域建模）
 ├─< documents（uploader_user_id 上传人）
 ├─< document_visibility_users（指定人可见名单）
 ├─< access_grants（个人授权，权限域建模，判权叠加见规则 9）
 └─< audit_logs（actor_user_id 操作人，含下载）

document_categories ──< documents（category_id 分类，可空）
documents ──< document_versions ──> files（每版一个原文件，category=document）
documents ──< document_visibility_roles ──> roles（部门角色，权限域建模）
documents ──< document_visibility_users ──> users
documents ──< ingestion_tasks（parse 排队，后期解析消费）
documents ──< document_elements / document_chunks（后期解析切片，本期不写）
document_families ──< documents（版本族，后期启用）
```

判权判定顺序（详情、下载，后期检索过滤同口径）：

1. 资料不存在或已逻辑删除 → 404。
2. 管理员 → 可见。
3. 有有效个人授权（未撤销、未到期、target_type=document、target_id=本资料）→ 可见（第十节第 3 条拍板，含 admin_only）。
4. visibility=company → 在职员工可见。
5. visibility=roles → 员工所属未删除部门角色与名单有交集可见。
6. visibility=users → 员工本人在名单内可见。
7. visibility=admin_only 或以上都不满足 → 404。

跨域调用口径：员工所属角色、个人授权有效性属权限域数据，知识库域不跨域直查权限域表，经权限域 service 对外函数取（实现时在权限域 service 补 `user_role_ids`、`has_active_document_grant` 两个对外函数，或复用已有内部函数并注明）。User、AuditLog、FileRecord 模型复用账号域已映射模型，不重复映射同一张表；AccessGrant 模型在权限域，知识库域不重复定义。

## 六、文件存储方案

沿用后端架构已定口径：文件存储统一接口，配置切换本地磁盘与 S3 兼容对象存储；文件名用编号，数据库存元数据与哈希；下载鉴权后出文件。现状：`app/core/config.py` 已有 file_storage_type（local/s3）、file_storage_local_dir（默认 ./data/files）、s3_endpoint/bucket/access_key/secret_key 配置项；账号域头像已落本地目录 `avatars/<文件编号>.<扩展名>`，对象存储未接入。

本期方案：

1. 抽共享存储层 `server/app/core/storage.py`：保存文件、读文件流、删文件三个操作，local 实现落 `file_storage_local_dir` 下，s3 实现本期只留接口与配置校验、未配置时明确报错不静默降级。头像后续迁移复用，本期不改头像代码，避免顺手改动已联调功能。
2. 资料存储键：`documents/<file_id><扩展名>`，扩展名取小写并只保留字母数字，原始文件名只存 `files.original_name` 与 `documents.title`，不进路径，防路径穿越与重名覆盖。
3. 上传先写临时文件边写边算 sha256 与大小，校验通过再改名落正式键；超 200MB 上限在写的过程中即中断并删临时文件，不等全量落盘。开发机带宽 1Mbps、磁盘剩余约 25G，大文件上传慢属预期，正式部署上限走配置。
4. 下载从存储层读流返回，读前校验存储键在根目录内（与头像下载同口径防穿越）；local 与 s3 对上层同一接口。
5. 删除资料进回收站保留 30 天，不立即删文件本体；手动物理删除与期满自动清理才真删文件与库记录（严格删除失败抛错、不静默，口径见 `docs/serve/recycle-bin-plan.md`），写库失败回滚删文件仍走静默清理。
6. 备份口径：MySQL 是事实来源、文件本体在存储目录，部署文档已定 MySQL 定时备份；文件目录须与数据库同周期备份，正式部署时在部署文档补一句，本期开发机不做。

## 七、服务端文件规划

照账号域、权限域同一分层，`server/app/modules/knowledge/` 四文件填实：

- `models.py`：Document、DocumentVersion、DocumentCategory、DocumentVisibilityRole、DocumentVisibilityUser、IngestionTask 六模型，字段逐个中文注释。User/AuditLog/FileRecord 复用账号域模型，Role/AccessGrant 不重复映射。
- `schemas.py`：VisibilityScope、DocumentOut、上传/修改入参（multipart 字段在 router 解析后组装校验），小驼峰、长度枚举与契约一致。
- `service.py`：全部业务规则。上传校验（范围名单、类型魔数、大小、哈希）、落存储与四表一事务、列表筛选分页、详情/下载判权、改信息改范围、更新版本、删除进回收站、回收站列表/恢复/物理删除/到期自动清理、重新处理排队、分类列表、审计。判权依赖权限域对外函数取角色与授权。
- `router.py`：9 个接口挂载，复用 `get_current_user`（401）加管理员校验依赖（403），详情/下载走登录判权。上传与更新版本收 multipart，visibility JSON 字符串解析失败 400。
- `app/core/storage.py`（新增共享层）：本地存储实现与 S3 接口占位，中文注释同步。
- `app/core/config.py`：补单文件大小上限配置项（默认 200MB）与可执行文件识别清单，`.env.example` 同步占位与注释。格式不限，无允许扩展名白名单配置。
- 权限域 `service.py`：补对外判权函数（员工角色 ID 集合、资料个人授权有效性），注释写明供知识库域调用。
- 路由已在 `app/main.py` 第 235 行挂 `/api/v1`，无需改挂载。
- 详细中文注释同步：字段、变量、类、方法、出入参全覆盖，写代码同时写。

## 八、前端对接改动点

管理页企业资料库子页面（AdminPage.vue 第 203 行起逻辑、第 1292 行起模板）从演示数据换真实接口，复用既有按钮样式、确认弹窗与持久错误条（管人页已验证的口径：加载与操作失败常驻提示，不静默空列表）：

1. 新增 `lib/api/knowledge.ts`：契约 9 个接口封装与类型，403/409/400 显示服务端 message/details；下载用带 Authorization 头的请求取 blob 再触发保存（a 标签直链带不了令牌）。
2. 列表：服务端分页，筛选改为名称搜索 + 状态 + 分类 + 可见范围四档；去掉文件类型筛选（契约无此参数），类型列由文件名扩展名展示。表格列：资料名、分类、可见范围、状态、版本、大小、上传人、更新时间、操作。
3. 可见范围展示：company 显示全公司，roles 显示角色名拼接（角色名单取权限域接口映射，含已删除角色标注），users 显示指定人姓名拼接，admin_only 显示仅管理员。
4. 上传弹框：多文件选择保留，逐个文件依次调单文件接口（同一可见范围与分类），逐个显示成功/失败结果，部分失败不回滚已成功文件并明确提示哪几个失败及原因；可见范围改为四档单选，选 roles 出角色多选、选 users 出员工多选（员工名单取权限域员工列表接口），必选校验保留；加分类输入（已有分类下拉加可输入新分类）。
5. 设置可见范围弹框：同上传的四档单选加名单多选，打开时按资料现有范围回填，保存调 PATCH；另加改名、改分类入口（编辑弹框）。
6. 更新版本：行内按钮打开文件选择，选一个文件调 PUT content，成功后版本加一、状态变待解析；重新处理按钮对待解析/失败资料显示，处理中禁用，文案说明排队口径；删除走确认弹窗，提示删除后进回收站保留 30 天、AI 不再引用；回收站入口仅管理员，逐份恢复或手动物理删除（物理删除二次确认不可恢复）。
7. 下载按钮：行内新增，调下载接口存文件，失败显示服务端提示。
8. 状态文案：pending_parse 待解析、processing 处理中、ready 已入库可引用、failed 处理失败并显示 failureReason；中英文文案同步，英文界面自查塌陷挤压。
9. 演示数据清理：资料库不再读 demo store 的 library 与 roles，角色名单改真实接口；低分/审计/员工对话仍演示数据，等各自域接入。

## 九、联调测试清单

服务端 curl 逐条（写 `docs/serve/test-knowledge.md`，占位符在文档开头说清要换真实令牌与 ID）：

- [ ] 管理员上传全公司资料 201，列表出现，状态待解析、version=1、chunkCount=0；不选范围 400；roles 空名单 400；名单含不存在角色 400 且 details 指出 ID
- [ ] 上传可执行文件（含改后缀冒充 PDF）成功但隔离：files.quarantined=1、不排解析任务；超 200MB 上限 400；陌生格式文件可上传待解析
- [ ] 员工令牌调列表/上传/删除 403；不带令牌 401
- [ ] 四档判权矩阵：全公司员工可看可下载；roles 档角色内员工可、角色外员工 404；users 档名单内可、名单外 404；admin_only 员工 404、管理员可
- [ ] 个人授权叠加：无权员工获批授权后可看可下载（含 admin_only 资料），撤销或到期后立即 404；资料删除后批准其待审批申请返回 409
- [ ] 改范围立即生效：全公司改仅管理员后员工详情变 404；roles 名单增减后判权随之变化；角色被删后该角色员工失去可见
- [ ] 分类：上传带新分类后分类列表出现，列表按分类筛选命中；改分类后筛选随之变化；PATCH 传空字符串清空分类、不传不动
- [ ] 更新版本：version 加一，名称随新文件变、类型可换，下载下到新文件，旧版本行保留查库可验；更新不存在资料 404
- [ ] 删除后列表不出现、详情下载 404、重复删除 404；查库 deleted_at 已打、文件本体仍在，回收站列表出现且剩余天数正确
- [ ] 回收站恢复后资料与可见名单回到删除前（删除前已移出名单不回来）、任务不复活；手动物理删后磁盘文件与各表行删净、审计 mode=manual；未删除资料 purge/restore 409；到期资料自动物理删、未过期不删（详见 recycle-bin-plan 第十二节）
- [ ] 重新处理：待解析资料重复触发 409；删除后重新处理 404
- [ ] 列表筛选组合与分页：状态/分类/范围/关键词组合命中，pageSize 五档，total 正确
- [ ] 审计查库：上传、改范围、更新版本、删除、下载、拒绝上传各有一条，含来源端与 IP；隔离文件上传审计标注隔离
- [ ] 来源端：desktop/web/mobile 三种头上传，platform 出参与审计一致

客户端页面逐条点：

- [ ] 管理页资料库：列表分页筛选搜索、上传多文件逐个结果、必选范围拦截、四档范围与角色/员工多选、分类输入
- [ ] 编辑资料改名改分类改范围、更新版本选文件、重新处理、删除确认框、下载保存文件内容正确
- [ ] 员工账号看不到管理入口；无权资料详情下载无入口可达（接口层已验）
- [ ] 切英文列表不空、文案无塌陷，按钮样式与既有页面一致；加载失败有持久错误条可重新加载

## 十、拍板结果

八条已逐条拍板，契约小改与增量 SQL 已按拍板落文件，执行增量 SQL 后再动代码。

1. 上传后处理状态：契约加 `pending_parse` 待解析档，上传完成即待解析、排 parse 任务（隔离文件不排），后期解析接上再转 processing/ready/failed。
2. 文件格式与大小：单文件上限 200MB；知识库一期前端只允许 TXT/Word/PPT/PDF/Excel/Markdown 六类（扩展名见文首澄清），服务端暂不改白名单、契约仍格式不限，可执行识别隔离只作防改后缀兜底。可执行文件的正式场景是聊天框发送询问、文本解读不执行，不进知识库。
3. 个人授权叠加判权：有效授权可看可下载，包括 admin_only 资料。
4. 重复内容上传：允许，各自独立记录与可见范围，不做物理去重。
5. 更新版本名称与类型：都可换，名称随新文件变。
6. 分类清空：PATCH category 传空字符串清空、不传不动。
7. 多文件上传部分失败：逐个上传、成功的保留、失败的逐个提示原因，不整批回滚。
8. 删除资料时关联申请与授权：待审批申请保留但批准时校验资料已删返回 409；已有授权保留记录，判权因资料已删自然失效。回收站拍板后补充：物理删除同样保留申请与授权记录（名称快照展示、批准仍 409），恢复后申请可批准、授权重新生效，口径见 `docs/serve/recycle-bin-plan.md` 第五节。

落地文件：契约 `docs/api/paths/knowledge.yaml` 已小改（状态枚举加 pending_parse、格式不限与 200MB 说明、分类清空说明、版本名称随新文件、PATCH name 上限 500、示例 ID 改 rol_ 前缀）；增量 SQL `docs/sql/003_knowledge.sql` 改 documents 与 document_versions 两处 status 注释；执行命令见 `docs/serve/run-knowledge-sql.md`。顺序：提交 Git、服务器拉取执行增量 SQL，再服务端代码联调，最后前端资料库子页面逐条测。
