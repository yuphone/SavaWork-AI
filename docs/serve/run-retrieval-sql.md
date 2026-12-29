# 执行知识库检索接入增量 SQL

前提：知识库检索接入实现说明 `docs/serve/retrieval-plan.md` 已评审，契约增量（`docs/api/paths/models.yaml` 模型类型加 `reranker`、`docs/api/paths/knowledge.yaml` 资料索引状态字段）与 `docs/sql/007_retrieval.sql` 已按评审写回，本地 Mac 已提交 Git 并推送，服务器已准备拉取。本地提交推送前不要执行本文件，也不要先写依赖新字段的前后端代码。

增量文件是 `docs/sql/007_retrieval.sql`。本文件只补向量索引状态字段：`documents` 加 `index_status`、`index_done_count`、`index_total_count`（资料级索引状态与进度计数，资料库列表徽标直接读本表）；`document_elements` 加 `index_status`、`index_model`、`index_error`、`indexed_at`（元素级索引状态、向量模型标识、失败原因与完成时间），并加索引 `idx_doc_index`、`idx_de_index`。向量本体存 Milvus（部署见 `docs/serve/run-milvus-deploy.md`），MySQL 只存状态；重排序模型登记走模型域 `modelType=reranker`，模型表类型列为字符串，本文件不改模型表。脚本可重复执行；回滚语句在 SQL 文件末尾，默认不执行。

存量口径：新增列默认值即 `pending` / 0，存量已 `ready` 资料与已有元素执行后自动落为 `index_status=pending`、计数为 0，等向量化 worker 上线后自动排队全量补一轮，不用人工逐份触发；总数 `index_total_count` 待 worker 领取时按当前版本元素数确定。未 `ready` 的资料同样默认 `pending`，worker 只处理 `ready` 资料，解析完成转 `ready` 后自然进入索引队列。

## 第一步：本地提交并推送

在 Mac 项目根目录确认改动后提交 Git 并推送。不要直接在服务器改文件。

```bash
cd /Users/xuyupeng/Software/SavaWork-AI
git status
git add docs/api/paths/models.yaml docs/api/paths/knowledge.yaml docs/sql/007_retrieval.sql docs/serve/run-retrieval-sql.md README.md
git commit -m "docs: 知识库检索接入契约与007增量SQL"
git push
```

提交前先看 `git status`，不要把无关文件、密钥或 `.env` 一起提交。

## 第二步：服务器拉最新代码并检查文件

```bash
cd ~/savawork && git pull
ls -l docs/sql/007_retrieval.sql docs/serve/run-retrieval-sql.md
```

能看到两个文件再往下。看不到说明本地还没推送，或服务器没拉到最新提交，先停下核对。服务器当前分支若未设置 upstream，用显式拉取：`git pull --ff-only origin <当前分支名>`。

## 第三步：执行前备份与检查

先备份数据库。备份文件名带日期时间，放在服务器当前用户目录下，不要提交 Git。`--no-tablespaces` 避免普通账号缺 PROCESS 权限时 mysqldump 报错。

```bash
mysqldump -u savawork -p --single-transaction --no-tablespaces savawork > ~/savawork-before-007-$(date +%Y%m%d%H%M%S).sql
ls -lh ~/savawork-before-007-*.sql
```

再检查 MySQL 版本、既有表、006 字段与存量数据口径：

```bash
mysql -u savawork -p savawork -e "SELECT VERSION() AS mysql_version; SHOW TABLES LIKE 'documents'; SHOW TABLES LIKE 'document_elements'; SHOW FULL COLUMNS FROM documents LIKE 'summary_status'; SHOW FULL COLUMNS FROM document_elements LIKE 'summary_status'; SELECT status, COUNT(*) AS cnt FROM documents WHERE deleted_at IS NULL GROUP BY status; SELECT COUNT(*) AS element_count FROM document_elements WHERE deleted_at IS NULL;"
```

检查要点：

- MySQL 应为 8.0。
- `documents`、`document_elements` 两张表都存在，且都有 `summary_status` 列，说明 001 与 006 已执行；本文件在 006 字段之后追加索引字段，006 未执行时不要先执行本文件。
- 资料状态分布记下来，尤其 `ready` 的存量资料数：执行后其 `index_status` 应为 `pending`、计数为 0，第五步 `ready_pending_count` 应等于这个存量 `ready` 数；元素总数记下来，执行后元素 `index_status` 应全为 `pending`。

## 第四步：执行增量 SQL

```bash
cd ~/savawork && mysql -u savawork -p savawork < docs/sql/007_retrieval.sql
```

输入数据库密码，无报错输出即执行完成。脚本可重复执行（加列、加索引先查 `information_schema`，存量修正不重置已完成状态）；若中途报错，先保留完整报错，不要改服务器上的 SQL 文件，回本地 Mac 修正、提交、推送后重新拉取。

## 第五步：执行后核对

```bash
mysql -u savawork -p savawork -e "SHOW FULL COLUMNS FROM documents LIKE 'index%'; SHOW FULL COLUMNS FROM document_elements LIKE 'index%'; SHOW INDEX FROM documents; SHOW INDEX FROM document_elements; SELECT index_status, COUNT(*) AS cnt FROM documents WHERE deleted_at IS NULL GROUP BY index_status; SELECT index_status, COUNT(*) AS cnt FROM document_elements WHERE deleted_at IS NULL GROUP BY index_status; SELECT COUNT(*) AS ready_pending_count FROM documents WHERE status = 'ready' AND index_status = 'pending' AND index_done_count = 0 AND index_total_count = 0 AND deleted_at IS NULL;"
```

核对要点：

- `documents` 有 `index_status`、`index_done_count`、`index_total_count` 三列，注释齐全，索引含 `idx_doc_index`。
- `document_elements` 有 `index_status`、`index_model`、`index_error`、`indexed_at` 四列，注释齐全，索引含 `idx_de_index`。
- 资料与元素的 `index_status` 分布此时应全为 `pending`（向量化 worker 尚未上线）；若已先行部署 worker 并开始索引，按实际 `indexing` / `done` 分布核对，不要求全为 `pending`。
- `ready_pending_count` 应等于第三步记下的存量 `ready` 资料数：存量已就绪资料索引状态为 `pending`、计数为 0，等向量化 worker 上线后自动排队补一轮，补完后该计数自然归零。

核对无误后重启主服务，确认健康检查正常，再进入检索接入代码联调（向量化 worker、Milvus 写入与聊天问答链路，见 `docs/serve/retrieval-plan.md`）。

## 回滚说明

回滚语句在 `docs/sql/007_retrieval.sql` 文件末尾注释中，默认不执行。回滚会删除本文件新增的列与索引，已写入的索引状态、进度计数、向量模型标识与失败原因会丢失；Milvus 中已写入的向量不受影响，但失去 MySQL 侧状态对照。确需回滚时：先按第三步备份，再把文件末尾回滚语句复制出来手动执行，执行后按第五步核对列与索引已删除，并确认服务端代码已回退到不依赖新字段的版本。不要在未备份时回滚。
