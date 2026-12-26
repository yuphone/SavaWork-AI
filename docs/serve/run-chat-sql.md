# 执行聊天/任务域增量 SQL

前提：聊天契约与 `docs/sql/005_chat.sql` 已评审确认，本地 Mac 已提交 Git 并推送，服务器已准备拉取。评审确认前不要执行本文件，也不要先写依赖新字段的前后端代码。

增量文件是 `docs/sql/005_chat.sql`。它复用现有会话、消息、附件、出处、用量与低分复盘表，补任务状态、消息分支与替代、幂等键、意图路由、待确认承接、评分反馈、附件解析状态、公司指定模型标记，并新建长会话上下文摘要表 `conversation_context_summaries`。脚本可重复执行；回滚语句在 SQL 文件末尾，默认不执行。

## 第一步：本地提交并推送

在 Mac 项目根目录确认改动后提交 Git 并推送。不要直接在服务器改文件。

```bash
cd /Users/xuyupeng/Software/SavaWork-AI
git status
git add docs/api docs/sql docs/serve/run-chat-sql.md README.md
git commit -m "docs: 聊天域契约与005增量SQL"
git push
```

提交前先看 `git status`，不要把无关文件、密钥或 `.env` 一起提交。

## 第二步：服务器拉最新代码并检查文件

```bash
cd ~/savawork && git pull
ls -l docs/sql/005_chat.sql docs/serve/run-chat-sql.md
```

能看到两个文件再往下。看不到说明本地还没推送，或服务器没拉到最新提交，先停下核对。

## 第三步：执行前备份与检查

先备份数据库。备份文件名带日期时间，放在服务器当前用户目录下，不要提交 Git。

```bash
mysqldump -u savawork -p --single-transaction --no-tablespaces savawork > ~/savawork-before-005-$(date +%Y%m%d%H%M%S).sql
ls -lh ~/savawork-before-005-*.sql
```

再检查 MySQL 版本、既有表和存量数据口径：

```bash
mysql -u savawork -p savawork -e "SELECT VERSION() AS mysql_version; SHOW TABLES LIKE 'conversations'; SHOW TABLES LIKE 'messages'; SHOW TABLES LIKE 'chat_attachments'; SHOW TABLES LIKE 'models'; SELECT status, COUNT(*) AS cnt FROM messages GROUP BY status; SELECT COUNT(*) AS score_zero_count FROM messages WHERE score = 0; SELECT scope, COUNT(*) AS cnt FROM models WHERE deleted_at IS NULL GROUP BY scope;"
```

检查要点：

- MySQL 应为 8.0。
- `conversations`、`messages`、`chat_attachments`、`models` 四张表都存在，说明 001 已执行。
- `messages.status` 若有 `pending`，005 会改成契约口径 `generating`。
- `score_zero_count` 是旧结构默认 0 的数量。执行 005 时，无低分复盘记录的旧 0 分会改成 `NULL` 表示未评分；已有低分复盘记录的保留真实 0 分。只在 `score` 首次改为可空时转换，重复执行不会改以后真实评出的 0 分。
- 个人模型执行后 `company_designated` 必须全部为 0；企业模型初始也为 0，表示企业尚未指定。公司指定模型是企业自主设置，管理员后续可按企业决定把在线或私有化部署的企业模型标记为 1，数据库不写死厂商或部署方式。

## 第四步：执行增量 SQL

```bash
cd ~/savawork && mysql -u savawork -p savawork < docs/sql/005_chat.sql
```

输入数据库密码，无报错输出即执行完成。脚本可重复执行；若中途报错，先保留完整报错，不要改服务器上的 SQL 文件，回本地 Mac 修正、提交、推送后重新拉取。

## 第五步：验证表、字段、注释与索引

```bash
mysql -u savawork -p savawork -e "SHOW FULL COLUMNS FROM conversations; SHOW FULL COLUMNS FROM messages; SHOW FULL COLUMNS FROM chat_attachments; SHOW FULL COLUMNS FROM conversation_context_summaries; SHOW FULL COLUMNS FROM models LIKE 'company_designated'; SHOW FULL COLUMNS FROM usage_records; SHOW FULL COLUMNS FROM low_score_reviews; SHOW INDEX FROM messages;"
```

逐项核对：

- `conversations` 有 `task_status`、`generating_message_id`。
- `messages.score` 可空，`NULL` 表示未评分，0 表示真实评 0 分；有 `feedback`、`route`、`client_request_id`、`superseded_at`、`error_code`、`last_event_id`。
- `chat_attachments.conversation_id` 可空，表示先上传后绑定；有 `category`、`parse_status`、`analysis_mode`、`extracted_text`、`expires_at`。
- 新表 `conversation_context_summaries` 存在，表和字段都有中文注释。
- `models.company_designated` 默认值为 0，表示企业尚未指定；个人模型全部为 0。
- `usage_records` 有 `summary_id`、`token_estimated`，`call_type` 注释含 `context_summary`。
- `low_score_reviews` 有 `status`、`score_snapshot`、`feedback_snapshot`、`resolved_at`。
- `messages` 有唯一索引 `uk_msg_conv_client`，以及当前分支、生成状态、父消息索引。

再执行数据口径验证：

```bash
mysql -u savawork -p savawork -e "SELECT COUNT(*) AS pending_count FROM messages WHERE status = 'pending'; SELECT COUNT(*) AS personal_designated_count FROM models WHERE scope = 'personal' AND company_designated <> 0; SELECT COUNT(*) AS summary_table_count FROM information_schema.TABLES WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'conversation_context_summaries';"
```

预期：`pending_count` 为 0，`personal_designated_count` 为 0，`summary_table_count` 为 1。

## 第六步：失败与回滚

执行失败时先停服务端新代码发布，保留报错和备份文件，不要在服务器直接改 SQL。回本地 Mac 修正后重新提交、推送、拉取，再执行；脚本的加列和加索引都有重复执行防护。

确需回滚时，先确认聊天域新代码未上线或已停用，并再次备份。然后打开本地 `docs/sql/005_chat.sql` 文件末尾的回滚语句，逐段复制执行。回滚会删除新增列、索引和上下文摘要表，路由、反馈、附件提取文本、摘要与公司指定标记数据会丢失；`messages.score` 回滚前要先处理 `NULL`，`chat_attachments.conversation_id` 回滚前要先处理未绑定附件。

验证通过后告诉 Muse，再开始写聊天/任务域服务端与桌面端代码。
