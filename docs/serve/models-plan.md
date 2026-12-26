# 模型/设置域实现说明

先文档后代码：本文档已评审，第十节八条已逐条拍板，契约小改与增量 SQL 004 先行，执行后再动代码。契约与建表已先行，本文档写清本期怎么做、哪里对不上要先补、前端怎么接、怎么测。

依据文件：

- 接口契约：`docs/api/paths/models.yaml`（12 个路径、18 个接口）
- 建表 SQL：`docs/sql/001_init.sql` 第 614 行 `models`、第 638 行 `personal_memories`、第 654 行 `user_settings`、第 670 行 `enterprise_settings`
- PRD：`docs/PRD/SavaWork-PRD.md` 设置菜单「添加模型」「个人记忆数据管理」、设置与模型闭环、模型选择下拉框
- 服务端现状：`server/app/modules/models/` 四文件为空占位，路由已挂 `/api/v1`；`server/app/core/security.py` 的 `encrypt_secret`/`decrypt_secret` 为占位抛错，注释写明本域接入 Fernet；`server/app/core/config.py` 已有 `encryption_key` 配置项；账号域已只读 `enterprise_settings.allow_self_register` 判断自注册开关，无记录默认开放
- 前端现状：`client/desktop/src/renderer/features/settings/SettingsPage.vue` 添加模型、个人记忆两个分区目前是演示数据（demo store）；管理页目前没有企业模型与企业设置子页面；聊天输入框模型下拉目前是演示数据
- 依赖现状：`cryptography==51.0.1` 已锁定在 `server/pyproject.toml`，Fernet 无需新增依赖

## 一、目标与范围

本期只做模型配置管理与设置，不接大模型调用，解决六件事：

1. 企业模型管理：管理员添加、修改、停用、删除企业模型，设企业默认模型；员工在模型列表里看到并可切换。
2. 个人模型：员工用自己的 Key 添加个人模型，仅本人可用、可删除；Key 服务端加密存储，接口永不回显明文。
3. 连通测试：保存前用提交的地址与 Key 发一次最小请求验证，不落库（处理方式见下与第十节第 3 条）。
4. 个人记忆：单个文本框整段查看、编辑、保存、清空（按 PRD，一期文本框，后期再拆条目）；AI 读写记忆随聊天域接入，本期只做文本框管理。
5. 个人设置：我的默认模型、是否启用个人记忆、任务完成与审批结果通知开关，跨端同步。
6. 企业设置：企业名称、自注册、公开分享、个人插件、个人模型四个开关与低分阈值，管理员修改记审计、立即生效。自注册开关账号域已在读，本期补齐写入端；个人模型开关默认开。

明确不在本期范围（大模型相关，后期先写部署文档、去 GPU 服务器部署大模型/Embedding/重排序模型，再接代码）：

- 聊天/任务真正调用模型生成回答、深度思考、流式输出（聊天域）。
- AI 自动写入与读取个人记忆、记忆注入上下文（聊天域；本期文本框手动编辑先行）。
- Embedding/重排序模型配置（检索阶段，届时在模型配置上扩展类型，不与对话模型混表硬塞）。
- 用量统计与成本控制的记录端（`usage_records` 随聊天域写入，管理统计域读取）。
- 模型参数调优界面（温度、上下文长度等，`models.params` 本期只留字段不开放编辑）。

连通测试已拍板本期做真实测试：服务端用 httpx 向提交的 baseUrl 发最小对话请求（max_tokens=1，第十节第 3 条），返回 ok、耗时与失败原因，不落库、不记 Key。这是配置管理的一部分，不是业务调用，不需要 GPU 服务器。护栏：管理员可测内网地址（私有化部署需要），员工个人模型只许公网 https 地址，防借服务端探内网（第十节第 4 条）。

接口协议已拍板只支持 OpenAI 兼容协议（第十节第 1 条），不做 Anthropic 双协议；PRD 添加模型选协议处后续同步改对。

## 二、接口清单

全部挂 `/api/v1`，成功直接返回数据，出错统一 Error（code/message/requestId/details），字段小驼峰，ID 字符串，时间 ISO 8601 带时区。

