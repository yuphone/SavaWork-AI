# 数据清理与新企业重置执行说明

用途：把已部署的随应AI清回新企业刚部署的状态——保留连接器/技能插件、已登记模型、企业设置与发验证码邮箱配置，删除账号、资料、会话等全部业务数据及旧向量、旧图谱，然后从注册管理员开始重新使用。

## 一、清理范围

| 数据 | 处理 | 说明 |
| --- | --- | --- |
| MySQL 业务表 | 清空 | users、documents、conversations、messages 等业务表 |
| plugins | 保留 | 连接器与技能插件不删 |
| models | 保留 | 已登记模型不删 |
| enterprise_settings | 保留 | 企业设置不删 |
| 发验证码邮箱 | 保留 | SMTP 配置在腾讯云 `server/.env`，不在数据库，清理不触碰 |
| Milvus 向量 | 删除集合 | `savawork_elements` 前缀全部集合（含维度后缀） |
| Neo4j 图谱 | 删除全部节点关系 | 新资料导入后自动重抽 |

## 二、执行顺序

1. Mac 提交推送本次代码与文档，腾讯云拉取：

```bash
cd ~/savawork && git pull
```

2. 停腾讯云主服务（主服务窗口 Ctrl+C；卡住时关桌面端再停）。
3. 清 MySQL 业务表（保留 plugins、models、enterprise_settings）：

```bash
mysql -u savawork -p savawork <<'SQL'
SET FOREIGN_KEY_CHECKS=0;
TRUNCATE access_grants; TRUNCATE access_requests; TRUNCATE audit_logs;
TRUNCATE automation_runs; TRUNCATE automations; TRUNCATE chat_attachments;
TRUNCATE conversation_context_summaries; TRUNCATE conversation_shares;
TRUNCATE conversations; TRUNCATE document_categories; TRUNCATE document_chunks;
TRUNCATE document_elements; TRUNCATE document_families; TRUNCATE document_versions;
TRUNCATE document_visibility_roles; TRUNCATE document_visibility_users;
TRUNCATE documents; TRUNCATE files; TRUNCATE ingestion_tasks;
TRUNCATE low_score_reviews; TRUNCATE message_sources; TRUNCATE messages;
TRUNCATE notifications; TRUNCATE personal_memories; TRUNCATE plugin_artifacts;
TRUNCATE plugin_oauth_states; TRUNCATE plugin_skill_runs; TRUNCATE plugin_tool_calls;
TRUNCATE refresh_tokens; TRUNCATE role_members; TRUNCATE roles;
TRUNCATE semantic_cache; TRUNCATE usage_records; TRUNCATE user_devices;
TRUNCATE user_plugins; TRUNCATE user_settings; TRUNCATE users;
TRUNCATE verification_codes;
SET FOREIGN_KEY_CHECKS=1;
SQL
```

4. 清 Milvus 旧向量与 Neo4j 旧图谱（腾讯云执行，经 WireGuard 连 GPU 机；地址与密码自动读 `server/.env`，`MILVUS_HOST` 默认 `10.66.0.2:19530`、`NEO4J_URI` 默认 `bolt://10.66.0.2:7687`）：

```bash
cd ~/savawork/server && uv run python scripts/clean_vectors.py
```

终端提示时输入 `DELETE` 确认。预期输出：逐个打印已删除的 Milvus 集合名、Neo4j 删除节点数，最后打印清理完成。无集合时打印无需清理，可重复运行。

5. 启动腾讯云主服务：

```bash
cd ~/savawork/server && uv run uvicorn app.main:app --host 0.0.0.0 --port 8000
```

## 三、清完后注册管理员流程

1. 打开桌面端，退出旧账号（如仍停留在已登录界面）。
2. 进入注册页，用管理员邮箱注册首个账号，填邮箱收到的验证码；首个注册账号即企业管理员。
3. 登录后核对：模型列表仍在、插件/技能仍在、企业设置仍在，资料库为空、会话为空。
4. 在资料库重新导入企业资料，等待解析、摘要、向量化、图谱抽取完成（集合与图谱自动重建）。
5. 提问验证：问新资料内容应带出处回答；问旧资料独有内容应回答未找到，不应引用已删资料。

## 四、故障对照

| 现象 | 处理 |
| --- | --- |
| 脚本报未设置 NEO4J_PASSWORD | 检查腾讯云 `server/.env` 是否有 `NEO4J_PASSWORD`，或终端先 `export NEO4J_PASSWORD=...` 再跑 |
| 连不上 Milvus/Neo4j | 先确认 GPU 机容器在跑（`docker ps` 看 milvus-standalone、savawork-neo4j）与 WireGuard 通（腾讯云 `ping 10.66.0.2`） |
| 注册收不到验证码 | SMTP 配置在 `server/.env` 未被清理，查主服务日志发信报错 |
| 导入后问答仍引用旧资料 | 向量集合未删干净，重跑第 4 步脚本后重启主服务再问 |
