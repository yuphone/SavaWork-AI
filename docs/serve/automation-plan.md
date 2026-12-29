# 自动化定时任务实现说明

对应需求：聊天建定时任务、每人上限 20 管理员可调、暂停恢复删除立即运行、结果通知，需求文档 PRD「自动化定时任务」细则与本说明一致。契约 `docs/api/paths/automation.yaml` 5 路径 7 接口，企业设置上限字段在 `docs/api/paths/models.yaml` 的 `AdminSettings.automationLimitPerUser`。增量 SQL `docs/sql/012_automation.sql`。服务端 `server/app/modules/automation/`（models/schemas/schedule/service/router），聊天创建接 `server/app/modules/chat/` 语义路由。

## 一、口径总览

- 任务以创建者本人权限执行，结果只推本人；执行时重新校验模型可用性与资料权限，创建后被收回的权限不会在执行时越权拿到。
- 创建者账号停用或注销后任务自动暂停（巡检发现即暂停并记审计），账号恢复后需本人手动启用，不自动恢复执行。
- 每人上限默认 20 个，管理员在企业设置可调 1 到 1000；启用与暂停都计数、删除释放名额；超限新建返回 400 并明示上限与出路；管理员调低上限后存量任务保留不删，只是新建被拦到数量降到上限以下；暂停、恢复、修改、立即运行不受上限拦截。
- 删除为逻辑删除：不再执行、释放名额，历史执行记录保留，删除后仍可查执行记录列表；正在执行的本次运行不强行中断，终态不发结果通知。
- 每个任务可选执行模型与是否联网搜索（smartSearch）：不联网只搜内部资料，联网才经智能搜索查外部最新信息；需要联网但未开智能搜索而进入待确认的执行按失败处理并通知，不把待确认提示冒充交付结果。

## 二、排期

排期时刻按 Asia/Shanghai 解释，`next_run_at` 等时间存 UTC。五档频率：

| frequency | 含义 | 必填字段 |
|---|---|---|
| daily | 每天 | time（HH:mm） |
| weekdays | 工作日周一至周五 | time |
| weekly | 每周指定多天 | time、weekdays（1 周一到 7 周日多选，去重排序） |
| monthly | 每月几号 | time、dayOfMonth（1 到 31，无此日期的月份在月末执行，如 31 号在 2 月为月末） |
| interval | 每 N 分钟 | intervalMinutes（5 到 10080，如每小时 60、每半小时 30）；time 可不填，前端带了服务端归一化忽略清空 |

- 创建默认启用，下次执行严格晚于创建时刻计算；interval 以创建时刻为锚，每档推进保持网格不因执行耗时漂移。
- 改排期：启用中按当前时刻重算下次执行；暂停中保持无下次时间，恢复时再算。
- 暂停：清下次执行时间，到点不执行；恢复：按当前时刻重算，暂停期间错过的不补跑。已是目标状态的启停请求幂等返回。
- 服务停机错过：恢复后只补跑一次（最近一档合并），其余错过档位跳过不积压；推进下次时间时逐档跳过已错过时刻。
- 到期时已有执行中（含等待重试）：跳过本档只推进排期，不排队补跑，避免长执行与下一档叠加。

## 三、接口（7 个）

| 接口 | 说明 |
|---|---|
| GET /automations | 我的任务列表，enabled 筛选，页码分页，响应下发 automationLimitPerUser 每人上限供前端显示已用/上限；启用中按下次执行升序在前、暂停在后 |
| POST /automations | 新建，201，默认启用；超上限 400 明示，模型不可用 400 |
| PATCH /automations/{id} | 改名称、指令、排期、模型、smartSearch，只传要改字段 |
| DELETE /automations/{id} | 逻辑删除，204，历史执行记录保留 |
| PUT /automations/{id}/enabled | 启用或暂停，恢复重算下次执行 |
| POST /automations/{id}/run | 立即运行一次，202，不影响原排期；暂停中也可运行；已有执行中 409 |
| GET /automations/{id}/runs | 执行记录倒序分页，含结果会话、摘要、失败原因 |