| 方法 | 路径 | 权限 | 说明 | 成功响应 |
| --- | --- | --- | --- | --- |
| GET | /models | 登录用户 | 我可用的模型：启用的企业模型加我的个人模型，默认排第一；企业模型不带 baseUrl，个人模型带本人 baseUrl | 200 {items: Model[]} |
| GET | /admin/models | 管理员 | 企业模型全量列表，含停用项，带 baseUrl | 200 {items: Model[]} |
| POST | /admin/models | 管理员 | 添加企业模型 | 201 Model |
| POST | /admin/models/test | 管理员 | 测试企业模型连通性，不落库 | 200 ModelTestResult |
| PATCH | /admin/models/{modelId} | 管理员 | 改名称、地址、Key、启用状态，Key 不传不改 | 200 Model；不存在 404 |
| DELETE | /admin/models/{modelId} | 管理员 | 逻辑删除，Key 作废；删默认模型 409 | 204；默认模型 409 |
| PUT | /admin/models/{modelId}/default | 管理员 | 设为企业默认模型 | 200 Model |
| POST | /me/models | 登录用户 | 添加个人模型，仅本人可用，只许公网 https 地址；企业开关关闭时 403 | 201 Model；开关关闭 403 |
| POST | /me/models/test | 登录用户 | 测试个人模型连通性，不落库 | 200 ModelTestResult |
| PATCH | /me/models/{modelId} | 本人 | 修改个人模型名称、模型名、地址、Key、深度思考；Key 不传不改、传空字符串清除 | 200 Model；非本人或不存在 404 |
| DELETE | /me/models/{modelId} | 本人 | 删除个人模型，逻辑删除 Key 作废 | 204；非本人或不存在 404 |
| GET | /me/memory | 本人 | 个人记忆文本框整段内容，无记录返回空字符串 | 200 MemoryText |
| PUT | /me/memory | 本人 | 保存个人记忆文本框整段内容，空字符串清空；记忆开关关闭时保存非空内容 409 | 200 MemoryText；开关关闭 409 |
| GET | /me/settings | 本人 | 我的个人设置 | 200 MySettings |
| PUT | /me/settings | 本人 | 修改个人设置，只传要改的字段 | 200 MySettings |
| GET | /admin/settings | 管理员 | 企业设置 | 200 AdminSettings |
| PUT | /admin/settings | 管理员 | 修改企业设置，只传要改的字段，记审计 | 200 AdminSettings |
| GET | /public/settings | 未登录 | 公开企业设置：只暴露 companyName 与 allowSelfRegister 两字段，供登录页展示企业名、决定是否显示注册入口；其余企业设置不公开 | 200 PublicSettings |

鉴权口径：未登录或令牌无效 401；非管理员调管理员接口 403；个人模型与个人记忆非本人一律 404，与不存在同响应，不暴露他人数据存在。复用账号域 `get_current_user` 与权限域管理员校验依赖（以数据库当前 role/status 判权，不信令牌旧值）。

主要出入参结构（契约 schema）：

- ModelRequest：name（1–50）、modelName（≤200）、baseUrl（≤1000，只 OpenAI 兼容协议）、apiKey（可选，允许无 Key 本地模型，传空字符串等同无 Key）、supportsDeepThinking（默认 false）。企业与个人共用。
- Model：id、name、modelName、baseUrl（管理员看企业模型、本人看个人模型时有，员工看企业模型时不下发）、source（company/personal）、isDefault、enabled、supportsDeepThinking、platform。出参永不带 Key。
- ModelTestResult：ok、latencyMs、message。
- MemoryText：content（整段文本，≤10000 字，空字符串表示无记忆）、updatedAt（无记录时为空）。
- MySettings：defaultModelId（传空字符串清除偏好回落企业默认）、memoryEnabled（默认 true）、notifyTaskDone（默认 true）、notifyApproval（默认 true），全部可选、只传要改的。
- AdminSettings：companyName（≤100）、allowSelfRegister（默认 true）、allowPublicShare（默认 true）、allowPersonalPlugins（默认 true）、allowPersonalModels（默认 true）、lowScoreThreshold（1–10，默认 6），全部可选、只传要改的。
- PublicSettings：companyName、allowSelfRegister 两字段，未登录可读，只供登录页展示企业名与决定注册入口显隐，不暴露其余企业设置。

