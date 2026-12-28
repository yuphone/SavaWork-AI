# 管理统计实现说明

管理统计域的用量总览、按员工统计、用量 CSV/XLSX 导出、低分回答复盘、员工对话查看与操作审计的实现口径、接口，以及增量 SQL `011_admin_stats.sql` 的部署与验证清单。接口契约见 `docs/api/paths/admin.yaml`。

## 一、功能口径

- 全部接口仅管理员可调用：未登录返回 401，普通员工返回 403。前端管理入口只对管理员显示，但判权以服务端为准，不能只靠隐藏入口。
- 日期参数 `from` / `to` 是 Asia/Shanghai 自然日，含首尾两天；不传时为最近 30 天（今天往前 29 天到今天）。单次最多 366 天，起始日晚于结束日或跨度超限返回 400。数据库时间仍按全站口径以 UTC 存储，统计时换算到上海自然日，不能直接按 UTC 日期截断。
- 消息数只算当前分支、未删除的消息，提问与回答都计；重新生成或修改问题替代掉的旧分支不重复计。会话数只算范围内新建且未删除的会话。
- token 用量取全部模型调用类型（聊天、上下文摘要、向量化、重排序）的输入加输出，含重新生成产生的调用；它反映真实消耗，与消息数的当前分支口径不同，两者不要强行对齐。
- 平均评分只统计已评分的当前分支回答；范围内无评分时省略 `averageRating`，不下发 0 冒充真实低分。
- 低分是评分严格低于企业低分阈值，默认阈值 6，即 0 到 5 分为低分；阈值由管理员在企业设置中修改，与聊天域评分进入复盘的口径一致。
- 统计只给 token 数，不折算金额：各企业模型来源与单价不同，成本折算待单价配置口径定版后再做，不在本期范围。

## 二、接口（契约 docs/api/paths/admin.yaml）

| 接口 | 说明 |
| --- | --- |
| GET /api/v1/admin/stats/overview?from&to | 用量总览：活跃员工、新建会话、消息、总 token、平均评分、低分回答数，及按天趋势、按来源端、按模型拆分 |
| GET /api/v1/admin/stats/users?from&to&sort&page&pageSize | 按员工统计，页码分页，含范围内零活动员工 |
| GET /api/v1/admin/stats/export?from&to&format | 导出按员工用量明细，format 为 xlsx（缺省）或 csv，全量不分页 |
| GET /api/v1/admin/low-score-messages?status&from&to&page&pageSize | 低分回答列表，status 为 pending（缺省）或 handled，日期按回答时间 |
| POST /api/v1/admin/low-score-messages/{messageId}/handle | 标记低分已复盘，可带处理说明 |
| GET /api/v1/admin/conversations?userId&kind&keyword&page&pageSize | 员工对话列表，含已逻辑删除会话并标明状态 |
| GET /api/v1/admin/conversations/{conversationId}/messages | 游标分页查看某会话全部消息，查看动作记审计 |
| GET /api/v1/admin/audit-logs?userId&action&platform&from&to&page&pageSize | 操作审计列表，日期按操作时间 |

分页沿用全站口径：列表页码分页，每页可选 10/20/30/50/100、默认 10；对话消息游标分页。

### 1. 用量总览

- 按天趋势范围内每天一行，零活动日也保留零值行，前端画趋势图不断档。
- 按来源端桌面（desktop）、网页（web）、手机（mobile）三端齐全，零值也下发；消息来源端取消息创建时的来源标记。
- 按模型按用量倒序，含回答数与 token 数；历史用量无模型标识时归入 `unknown`（未知模型），不丢弃。

### 2. 按员工统计

- 每位未删除员工一行，含范围内零活动员工；已删除员工不出现在列表，其历史用量仍计入总览总量。
- `sort` 可选 messages（缺省）、tokens、rating，均倒序；按评分排序时无评分员工排最后；同值按邮箱稳定排序，翻页不跳行。
- 每行含会话数、消息数、token 数、平均评分（无评分省略）与最近活跃时间。

### 3. 用量导出（CSV / XLSX）

- 导出指定范围的按员工用量明细，全量不分页，按总 token 倒序，含零活动员工。
- 列固定为：员工ID、姓名、邮箱、会话数、消息数、输入Token、输出Token、总Token、平均评分、低分回答数、最近活跃时间；无评分留空，不填 0。
- CSV 为 UTF-8 带 BOM，Excel 直接打开中文不乱码；姓名、邮箱等文本列做防公式注入处理，以 `=`、`+`、`-`、`@` 等开头的单元格不被 Excel 当公式执行。XLSX 冻结首行。
- 文件名 `savawork-usage-YYYYMMDD-YYYYMMDD.csv` / `.xlsx`，日期为统计范围起止日，经 Content-Disposition 下发。
- 导出动作记入审计 `admin.stats_export`。导出文件含员工邮箱，属企业内部资料，管理员下载后按内部文件保管，不随手外发。

