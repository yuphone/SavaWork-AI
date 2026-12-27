# 执行 MinerU 解析对接增量 SQL

前提：MinerU 主服务对接说明 `docs/serve/mineru-integration-plan.md` 四项与契约/SQL 评审五项均已拍板（见该文件第九、十一节），契约增量（`docs/api/paths/knowledge.yaml`、`docs/api/openapi.yaml`、`docs/api/internal/parse-service.yaml`）与 `docs/sql/006_parse.sql` 已按拍板写回，本地 Mac 已提交 Git 并推送，服务器已准备拉取。本地提交推送前不要执行本文件，也不要先写依赖新字段的前后端代码。

增量文件是 `docs/sql/006_parse.sql`。`document_elements` 元素表与 `ingestion_tasks` 入库任务表已在 `001_init.sql` 建好，本文件不重建，只补解析对接字段：资料与版本的解析档位、页数、元素数、失败代码、图片表格摘要状态与进度计数；元素的图注、内容哈希、摘要状态与模型；任务的协议版本、档位、MinerU 版本、耗时、尝试次数、失败代码、下次重试时间与结果包清单。脚本可重复执行；回滚语句在 SQL 文件末尾，默认不执行。

## 第一步：本地提交并推送

在 Mac 项目根目录确认改动后提交 Git 并推送。不要直接在服务器改文件。

```bash
cd /Users/xuyupeng/Software/SavaWork-AI
git status
git add docs/api docs/sql/006_parse.sql docs/serve/mineru-integration-plan.md docs/serve/run-parse-sql.md README.md
git commit -m "docs: MinerU解析对接契约与006增量SQL"
git push
```

提交前先看 `git status`，不要把无关文件、密钥或 `.env` 一起提交。

## 第二步：服务器拉最新代码并检查文件

```bash
cd ~/savawork && git pull
ls -l docs/sql/006_parse.sql docs/serve/run-parse-sql.md docs/api/internal/parse-service.yaml
```

能看到三个文件再往下。看不到说明本地还没推送，或服务器没拉到最新提交，先停下核对。服务器当前分支若未设置 upstream，用显式拉取：`git pull --ff-only origin <当前分支名>`。

## 第三步：执行前备份与检查

先备份数据库。备份文件名带日期时间，放在服务器当前用户目录下，不要提交 Git。`--no-tablespaces` 避免普通账号缺 PROCESS 权限时 mysqldump 报错。

```bash
mysqldump -u savawork -p --single-transaction --no-tablespaces savawork > ~/savawork-before-006-$(date +%Y%m%d%H%M%S).sql
ls -lh ~/savawork-before-006-*.sql
```

再检查 MySQL 版本、既有表和存量数据口径：

```bash
mysql -u savawork -p savawork -e "SELECT VERSION() AS mysql_version; SHOW TABLES LIKE 'documents'; SHOW TABLES LIKE 'document_versions'; SHOW TABLES LIKE 'document_elements'; SHOW TABLES LIKE 'ingestion_tasks'; SELECT status, COUNT(*) AS cnt FROM documents WHERE deleted_at IS NULL GROUP BY status; SELECT COUNT(*) AS element_count FROM document_elements WHERE deleted_at IS NULL; SELECT task_type, status, COUNT(*) AS cnt FROM ingestion_tasks WHERE deleted_at IS NULL GROUP BY task_type, status;"
```

检查要点：

- MySQL 应为 8.0。
- `documents`、`document_versions`、`document_elements`、`ingestion_tasks` 四张表都存在，说明 001 已执行；元素表与任务表是 001 已建的，本文件只补字段。
- 资料状态分布记下来，尤其 `ready` 的存量资料数：执行后其摘要状态保持 `pending`、总数为 0，等对接代码上线后自动排队补一轮（有元素补摘要、无元素先重解析再补，不用人工逐份），第五步 `ready_pending_count` 应等于这个存量 `ready` 数；`pending_parse` 的同样保持 `pending` 等解析对接代码上线后处理。
- 元素存量若已有摘要正文，执行后其摘要状态置 `done`；图片与表格元素无摘要的留在 `pending`。

## 第四步：执行增量 SQL

```bash
cd ~/savawork && mysql -u savawork -p savawork < docs/sql/006_parse.sql
```

输入数据库密码，无报错输出即执行完成。脚本可重复执行；若中途报错，先保留完整报错，不要改服务器上的 SQL 文件，回本地 Mac 修正、提交、推送后重新拉取。

## 第五步：执行后核对

```bash
mysql -u savawork -p savawork -e "SHOW FULL COLUMNS FROM documents LIKE 'summary%'; SHOW FULL COLUMNS FROM documents LIKE 'parse_tier'; SHOW FULL COLUMNS FROM document_versions LIKE 'summary%'; SHOW FULL COLUMNS FROM document_elements LIKE 'summary%'; SHOW FULL COLUMNS FROM document_elements LIKE 'content_hash'; SHOW FULL COLUMNS FROM ingestion_tasks LIKE 'failure_code'; SHOW INDEX FROM document_elements; SHOW INDEX FROM ingestion_tasks; SELECT summary_status, COUNT(*) AS cnt FROM documents WHERE deleted_at IS NULL GROUP BY summary_status; SELECT COUNT(*) AS ready_pending_count FROM documents WHERE status = 'ready' AND summary_status = 'pending' AND summary_total_count = 0 AND deleted_at IS NULL;"
```

核对要点：

- `documents` 有 `summary_status`、`summary_done_count`、`summary_total_count`、`parse_tier`、`page_count`、`element_count`、`failure_code`、`parsed_at`，注释齐全。
- `document_versions` 有对应的每版本解析与摘要字段及 `content_hash`。
- `document_elements` 有 `element_key`、`caption`、`file_ref`、`content_hash`、`summary_status`、`summary_model` 等字段，索引含 `idx_de_summary`、`idx_de_hash`、`idx_de_doc_page`、`idx_de_version_key`。
- `ingestion_tasks` 有 `protocol_version`、`tier`、`mineru_version`、`duration_ms`、`attempt_count`、`failure_code`、`next_retry_at`、`result_manifest`，索引含 `idx_it_retry`，状态注释含 `cancelled`。
- `ready_pending_count` 应等于第三步记下的存量 `ready` 资料数（不再要求为 0）：存量已就绪资料摘要状态保持 `pending`、总数为 0，等对接代码上线后自动排队补一轮（有元素补摘要、无元素先重解析再补），补完后该计数自然归零。若执行前已有资料带摘要进度（总数大于 0），不在此计数内，按实际差额核对。

核对无误后重启主服务，确认健康检查正常，再进入解析对接代码联调（开发机 CPU 小文件先行，见对接说明第九节第 3 项）。

## 回滚说明

回滚语句在 `docs/sql/006_parse.sql` 文件末尾注释中，默认不执行。回滚会删除本文件新增的列与索引，已写入的摘要状态、进度计数、解析档位与任务明细会丢失。确需回滚时：先按第三步备份，再把文件末尾回滚语句复制出来手动执行，执行后按第五步核对列与索引已删除，并确认服务端代码已回退到不依赖新字段的版本。不要在未备份时回滚。
