# 解析状态 500（Out of sort memory）修复执行说明

## 问题

资料库轮询解析状态 `GET /documents/{id}/parse-status` 返回 500，
MySQL 1038 Out of sort memory。原因：查最新 parse 任务时取了
`ingestion_tasks` 全字段，含 `result_manifest` 大 JSON 与
`error_message` 大文本，又按 `created_at` 倒序且无 LIMIT，
大字段进排序内存溢出；且表上无版本维度索引。

## 修复内容（代码已同步 Mac，未提交）

- `server/app/modules/knowledge/service.py` 的
  `get_document_parse_status`：只查 `attempt_count`、
  `started_at`、`finished_at` 三列，`LIMIT 1`。
- `server/app/modules/knowledge/parse_service.py` 同类查询：
  确保解析/摘要任务复用查询加 `LIMIT 1` 并延迟加载
  `result_manifest`、`error_message`；巡检排队/执行中两查询
  同样延迟加载大字段，不带清单进排序。
- `docs/sql/038_parse_status_index.sql`：补复合索引
  `idx_it_version_type_created
  (document_version_id, task_type, deleted_at, created_at)`，
  幂等可重复执行。

## 执行步骤（腾讯云）

1. Mac 提交推送后，腾讯云拉代码：

```bash
cd ~/savawork && git pull --ff-only
```

2. 执行 038 索引 SQL（数据库名与账号按服务器 `server/.env`
   实际配置，密码交互输入不写进命令）：

```bash
mysql -u savawork -p savawork < docs/sql/038_parse_status_index.sql
```

预期输出四行索引列：document_version_id、task_type、
deleted_at、created_at。

3. 重启主服务（`~/savawork/server` 目录）：

```bash
uv run uvicorn app.main:app --host 0.0.0.0 --port 8000
```

## 验证

- 桌面端打开企业资料库，解析中资料状态正常刷新不再 500。
- 服务器日志不再出现 `Out of sort memory` 与 parse-status 500。