### 4. 低分复盘

- 列表以当前评分为准：当前评分严格低于阈值的当前分支回答才进列表，含原提问、回答全文、员工纠错反馈与处理状态。
- 阈值上调后新纳入的低分，即使尚无复盘记录也进待复盘；评分改到阈值及以上即退出列表。`handled` 只含管理员真正处理过的，改分退出不冒充已复盘。
- 待复盘按评分升序、回答时间升序（最低分、最久的先处理）；已复盘按处理时间倒序。
- 标记处理可带处理说明（最多 500 字，如已补充资料、已修正知识库），请求体可整体省略；重复处理更新处理人、说明与时间。处理动作记审计 `admin.low_score_handle`，审计不记处理说明全文。
- 回答不存在、已删除、已被新分支替代、未评分或当前已不低于阈值时，标记处理统一返回 404。
- 低分首次进入待复盘时通知全部管理员的触发点见 `docs/serve/notifications-plan.md`，本域只负责列表与处理。

### 5. 员工对话查看

- 管理员可按员工、类型（chat / task）筛选并按标题搜索全企业对话；已逻辑删除的会话也列出并标明删除状态，供追溯，不与未删除混淆。
- 打开对话内容用游标分页读取全部消息，页内按时间正序，结构同聊天域 Message；查看动作本身记入审计，管理员看过谁的对话可追溯。

### 6. 操作审计

- 覆盖登录、资料增删改、权限变更、审批、分享、导出、设置变更等关键操作，每条含操作人、动作、对象、来源端与时间，按操作时间倒序。
- 支持按操作人、动作（精确匹配，如 `document.delete`、`access.approve`、`admin.stats_export`）、来源端与时间筛选。
- 审计只追加不修改，本接口只读；被逻辑删除的操作对象也留痕。系统自动动作操作人姓名显示「系统」。
- 详情脱敏后拼成可读文本下发，密码、令牌、密钥、回答正文等敏感内容不进审计详情、不下发。

## 三、数据与 SQL（011 增量）

- 本域用到的 `usage_records`、`low_score_reviews`、`audit_logs`、`conversations`、`messages` 表与字段已由 `docs/sql/001_init.sql` 建好，`docs/sql/005_chat.sql` 已补低分状态、评分快照与用量 token 估算列；本次不加表、不加列、不改数据。
- 增量 `docs/sql/011_admin_stats.sql` 只补五个统计查询索引，避免按时间范围聚合全表扫描：

| 索引 | 表 | 用途 |
| --- | --- | --- |
| idx_msg_created_stats | messages | 按时间范围聚合当前分支消息、平均评分与低分计数 |
| idx_conv_created_stats | conversations | 新建会话数与按员工会话数按时间范围聚合 |
| idx_usage_created_stats | usage_records | 总 token、按模型与按员工用量按时间范围聚合 |
| idx_audit_created_platform | audit_logs | 审计按操作时间倒序分页与按来源端筛选 |
| idx_lsr_status_reviewed | low_score_reviews | 已复盘列表按状态过滤后按处理时间倒序 |

- 脚本幂等：加索引前先查 information_schema，不存在才加，可重复执行（MySQL 8 不支持 ADD INDEX IF NOT EXISTS）。前提是 001 与 005 已执行，未执行先按序执行再跑本脚本。
- 回滚只逐个 DROP INDEX，不影响数据，命令见 011 文件末尾注释。

## 四、部署清单（011 SQL 与后端上线）

顺序：本地 Mac 先写好代码与文档、提交 Git 推送，服务器再拉取执行；绝不直接在服务器改文件。

### 1. 服务器拉代码

```bash
# 进项目目录（按开发机实际路径调整）
cd ~/savawork
# 拉取最新代码，只允许快进，避免服务器本地改动被合并进来
git pull --ff-only
```

### 2. 备份后执行 011

```bash
# 备份当前库，文件名带日期；--no-tablespaces 避开 PROCESS 权限报错
mysqldump --no-tablespaces -u savawork -p savawork > ~/backup-before-011-$(date +%F).sql
# 执行增量索引脚本，幂等，重复执行已存在的索引自动跳过
mysql -u savawork -p savawork < docs/sql/011_admin_stats.sql
```

