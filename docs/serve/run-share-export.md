# 对话分享与导出部署验证说明

用途：把对话分享（企业内部/公开链接两档、创建时刻快照、过期撤销）
与对话导出（Markdown/PDF/DOCX）后端部署到腾讯云开发机并逐项验证。
分享令牌只存 sha256 哈希，创建/撤销/查看/导出均记审计；
公开分享默认关闭，管理员确认后再开。

## 一、文件落点（本地先行，提交 Git 后服务器拉取）

| 文件 | 落点 |
| --- | --- |
| `share_export.py`（新建） | `server/app/modules/chat/share_export.py` |
| `models.py`（加 ConversationShare） | `server/app/modules/chat/models.py` |
| `schemas.py`（加分享出入参） | `server/app/modules/chat/schemas.py` |
| `router.py`（挂 5 条路由） | `server/app/modules/chat/router.py` |
| `config.py`（加 SHARE_BASE_URL、SHARE_PUBLIC_ENABLED） | `server/app/core/config.py` |
| `env.example`（加两项示例） | `server/.env.example` |
| `chat.yaml`（分享/导出去 later 口径） | `docs/api/paths/chat.yaml` |
| `009_share_export.sql`（新建） | `docs/sql/009_share_export.sql` |
| `test_share_export.py`（新建） | `server/tests/test_share_export.py` |
| 本文件 | `docs/serve/run-share-export.md`，并已加入项目根 `README.md` 文档导航 |

`service.py` 本次未改动：分享导出业务独立在 `share_export.py`，
判权、审计口径与聊天域一致（非本人统一 404、越权记审计）。
无新第三方依赖，PDF/DOCX 纯标准库生成，不用装包、不用改锁文件。

## 二、服务器执行顺序

### 1. 拉代码

```bash
# 进服务端目录（按开发机实际路径调整）
cd ~/savawork
# 拉取最新代码，只允许快进
git pull --ff-only
```

### 2. 备份数据库后执行 009 建表

```bash
# 备份当前库，文件名带日期；--no-tablespaces 避开 PROCESS 权限报错
mysqldump --no-tablespaces -u savawork -p savawork > ~/backup-before-009-$(date +%F).sql
# 执行增量建表，脚本幂等，重复执行不报错
mysql -u savawork -p savawork < docs/sql/009_share_export.sql
```

执行后核对（应返回 17 行列定义、每列注释非空）：

```sql
SELECT COLUMN_NAME, COLUMN_TYPE, IS_NULLABLE, COLUMN_COMMENT
FROM information_schema.COLUMNS
WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'conversation_shares'
ORDER BY ORDINAL_POSITION;
-- 索引核对：主键、token_hash 唯一键、三个普通索引
SHOW INDEX FROM conversation_shares;
-- 审计表操作人列核对：匿名公开查看记 actor_user_id='anonymous'，
-- 确认该列为普通字符串列、无外键约束；若有外键须先反馈再启用公开分享
SHOW CREATE TABLE audit_logs;
```

### 3. 配置 server/.env 两项

```bash
# 分享链接基址：填对外可达地址，留空创建响应只给相对路径、复制给客户打不开
SHARE_BASE_URL=https://chat.example.com
# 公开分享开关：默认 false 关闭（创建 public 返回 403，internal 不受影响），
# 管理员确认可对外分享后再改 true；已创建的公开链接不受开关影响
SHARE_PUBLIC_ENABLED=false
```

开发机联调阶段 `SHARE_BASE_URL` 可先填开发机可达地址
（如 `http://118.25.113.146:8000`），正式上域名与 https 后改正式地址；
注意已发出的旧链接基址不会自动变化，换基址后旧链接需按新域名打开
（路径 `/shares/view/{token}` 不变）。

### 4. 重启主服务并健康检查

```bash
# 按现有方式重启主服务（停旧进程后在 server/ 下启动，开发联调绑 0.0.0.0）
cd ~/savawork/server
uv run uvicorn app.main:app --host 0.0.0.0 --port 8000
# 另开终端健康检查，应全 ok
curl -s http://127.0.0.1:8000/health
```

### 5. 跑纯逻辑测试

```bash
# 在 server/ 下跑分享导出纯逻辑测试，应 12 个全过
cd ~/savawork/server
uv run python -m unittest tests.test_share_export -v
```

## 三、页面与接口验证清单（逐项打勾回报）

准备：桌面端登录，打开一个有问答且带出处的会话。

1. 创建企业内部分享：选 internal、有效期 7 天创建，
   预期返回完整链接（基址为 SHARE_BASE_URL 配置值）、状态 active；
   复制链接在未登录浏览器打开，预期提示须登录（接口 401）；
   登录本企业账号后打开，预期看到创建时刻的对话与出处。
2. 快照冻结：创建分享后再在原会话发一条新消息、重新生成一条回答，
   刷新分享页，预期新消息不出现、内容仍是创建时刻版本。
3. 分享列表：打开本会话分享列表，预期能看到刚创建的条目与状态、
   查看次数随打开递增；条目不带完整链接属预期
   （服务端只存令牌哈希，丢了只能撤销重建）。
4. 公开分享关闭态：`SHARE_PUBLIC_ENABLED=false` 时创建 public，
   预期明确提示管理员已关闭公开分享（403），internal 创建不受影响。
5. 公开分享开启态：改 `SHARE_PUBLIC_ENABLED=true` 重启后创建 public，
   未登录浏览器打开链接预期直接看到快照；验证完按企业决定保留或关回。
6. 撤销：撤销一条分享后刷新其链接，预期 404 提示不存在/已过期/已撤销；
   列表中该条状态变 revoked；重复撤销不报错。
7. 过期：创建 1 天有效期分享后在数据库把该行 `expires_at` 改到过去
   （仅测试行），打开链接预期 404，列表状态变 expired。
8. 导出三格式：同一会话分别导出 Markdown、PDF、DOCX，
   预期文件名是会话标题、Markdown 含出处标题与链接、
   PDF 中文正常显示（Adobe/浏览器内置阅读器/WPS 打开；
   个别缺 Adobe-GB1 字体的阅读器可能显示异常，回报阅读器名称）、
   DOCX 用 Word/WPS 打开标题角色正文出处齐全。
9. 越权：用另一账号尝试对他人会话创建分享、导出、撤销他人分享，
   预期统一 404，不泄露会话与分享存在。
10. 审计：查审计表确认四类动作齐全且不含令牌与正文：

```sql
SELECT action, actor_user_id, target_type, target_id, platform, detail, created_at
FROM audit_logs
WHERE action LIKE 'chat.share%' OR action = 'chat.conversation_export'
ORDER BY created_at DESC
LIMIT 20;
-- 预期动作：chat.share_create / chat.share_revoke / chat.share_view /
-- chat.share_view_denied / chat.conversation_export；
-- 匿名公开查看 actor_user_id 为 anonymous，detail 不含令牌、哈希与正文
```

## 四、已知取舍与回滚

- 分享列表不返回完整链接（只存哈希），前端列表只展示状态、
  有效期、查看次数与撤销入口，不要做「再次复制链接」按钮。
- PDF 不嵌入字体，引用 STSong-Light CID 字体：主流阅读器自带
  Adobe-GB1 映射可显示中文；若客户环境阅读器显示异常，
  后续再评估嵌入子集字体或服务端渲染，不在本期范围。
- 回滚：代码回退到上一提交重启即可；`conversation_shares` 表
  可保留不删（旧代码不读它），已发出的分享链接随代码回退失效；
  如需彻底清理，确认无保留价值后手动 `DROP TABLE conversation_shares`。
