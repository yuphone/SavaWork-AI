# docs/sql 目录说明

随应AI SavaWork 数据库结构文档与建表 SQL。MySQL 为唯一事实来源，Milvus、Neo4j、Redis 为派生。

## 文件清单

| 文件 | 说明 |
| --- | --- |
| sql-arch.md | MySQL 架构：分域表清单、逻辑关系、索引、版本族与权限标签、派生同步 |
| 001_init.sql | 初始化建库建表，36 张表，每表每字段 COMMENT，可重复执行 |
| 002_permissions.sql | 权限域增量：申请/授权加 target_name 列、target_type 注释对齐契约枚举、grant_days 注释定 0=长期，可重复执行 |
| 003_knowledge.sql | 知识库域增量：资料处理状态注释加 pending_parse 待解析，可重复执行 |
| 004_models.sql | 模型/设置域增量：企业名称、个人模型开关与相关注释对齐，可重复执行 |
| 005_chat.sql | 聊天/任务域增量：消息分支与路由、附件解析、上下文摘要表、公司指定模型标记，可重复执行；评审确认后执行 |
| 013_plugins.sql | 插件域增量：plugins/user_plugins 加列、工具调用/技能运行/产物/OAuth 状态四表、内置周报与 Excel 技能种子，可重复执行 |
| 015_weekly_skill_grounding.sql | 周报技能防编造增量：内置周报技能正文升级 1.0.1，无具体事项时先追问或给待确认模板，可重复执行 |
| 016_weekly_skill_no_repeat_ask.sql | 周报技能不重复追问增量：正文升级 1.0.2，已提供具体事项时直接按模板成文，可重复执行 |
| 017_task_status_width.sql | 任务状态字段加宽：conversations.task_status 改 varchar(32)，容纳 waiting_confirmation，可重复执行 |

## 执行顺序与方法

1. 本地 Mac 写好 SQL 并提交 Git，推送仓库。
2. 服务器 git pull 拉取，不直接在服务器改任何文件，避免与本机不一致。
3. 新库先执行 001，已有库按编号顺序执行尚未执行的增量文件；每个增量文件对应的执行说明在 `docs/serve/run-*-sql.md`，执行前先备份并做文件内写明的检查。服务器执行示例（账号密码用服务器 .env 里的 savawork 专用账号）：

```bash
cd ~/savawork && mysql -u savawork -p savawork < docs/sql/001_init.sql
```

4. 验证表数：

```bash
mysql -u savawork -p -e "USE savawork; SHOW TABLES;"
```

## 后续变更

- 已执行文件不修改，变更用增量文件依次编号：002_xxx.sql、003_xxx.sql，写明变更原因与回滚说明。
- Redis、Milvus、Neo4j 等其他数据库的结构与配置变更，同样本地先写文档、提交 Git、服务器拉取执行。
- 每张表、每个字段必须有中文 COMMENT，SQL 分段有清晰中文注释。