注意：加索引会短暂锁表，数据量大时挑低峰执行；执行中不要中断，中断后重跑脚本即可（已加的索引会跳过）。

### 3. 执行后核对（应返回 5 行、五个新索引）

```sql
SELECT TABLE_NAME, INDEX_NAME, GROUP_CONCAT(COLUMN_NAME
       ORDER BY SEQ_IN_INDEX) AS columns_in_index
FROM information_schema.STATISTICS
WHERE TABLE_SCHEMA = DATABASE()
  AND INDEX_NAME IN ('idx_msg_created_stats',
      'idx_conv_created_stats', 'idx_usage_created_stats',
      'idx_audit_created_platform', 'idx_lsr_status_reviewed')
GROUP BY TABLE_NAME, INDEX_NAME
ORDER BY TABLE_NAME, INDEX_NAME;
```

预期列顺序与第三节表格一致：messages 为 created_at、deleted_at、superseded_at、role、score；conversations 为 created_at、deleted_at、owner_user_id；usage_records 为 created_at、deleted_at、user_id、model_id；audit_logs 为 created_at、platform；low_score_reviews 为 status、reviewed_at。少一行或列序不对，先停下反馈，不要带病重启上线。

### 4. 重启主服务并健康检查

```bash
# 按现有方式重启主服务（停旧进程后在 server/ 下启动，开发联调绑 0.0.0.0）
cd ~/savawork/server
uv run uvicorn app.main:app --host 0.0.0.0 --port 8000
# 另开终端健康检查，应全 ok
curl -s http://127.0.0.1:8000/health
```

无新增配置项、无新第三方依赖时不用改 `server/.env`、不用装包；若上线批次另带依赖变更，按该批次文档用腾讯云镜像同步（清华源备选），不在本说明内重复。

## 五、验证清单（逐项打勾回报）

准备：管理员账号与普通员工账号各一，范围内已有真实聊天、评分与模型用量。

1. 判权：普通员工调总览、导出、低分、审计任一接口预期 403，未登录预期 401；管理员正常返回。桌面端普通员工看不到管理入口。
2. 日期口径：不传 from/to 预期最近 30 天；传单日（from=to）只统计上海自然日当天；跨度 367 天或起始日晚于结束日预期 400 并有明确提示。
3. 总览对账：挑一个小范围，消息数、会话数与页面实际记录抽查一致；重新生成过的回答旧分支不重复计消息，但 token 含两次调用；按天趋势零活动日有零值行，三端拆分齐全，按模型倒序。
4. 按员工：零活动员工也在列表；三种排序各切一次，评分排序无评分员工在最后；翻页不重不漏。
5. 导出 CSV：下载后用 Excel 打开，预期中文不乱码、列与第二节一致、按总 token 倒序、零活动员工在内、无评分留空、文件名带起止日期；姓名以 `=` 开头的测试员工导出后单元格不当公式执行。
6. 导出 XLSX：打开预期首行冻结、数据与同一范围 CSV 一致。两次导出后到审计列表按动作 `admin.stats_export` 筛选，预期两条记录、操作人与来源端正确。
7. 低分复盘：给一条回答打低于阈值的分，预期进待复盘且排序靠前（最低分最久先）；带说明标记已复盘后进已复盘列表，处理人、说明、时间齐全；重复处理更新说明与时间。把另一条低分改到阈值以上，预期退出待复盘且不出现在已复盘。审计按 `admin.low_score_handle` 筛选有记录且不含说明全文。
8. 阈值联动：管理员上调低分阈值后，原本不低分的回答预期新进待复盘；调回后退出。验证完把阈值改回企业原值。
9. 员工对话：按员工、类型、标题关键词各筛一次；逻辑删除一个测试会话后管理员列表仍能看到并标明已删除；打开其消息能读全，审计里有本次查看记录。
10. 审计：按操作人、动作、来源端、时间各筛一次结果正确；抽查登录、资料删除、审批、导出记录齐全，详情无密码、令牌、密钥与回答正文。
11. 中英文：切换语言后管理统计页面文案完整、数字与日期格式正常。

## 六、未做与待办

- token 成本金额折算未做：待模型单价配置口径（企业模型与个人模型分别如何计价）定版后再加，不先用写死单价冒充。
- 定时自动导出、用量超额告警未做，后续按企业需求评估；触发条件为真实用量量级与管理诉求明确后。
- 审计日志保留期限与归档清理未做，后续按量评估；清理前须先定保留期并记审计，不能静默删。
- 统计缓存未做：当前靠 011 索引实时聚合，数据量增长到聚合明显变慢时再评估预聚合或缓存，届时须处理权限与时效失效。