本人隔离：非本人任务一律 404 不暴露存在性；首次强制改密未完成 403。创建、修改、删除、启停、立即运行、执行成败、自动暂停均记审计，只记名称排期状态不记指令全文。管理员设置读写走既有 GET/PUT /admin/settings，`automationLimitPerUser` 变更进同一审计（models.settings_update 记新旧值），立即生效。

## 四、聊天创建

- 意图判定走 Embedding 语义路由：`automation_create` 与 `negated_automation` 通用排期原型（中英日韩西法德多语种，只表达多久一次、几点、每次做什么，不含行业主题），禁止关键词硬匹配冒充；否定表达（不要建、只问做法）抑制创建。带附件的消息不建任务，先分析附件。
- 立即执行与定时创建语义对照：`immediate_tool` 通用原型表达本轮调用已添加的工具或技能并直接交付（含无明确时间词的“调用某技能帮我做某事”，默认本轮交付）。创建定时任务是持久副作用，门槛校准（2026-12-28 真机误判后收紧）：旧门槛（排期分数达到 0.50 且仅高于 `immediate_tool` 0.04）被“调用周报生成 skills 帮我写一篇周报”越过误判为创建定时任务；现排期分数须达到高置信线 0.68，且明显高于本轮执行类意图（`immediate_tool` 与 `tool_action` 取高者）至少 0.12，才进入结构化抽取；近阈值保守保留的排期标签不直接创建，两者接近时优先本轮执行、不猜测建任务。漏建可改说法或去自动化页手动建，误建会留下持久任务，门槛宁严勿松。例如“调用周报生成 skills 帮我写一篇周报”走工具或技能路线并显示“正在执行任务”；“以后每周五下午五点自动调用周报技能生成周报”才显示“正在创建定时任务”。
- 路由分数日志：语义路由每次分类在主服务日志记一行全标签分数与命中标签（`语义路由分数 version=... labels=... scores=...`），排期分数进入留意区时再记一行自动化门槛判定（`语义路由自动化门槛 automation=... immediate=... tool=... passed=...`）；只记分数与标签，不记问题正文。误判排查先看这两行分数，再决定是否校准门槛，禁止凭感觉调阈值。
- 命中后用公司指定 chat 模型结构化抽取名称、指令、排期、是否联网：本轮选用模型已标记公司指定优先，否则企业默认模型已指定才用；无公司指定模型不把原话发给未指定模型，回复明示去自动化页手动建或请管理员标记。
- 抽取结果经同一排期校验：不确定、缺名称指令或排期不合规只追问缺失一项，绝不猜测乱建；超上限回复明示上限未创建。创建成功在聊天回复确认任务名称、排期人话、下次执行上海时间与联网口径，并提示可在自动化页暂停修改删除。创建与本轮问答同一事务提交。
- 无 Embedding 或语义路由不可用时透明降级：降级文案明示「如需创建定时任务，请去自动化页手动新建」，不用关键词假装识别。
- 自动化执行会话内不递归创建：执行指令即使像排期表达也只按本次执行处理，回复明示不会再建新任务。

## 五、执行与通知

- 到期或立即运行建一条执行记录（running），以创建者本人权限建任务会话（`conversations.automation_id` 关联本任务、标题为任务名），发送执行指令后等待回答终态；结果会话与回答消息标识回写执行记录，成功摘要取回答开头。
- 结果通知只发一条：成功 `automation_done`、失败 `automation_failed`，标题含任务名，正文为摘要或失败原因，跳转目标优先结果会话。聊天域对自动化会话抑制 `task_done`/`task_failed`，聊天创建确认也不发任务通知，避免同一结果两条通知。
- 失败自动重试一次：同一执行记录 `attempt_count` 计数（首次 1、重试后 2），默认延迟 60 秒（`AUTOMATION_RETRY_DELAY_SECONDS`），第一次失败不发通知，第二次仍失败才发失败通知；重试建新结果会话，旧失败会话保留。任务已删除、创建者停用、需人工确认属不可重试终态，其中删除与停用不发通知。
- 并发：同任务已有执行中时立即运行 409、到期跳过本档；全进程同时执行数受 `AUTOMATION_MAX_CONCURRENCY`（默认 2）限制，防打满模型服务。