## 三、业务规则逐条

### 企业模型与默认模型

1. 企业模型只有管理员能增删改与设默认；停用后员工 GET /models 不再出现，管理员 GET /admin/models 仍可见可重新启用。正在生成的回答不受影响（聊天域口径，本期无生成）。只支持 OpenAI 兼容协议，不设协议选择。
2. 企业默认模型同时至多一个：设默认在同一事务里先清旧默认再设新默认，并发下靠条件更新与事务保证不出现两个默认。默认模型排在 GET /models 第一位。
3. 删除当前默认模型返回 409，提示先指定新默认；删除非默认模型逻辑删除，Key 密文一并清空作废。第一个企业模型自动设为默认；停用默认模型时自动把下一个启用模型（按创建时间最早）设为默认，没有其他启用模型则无默认（第十节第 6 条）。设默认只许启用模型，停用模型设默认返回 409。
4. 模型名称同一范围内不允许重名：企业模型之间、同一员工个人模型之间重名返回 409，聊天下拉靠 id 引用、靠 name 展示，重名会让员工分不清。

### 个人模型

5. 个人模型仅本人可见可用，GET /models 只带自己的；删除非本人的返回 404。个人模型 isDefault 恒为 false，企业默认概念不适用于个人模型；个人偏好默认走 MySettings.defaultModelId。
6. 个人模型可修改（PATCH /me/models/{modelId}，第十节第 7 条）：改名、模型名、地址、深度思考，Key 不传不改、传空字符串清除为无 Key。个人模型地址只许公网 https，修改时同样校验。
7. 企业开关 allowPersonalModels 默认开（第十节第 8 条）：管理员可关，关后员工不能新增个人模型（403）、已有个人模型停用（GET /models 不再下发、不可选），重新打开恢复；删除已有个人模型不受开关影响。

### Key 加密与不回显

8. 所有 Key（企业与个人）入库前 Fernet 加密存 `models.api_key_encrypted`，接口出参永不带 Key 明文、密文与掩码；修改时不传 apiKey 表示不改，传非空整体更换，传空字符串清除。允许无 Key 本地模型（第十节第 8 条）：apiKey 不传或空字符串时 api_key_encrypted 存空，不加密空值。日志、审计、错误 details 里绝不出现 Key 明文与密文。
9. 解密只发生在服务端内部两个场景：连通测试已保存模型（若支持）与后期聊天调用；解密失败（主密钥换过、密文损坏）返回明确错误并记日志，不静默当无 Key。
10. 加密主密钥管理见第六节：环境变量注入、不进 Git、不入库，丢失则已存 Key 全部不可恢复、只能逐个重填，部署文档必须写清生成与备份。

### 连通测试

11. 测试不落库：用请求里提交的 baseUrl、modelName、apiKey 向 OpenAI 兼容对话接口发最小请求（max_tokens=1），无 Key 时不带鉴权头；返回 ok、latencyMs、message；失败原因分档提示（地址不可达、超时、Key 无效、模型名不存在、服务返回异常），不把服务商原始响应整段透传给前端（可能含敏感信息），只给归类后的人话。
12. 超时上限写死服务端（如连接 5 秒、总 15 秒），不让请求无限挂；测试接口限流（同一用户每分钟次数上限），防被当探活工具刷。
13. SSRF 护栏（第十节第 4 条）：baseUrl 只允许 http/https；管理员企业模型可填内网地址（私有化部署需要），但云元数据地址等明显危险目标仍拦截；个人模型不分管理员与员工只许公网 https 地址（管理员添加个人模型同样受限，内网只许走企业模型），保存（新建与修改）与连通测试同口径校验。个人口径双层拦截：名字层先拦 localhost 与 *.localhost、单标签主机名、.local/.internal/.lan/.home/.corp/.intranet 等内网后缀、尾随点变体与非标准 IP 写法（整数、八进制、十六进制、少段），不依赖部署环境 DNS 是否解析内网名；IP 层对字面量与域名解析出的全部 IP 显式分类，private/loopback/link_local/multicast/reserved/unspecified 与共享地址 100.64/10 等非公网网段逐项拦截，不只靠 is_global。
14. `models.last_test_status`、`last_test_at` 两列本期用不用：测试接口不带 modelId、无从落库，本期留空；后期若加「测试已保存模型」再启用。界面不展示上次测试状态，避免显示过期结论。

