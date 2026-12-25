# docs/sql 目录说明

随应AI SavaWork 数据库结构文档与建表 SQL。MySQL 为唯一事实来源，Milvus、Neo4j、Redis 为派生。

## 文件清单

| 文件 | 说明 |
| --- | --- |
| sql-arch.md | MySQL 架构：分域表清单、逻辑关系、索引、版本族与权限标签、派生同步 |
| 001_init.sql | 初始化建库建表，36 张表，每表每字段 COMMENT，可重复执行 |
| 002_permissions.sql | 权限域增量：申请/授权加 target_name 列、target_type 注释对齐契约枚举、grant_days 注释定 0=长期，可重复执行 |

## 执行顺序与方法

1. 本地 Mac 写好 SQL 并提交 Git，推送仓库。
2. 服务器 git pull 拉取，不直接在服务器改任何文件，避免与本机不一致。
3. 服务器执行（账号密码用服务器 .env 里的 savawork 专用账号）：

```bash
cd ~/savawork && mysql -u savawork -p < docs/sql/001_init.sql
```

4. 验证表数：

```bash
mysql -u savawork -p -e "USE savawork; SHOW TABLES;"
```

## 后续变更

- 已执行文件不修改，变更用增量文件依次编号：002_xxx.sql、003_xxx.sql，写明变更原因与回滚说明。
- Redis、Milvus、Neo4j 等其他数据库的结构与配置变更，同样本地先写文档、提交 Git、服务器拉取执行。
- 每张表、每个字段必须有中文 COMMENT，SQL 分段有清晰中文注释。