## 六、防重复与重启恢复

三层防重复，任一层失效其余兜底：

1. 到期领取逐任务行锁（跳过被锁行），推进 `next_run_at` 与建执行记录同一事务；
2. `automation_runs.trigger_key` 与任务组成唯一索引，定时档键含排期时刻，多 worker 重复建记录被唯一约束拦下；
3. 执行租约 CAS 领取（`lease_until`）与终态行锁落定，重复调度只有一处真正执行、终态只落一次；通知与终态同一事务并写 `notified_at`，不重复发。

重启恢复：巡检 worker 启动先跑一轮——到期任务补跑一次、租约过期记录判定原进程已死（未用满尝试排立即重试、用满落失败并通知）、等待重试到期继续领取。单次执行超时默认 1800 秒（`AUTOMATION_RUN_TIMEOUT_SECONDS`，同时作租约时长），等结果超时按失败重试口径处理，生成本身不被等待超时取消。

## 七、配置

`server/.env` 可调，缺省即下表默认值；改后重启主服务生效。

| 配置 | 默认 | 说明 |
|---|---|---|
| AUTOMATION_WORKER_ENABLED | true | 调度巡检开关；多实例只开一台；关闭后到期不执行，立即运行仍可用 |
| AUTOMATION_PATROL_INTERVAL_SECONDS | 30 | 巡检间隔秒数，到期最迟约半分钟触发 |
| AUTOMATION_PATROL_BATCH_SIZE | 20 | 单轮最多领取到期任务数 |
| AUTOMATION_MAX_CONCURRENCY | 2 | 同时执行任务数上限 |
| AUTOMATION_RUN_TIMEOUT_SECONDS | 1800 | 单次执行等结果超时与租约秒数 |
| AUTOMATION_RETRY_DELAY_SECONDS | 60 | 失败自动重试延迟秒数 |

启动日志：巡检开启打「自动化调度巡检 worker 已启动 interval=30s」，关闭明示未启用原因。

## 八、数据增量（012）

先备份，再在服务器按本地先行流程 git pull 后执行 `docs/sql/012_automation.sql`，脚本幂等可重复执行，每字段带 COMMENT：

- automations 加 model_id、smart_search、interval_minutes、weekdays（JSON 多选）、last_status；frequency 注释补 interval、run_time 改可空；存量 weekly 旧单选回填 weekdays；加到期巡检索引。
- enterprise_settings 加 automation_limit_per_user 默认 20，存量越界值归一为 20。
- automation_runs 加 assistant_message_id、result_summary、trigger_key、attempt_count、next_retry_at、lease_until、notified_at；加触发唯一索引与重试、租约巡检索引；status 注释统一 success 口径。

在腾讯云服务器执行（命令可直接复制，密码在提示时输入，不要写进命令）：

```bash
# 进项目目录（按开发机实际路径调整）
cd ~/savawork
# 拉取最新代码，只允许快进，避免服务器本地改动被合并进来
git pull --ff-only
# 备份当前库，文件名带日期；--no-tablespaces 避开 PROCESS 权限报错
mysqldump --no-tablespaces -u savawork -p savawork > ~/backup-before-012-$(date +%F).sql
# 执行增量脚本，幂等，重复执行已存在的列与索引自动跳过
mysql -u savawork -p savawork < docs/sql/012_automation.sql
```

执行后核对新列、新索引与上限值（新列应返回 13 行、注释非空；新索引应返回 4 行；上限应为 20 或管理员已调值）：