### 个人记忆

15. 个人记忆单个文本框（第十节第 2 条，按 PRD）：一人一行整段文本存 `personal_memories.content`，source 本期恒为 manual。GET 无记录返回空字符串；PUT 整段保存，content ≤10000 字，可按行写多条，空字符串清空。保存不做逻辑删除，清空即内容置空，AI 立即不再使用旧内容。
16. memoryEnabled 关闭后：AI 不再读写记忆（聊天域执行）；手动保存非空内容拦截返回 409 并提示先开启（第十节第 8 条），清空（保存空字符串）仍允许。关闭不删已有内容，重新打开恢复使用。
17. 后期 AI 自动记忆接入时再评估拆条目，本期文本框形态不预留条目接口。

### 个人设置

19. 一人一行 `user_settings`，无记录时 GET 返回默认值（memoryEnabled/notifyTaskDone/notifyApproval 为 true、defaultModelId 为空），PUT 时无记录先建行再改。只传要改的字段，未传保持不变。
20. defaultModelId 校验：必须是本人可用模型（企业启用模型或自己的个人模型，个人模型开关关闭时个人模型不可选），传不存在、已删除、已停用或他人的模型返回 400 并在 details 指出；传空字符串表示清除偏好、回落企业默认，契约已补说明。已设的偏好模型后来被停用或删除时，GET 原样返回该 id，聊天域选模型时回落企业默认并提示，不在本域自动改写用户设置。
21. notifyTaskDone、notifyApproval 本期只存开关，通知域接入后按开关决定是否推送；`user_settings.language` 列契约无字段，界面语言目前存客户端本地，本期不动，见第四节。

### 企业设置

22. 单企业一行 `enterprise_settings`，无记录时 GET 返回契约默认值，PUT 时无记录先建行。账号域读自注册开关的现有口径（无记录默认开放）保持不变，本域写入后立即生效：关自注册后注册接口拒绝、管理员建号不受影响。登录页未登录读取走 GET /public/settings，只暴露 companyName 与 allowSelfRegister 两字段（无记录时企业名空字符串、自注册开放），其余企业设置不公开；前端据 allowSelfRegister 决定是否显示注册入口，注册接口拒绝口径不变，本接口不代替服务端校验。
23. allowPersonalModels 本期立即生效（关后不能新增、已有个人模型停用下发）；allowPublicShare、allowPersonalPlugins 本期只存开关，分别随聊天分享、插件域接入后执行；lowScoreThreshold 随管理统计域低分复盘执行。界面文案须说清哪些开关立即生效、哪些随对应功能上线生效，不假装已生效。
24. 企业设置变更记审计：动作名 `models.settings_update`，detail 记变更字段的新旧值（开关与阈值非敏感，可记全），含来源端与 IP。企业模型增删改、设默认、个人模型添加删除同样记审计（动作名前缀 `models.`），detail 只记模型 id 与名称，绝不记 Key 与完整 baseUrl 中的凭据部分。

### 通用

25. ID 前缀：模型 `mdl_`，与契约示例一致；记忆行、个人设置与企业设置行 id 用 `mem_`、`ust_`、`est_` 前缀，不出现在接口出参里。
26. 来源端：每请求 X-Client-Platform 头记入 created_platform/updated_platform，Model 出参 platform 取创建来源端；审计含来源端。
27. 删除均为逻辑删除：模型只打 deleted_at，Key 密文清空；记忆文本框清空是内容置空不删行；设置行不提供删除接口。模型删除后列表不可见，后期聊天引用同步失效。
28. 并发：设默认、改企业设置走事务；两个管理员同时改设置以最后提交为准，审计各记一条可追溯。