```bash
mysql -u savawork -p savawork -e "SELECT TABLE_NAME, COLUMN_NAME, COLUMN_COMMENT FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = DATABASE() AND ((TABLE_NAME = 'automations' AND COLUMN_NAME IN ('model_id','smart_search','interval_minutes','weekdays','last_status')) OR (TABLE_NAME = 'enterprise_settings' AND COLUMN_NAME = 'automation_limit_per_user') OR (TABLE_NAME = 'automation_runs' AND COLUMN_NAME IN ('assistant_message_id','result_summary','trigger_key','attempt_count','next_retry_at','lease_until','notified_at'))) ORDER BY TABLE_NAME, ORDINAL_POSITION; SELECT TABLE_NAME, INDEX_NAME FROM information_schema.STATISTICS WHERE TABLE_SCHEMA = DATABASE() AND INDEX_NAME IN ('idx_auto_due_alive','uk_run_trigger','idx_run_retry','idx_run_lease') GROUP BY TABLE_NAME, INDEX_NAME; SELECT automation_limit_per_user FROM enterprise_settings;"
```

核对无误后重启主服务并健康检查，启动日志应含「自动化调度巡检 worker 已启动」：

```bash
# 按现有方式重启主服务（停旧进程后在 server/ 下启动，开发联调绑 0.0.0.0）
cd ~/savawork/server
uv run uvicorn app.main:app --host 0.0.0.0 --port 8000
# 另开终端健康检查，应全 ok
curl -s http://127.0.0.1:8000/health
```

## 九、验证清单

部署顺序：本地提交推送 → 服务器 git pull → 备份并执行 012 → 重启主服务看启动日志含自动化巡检 worker → 逐项验证：

1. 自动化页新建每天任务：列表显示下次执行时间为上海时刻换算正确，执行记录为空。
2. 新建每 60 分钟 interval 任务与每周一三五多选任务：排期回显正确，下次执行符合预期。
3. 每月 31 号任务在 2 月下次执行落月末（可用改系统时间或看纯逻辑测试结果对照）。
4. 暂停任务等过排期时刻：不执行、无新记录无通知；恢复后下次执行为未来最近一档，不补跑错过档。
5. 立即运行：返回执行中，完成后任务会话有结果、只收到一条 automation_done 通知、执行记录 success 带摘要；执行中再点立即运行返回 409。
6. 指令改成必然失败（如模型停用后运行）：第一次失败无通知、约 60 秒后自动重试，第二次失败只收到一条 automation_failed。
7. 删除任务：列表消失、到期不执行，执行记录仍可查；再新建可占用释放的名额。
8. 上限：管理员把 automationLimitPerUser 改为当前任务数，再新建返回 400 明示上限；调回 20 后可新建；企业设置审计能查到上限新旧值。
9. 聊天创建：普通聊天说「每个工作日早上九点汇总昨天的销售数据」，回复确认名称、排期与下次执行，自动化页能看到该任务；说「每天帮我处理一下」信息不全时只追问不建任务；说「不要建定时任务，只告诉我怎么设置」不创建。另说「调用周报生成 skills 帮我写一篇周报」应立即执行技能并生成本篇周报，不显示创建定时任务；说「以后每周五下午五点自动调用周报技能生成周报」才创建定时任务。
10. 无 Embedding 场景（或临时停用默认 embedding）：聊天降级文案明示去自动化页手动建，不假装识别创建。
11. 重启主服务：到期未执行任务补跑一次；执行中重启，记录经租约过期重试或落失败，不卡在 running、不重复通知。
12. 停用创建者账号后到期：任务自动暂停、不执行、不通知；恢复账号后手动启用才继续。

纯逻辑测试：`server/tests/test_automation.py` 覆盖排期计算（interval、工作日跨周末、每周多选、每月跨月月末、时区换算、错过跳过）、上限判定、状态映射、抽取解析校验与语义路由自动化标签及降级文案，本地 `python3 -m unittest tests.test_automation -v`（在 server 目录）可跑，不依赖数据库。