## 四、契约与库表对不上处（已按拍板补齐）

1. 接口协议：PRD 原写添加模型选 OpenAI/Anthropic 协议，拍板只支持 OpenAI 兼容（第十节第 1 条），契约不加 protocol 字段，库表 `provider` 列注释在 004 改为接口协议口径（恒为 openai 兼容），PRD 协议选择处后续同步改对。
2. 个人记忆形态：PRD 单个文本框，拍板按 PRD（第十节第 2 条），契约已由条目列表改为 GET/PUT /me/memory 文本框接口，库表 `personal_memories` 一人一行整段文本，004 对齐表与 content 注释。
3. Model 出参已加 baseUrl（第十节第 7 条）：管理员看企业模型、本人看个人模型时下发，员工看企业模型时不下发，Key 永不回显。
4. 个人模型已补修改接口 PATCH /me/models/{modelId}（第十节第 7 条），与企业模型同口径。
5. 已补管理员企业模型全量列表 GET /admin/models 含停用项（第十节第 7 条）；员工 GET /models 只见启用企业模型。
6. supportsDeepThinking 无对应列：存 `models.params` JSON（如 `{"supportsDeepThinking": true}`），出参从 params 读、缺省 false，不新增列，004 对齐 params 注释。params 其余键本期不开放。
7. companyName 已拍板加列（第十节第 8 条）：004 给 `enterprise_settings` 加 `company_name varchar(100)` 带 COMMENT。企业名称要在登录页展示（未登录可见），公开读取口径已定：GET /public/settings 未登录可读，只暴露 companyName 与 allowSelfRegister 两字段（见第二节接口清单、第三节第 22 条），其余企业设置不公开。
8. MySettings 三个开关无对应列：memoryEnabled、notifyTaskDone、notifyApproval 存 `user_settings.preferences` JSON，缺省按契约默认值读，004 对齐 preferences 注释；default_model_id 有专列。`language` 列契约无字段，本期留空不读不写。
9. 长度口径：契约 name ≤50，库表 varchar(200) 按契约校验；modelName ≤200、baseUrl ≤1000 契约已补 maxLength 与库表一致，避免超长入库报错变 500。
10. 允许无 Key（第十节第 8 条）：契约 apiKey 改可选，base_url、api_key_encrypted 库表可空与之对齐；无 Key 时 api_key_encrypted 存空。
11. defaultModelId 清除口径契约已补：传空字符串清除、回落企业默认；不传保持不变。
12. 个人模型开关：契约 AdminSettings 已加 allowPersonalModels（默认 true），004 给 `enterprise_settings` 加 `allow_personal_model tinyint NOT NULL DEFAULT 1` 带 COMMENT。
13. 增量 SQL `004_models.sql`：加 company_name、allow_personal_model 两列（不存在才加，可重复执行），并对齐 provider、params、personal_memories 表与 content、preferences、extra 注释；不新增表。每表每字段 COMMENT、文件头写原因与回滚，本地先行提交 Git 后服务器执行。

## 五、表关系与判权口径

- `models` 一表两用：scope=company 为企业模型（owner_user_id 为空，管理员维护，全体员工可用），scope=personal 为个人模型（owner_user_id 为本人，仅本人可用）。is_default 只对企业模型有意义，个人模型恒 0。enabled 只对企业模型开放修改，个人模型恒 1（不用就删）。
- `personal_memories` 按 user_id 归属本人，一人一行整段文本，与企业知识库分开，不进资料检索；后期聊天注入上下文时读本人文本框内容，memoryEnabled 关闭时整段不注入。
- `user_settings` 一人一行（uk_us_user 唯一键），default_model_id 逻辑关联 models.id，不建物理外键，与全库口径一致；模型被删后该字段悬空，靠业务层回落处理（第三节第 20 条）。
- `enterprise_settings` 单企业一行，无唯一键约束靠业务层保证只建一行（查首行、无则建）；账号域已按此口径读自注册开关，本域写入沿用同一行，不另建。
- 判权：管理员接口以数据库当前 role/status 为准；个人数据（个人模型、记忆、个人设置）以令牌用户 id 为准，非本人 404。企业模型对员工只读可见（名称、模型名、是否默认、是否支持深度思考），baseUrl 与 Key 永不下发员工端；管理员企业模型列表与本人个人模型带 baseUrl（第十节第 7 条）。

## 六、密钥加密方案（Fernet 与主密钥管理）

- 算法：cryptography Fernet（AES-128-CBC + HMAC-SHA256，带时间戳与完整性校验），依赖已锁定 51.0.1，不新增包。`core/security.py` 的 `encrypt_secret`/`decrypt_secret` 占位实现本期接上，模型 Key 与后期插件密钥共用这一对函数。
- 主密钥：环境变量 `ENCRYPTION_KEY` 注入（config 已有 `encryption_key`），32 字节 urlsafe base64。生成命令写进部署文档供复制（如用 Python 一行生成），只填服务器 `.env`，不进 Git、不入库、不写文档与聊天。
- 启动校验（第十节第 5 条）：`ENCRYPTION_KEY` 为空或格式非法时服务端启动即失败，日志写清缺 ENCRYPTION_KEY，部署时当场发现，不带病运行；不静默存明文、不生成临时密钥凑合——临时密钥重启即变，已存 Key 全部解不开，比报错更糟。
- 密文格式：Fernet token 本身带版本与时间戳，直接存 `api_key_encrypted` 文本列；为支持轮换，密文前加版本前缀（如 `v1:`），解密按前缀选密钥。
- 轮换：换主密钥时用 MultiFernet（新密钥加密、旧密钥仍可解密），后台逐条重加密存量 Key 后再撤旧密钥；本期只预留版本前缀与解密多密钥口径，轮换工具后期做，部署文档写明主密钥须与数据库备份分开保管、丢失后果是全部模型 Key 重填。
- 备份口径：数据库备份含 Key 密文，没有主密钥解不开；主密钥备份与数据库备份分开存放，两者凑齐才等于明文。

## 七、服务端文件规划

- `app/modules/models/models.py`：ModelConfig（models 表）、PersonalMemory、UserSettings 三个 ORM 模型；EnterpriseSettings 已在账号域 models.py 定义，本域复用导入，不重复映射同一表（与通知域复用 Notification 的口径一致），后期若迁移归属再统一搬。
- `app/modules/models/schemas.py`：ModelRequest、ModelOut、ModelTestResult、MemoryText、MySettings、AdminSettings、PublicSettings 出入参，字段小驼峰、详细中文注释。
- `app/modules/models/service.py`：企业/个人模型增删改与设默认（首个自动默认、停用默认顺延、重名 409、个人模型开关与公网 https 校验）、连通测试（httpx 最小对话请求 max_tokens=1、超时与 SSRF 护栏、失败归类）、记忆文本框读写（开关关闭拦非空保存）、个人/企业设置读写（无行建行、JSON 字段合并）、审计写入、对外函数供聊天域后期取可用模型与解密 Key（如 `get_usable_model`、`decrypt_model_key`，只在业务层内部用）。
- `app/modules/models/router.py`：18 个接口（含管理员全量列表、个人模型修改与未登录可读的公开企业设置），复用权限域 CurrentAdmin 与账号域 get_current_user，公开接口不挂登录依赖；测试接口限流。
- `app/core/security.py`：encrypt_secret/decrypt_secret 接 Fernet，版本前缀与多密钥解密口径。
- `app/core/config.py` 与 `.env.example`：ENCRYPTION_KEY 占位与注释补生成方法说明（只写方法不写真实值）；连通测试超时、限流次数如需可配在此加。
- 部署文档：新增 `docs/serve/config-encryption-key.md` 写主密钥生成、填 .env、备份与丢失后果，命令供复制；根 README 导航同步加一行。

## 八、前端对接改动点

1. 新增 `lib/api/models.ts`：契约接口全封装，类型与契约对齐，错误显示服务端 message。
2. 设置页添加模型分区接真实接口：列表来自 GET /models（个人模型可编辑，企业模型只读展示标注来源），添加/编辑弹框表单（名称、模型名、地址、Key 密码框编辑留空不改、深度思考开关、测试连通按钮显示结果与耗时；不设协议选择，只 OpenAI 兼容），删除走应用内确认弹窗。企业开关关闭个人模型时隐藏添加入口并说明。演示数据 demo.models 退役。
3. 管理页新增企业模型与企业设置子页面（目前没有）：企业模型全量列表含停用项（GET /admin/models）、添加/编辑/停用/删除/设默认、测试连通；企业设置表单（企业名称、四个开关、低分阈值），保存提示哪些立即生效。复用既有按钮样式与下拉操作菜单口径。
4. 聊天输入框模型下拉接 GET /models：选项只来自接口不写死，默认选中个人偏好或企业默认，停用与删除后下拉同步消失；深度思考开关可用性按所选模型 supportsDeepThinking。聊天发送本期仍演示，只换模型数据来源。
5. 设置页个人记忆分区单文本框整段编辑保存与预览（第十节第 2 条），可按行写多条；memoryEnabled 开关一并放此分区，关闭时保存非空内容提示先开启。
6. 个人设置入口：默认模型选择、通知开关放设置页合适分区（通用设置或个人信息下），改动即调 PUT /me/settings 并提示已保存。
7. 中英文文案同步，错误常驻提示显示服务端 message，403 核对身份离开管理页口径与管人页一致；切语言重拉列表不空。
8. 登录页未登录调 GET /public/settings：展示 companyName，allowSelfRegister 为 false 时隐藏注册入口（注册接口服务端拒绝口径不变）。

## 九、联调测试清单

curl 逐条（占位符 ADMIN/USER_A 等须换真实令牌与 ID，测试文档开头标注）：

- [ ] 管理员添加第一个企业模型 201 且自动 isDefault；员工令牌添加企业模型 403，不带令牌 401；同名再添加 409
- [ ] 设默认后旧默认自动取消，GET /models 默认排第一；停用默认自动顺延下一个启用模型；停用模型设默认 409；删默认模型 409，先设新默认再删成功 204
- [ ] 修改企业模型 Key 不传不改、传新 Key 更换、传空清除；无 Key 模型可添加；出参不出现 Key 明文与密文，员工列表企业模型不带 baseUrl、管理员列表带 baseUrl
- [ ] 停用企业模型后员工下拉消失，管理员列表仍可见可重新启用
- [ ] 个人模型添加后只有本人列表可见，他人列表没有、改删他人的 404；填内网、localhost、.local 等内网名或 http 地址拒绝（管理员添加个人模型同样拒绝），公网 https 通过；企业开关关闭后新增 403 且已有个人模型不再下发
- [ ] 连通测试最小对话 max_tokens=1：正确地址与 Key 返回 ok 与耗时；错 Key、错地址、错模型名、超时分别返回归类失败原因，不落库、不回显 Key；管理员测内网地址可通，员工测内网地址被拒
- [ ] 记忆文本框 GET 无记录空字符串、PUT 整段保存后读回一致、空字符串清空；memoryEnabled 关闭时保存非空 409、清空允许
- [ ] 个人设置默认值、只传一字段其余不变、defaultModelId 传他人模型 400、传空清除回落企业默认
- [ ] 企业设置默认值、改自注册开关后注册接口立即按新开关拒绝或放行、审计有记录
- [ ] 未登录 GET /public/settings 只返回 companyName 与 allowSelfRegister 两字段，关自注册后 allowSelfRegister 为 false、登录页隐藏注册入口，注册接口仍拒绝
- [ ] ENCRYPTION_KEY 未配置或格式非法时服务端启动失败且日志写清；配置后添加成功，查库 api_key_encrypted 为密文、无 Key 模型为空
- [ ] 审计查库：模型增删改、设默认、企业设置变更各一条，含来源端与 IP，detail 无 Key

客户端页面逐条点：

- [ ] 设置页模型列表与聊天下拉同一份数据，添加/编辑/删除后下拉同步，Key 留空不改
- [ ] 测试连通按钮成功与失败提示人话，失败不保存也能改完再测
- [ ] 管理页企业模型设默认、停用、删除默认被拦提示服务端 message
- [ ] 个人记忆文本框编辑保存、清空、memoryEnabled 开关保存后刷新仍在，关闭时保存非空被提示
- [ ] 企业设置开关保存后员工自注册行为随之变化
- [ ] 中英文切换后模型、记忆、设置文案无塌陷，按钮样式与既有页面一致

## 十、拍板结果

1. 接口协议只支持 OpenAI 兼容协议，不做 Anthropic 双协议，契约不加 protocol 字段；PRD 添加模型选协议处后续同步改对。
2. 个人记忆单个文本框整段编辑保存（按 PRD），一期文本框、后期再拆条目；契约已由条目列表改为 GET/PUT /me/memory 文本框接口。
3. 连通测试发最小对话请求（max_tokens=1）验证地址、Key、模型名全通。
4. 管理员可测内网地址（私有化部署需要），员工个人模型只许公网 https 地址，防借服务端探内网；保存与测试同口径。
5. 加密主密钥 ENCRYPTION_KEY 未配置或格式非法时服务端启动即失败，日志写清，部署时当场发现。
6. 第一个企业模型自动设默认；停用默认模型时自动顺延下一个启用模型，没有其他启用模型则无默认。
7. 契约补齐三件：Model 出参加 baseUrl（管理员与本人可见、员工看企业模型不下发）、补个人模型修改接口 PATCH /me/models/{modelId}、补管理员企业模型全量列表 GET /admin/models 含停用项。
8. 打包四件：企业名称加列 company_name；个人模型企业开关 allowPersonalModels 默认开，关后不能新增、已有个人模型停用下发；允许无 Key 本地模型；memoryEnabled 关闭时手动保存非空记忆拦截 409，清空仍允许。

拍板后顺序：契约小改与增量 SQL 004 已同步 Mac，提交 Git、服务器按 docs/serve/run-models-sql.md 执行 004 并回传验证，再写服务端代码联调，最后前端设置页与管理页逐条测。


## 十一、语义向量模型补充（2026-12-26）

模型配置已从单一对话模型扩展为按类型管理：`modelType=chat` 为对话模型，`modelType=embedding` 为语义向量模型，`embeddingDimensions` 记录向量维度；两者存 `models.params` JSON，历史模型缺省为 chat，不新增数据库列。

- 只有管理员可添加企业 embedding 模型；个人模型只支持 chat。员工聊天列表只下发 chat，embedding 不进入聊天模型下拉。
- 默认模型按类型隔离：聊天默认与语义向量默认分别设置、分别顺延，互不抢占；同类型第一个企业模型自动成为该类型默认。
- 连通测试按类型分流：chat 调用 OpenAI 兼容 `/chat/completions` 最小对话；embedding 调用 `/embeddings` 单条向量请求，配置维度时传 `dimensions` 并校验返回向量。
- 开发阶段可先配置在线 `text-embedding-v4`（默认 1024 维）跑通语义意图路由和后续知识检索，测试使用假数据；后期换私有部署 Embedding 只改地址、模型名、Key 与维度。管理员配置并设为默认的 embedding 直接供语义路由使用，不再额外要求打开公司指定开关；正式处理真实企业资料时由企业决定在线或私有化。
- 未配置默认 embedding 或调用失败时，聊天明确提示语义路由不可用并让用户选择处理方式，不静默退回关键词硬匹配。


### 服务名称命名待办（2026-12-26）

添加模型界面的“服务名称”实际是管理员自起的配置显示名称，不是模型服务商名称；同一服务商可添加多个模型。后续待拍板是否改称“显示名称”并保留不重复、允许重复，或新增服务商字段。当前先不改。
