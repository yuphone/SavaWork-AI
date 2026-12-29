# 通知域实现说明

站内通知、未读角标、审批提醒、任务提醒与低分复盘提醒的实现口径、接口、触发点与部署验证清单。

## 一、功能口径

- 通知服务端保存，离线错过回来也能看；在线时经 SSE 实时推送并更新未读角标。
- 桌面端侧栏「我的申请」下方有铃铛「通知」入口，未读数以红色胶囊角标显示，超过 99 显示 99+；同时同步程序坞/任务栏角标。
- 收到新未读通知时，按本地能力「系统通知」授权弹系统通知，未授权静默不弹。
- 通知列表支持全部/只看未读筛选、页码分页（10/20/30/50/100）、单条标为已读、全部标为已读、删除（逻辑删除）；点击通知先标已读，再按跳转目标打开对应页面，无目标只标已读并说明，不假装打开。
- 全部接口本人隔离：只能看、标、删自己的通知，他人通知一律 404。

## 二、接口（契约 docs/api/paths/notifications.yaml）

| 接口 | 说明 |
| --- | --- |
| GET /api/v1/notifications?unreadOnly&page&pageSize | 我的通知列表，时间倒序页码分页 |
| GET /api/v1/notifications/unread-count | 未读数 {count}，角标数据源 |
| POST /api/v1/notifications/{id}/read | 标记单条已读，重复调用幂等 |
| POST /api/v1/notifications/read-all | 全部标为已读 |
| DELETE /api/v1/notifications/{id} | 逻辑删除 |
| GET /api/v1/notifications/stream | SSE 通知流，event 为 notification，data 为通知 JSON，SSE id 为通知 id，15 秒心跳 |

SSE 实现为长连接内数据库短轮询（2 秒）补推，不依赖进程内广播，跨进程与重启可补；断线重连带 Last-Event-ID（最后收到的通知 id）补推错过的通知，无此头只推连接后的新通知，历史走列表接口。客户端断线退避 1/2/5/10/30 秒重连，每轮连上先拉未读数校准角标，按通知 id 去重防补推重复计数与重复弹窗。

## 三、通知类型与触发点

| 类型 | 触发 | 接收人 | 跳转目标 |
| --- | --- | --- | --- |
| access_request | 新权限申请 | 全部在职管理员 | 申请，管理员去管理页申请区 |
| access_approved / access_rejected | 申请批准/驳回 | 申请人 | 我的申请 |
| grant_revoked | 授权被撤销 | 被授权人 | 我的申请 |
| grant_expired | 授权到期 | 被授权人 | 我的申请 |
| task_done / task_failed | 任务会话回答完成/失败 | 会话本人 | 对应会话 |
| low_score_review | 回答评分低于企业低分阈值且首次进入待复盘 | 全部管理员 | 管理页低分复盘区 |
| automation_done / automation_failed | 定时任务完成/失败（自动化域接入时） | 任务本人 | 自动化页 |
| plugin_disabled | 插件被管理员停用（插件域接入时） | 相关用户 | 插件页 |
| system | 系统通知 | 指定用户 | 无固定目标 |

口径细节：

- 授权到期无落库状态，由主服务每小时巡检（启动先扫一轮）补发，已发过（含已删除）不重发；多实例部署时各实例都会巡检、靠已有通知去重，正式多实例应只在一台开启。
- 低分提醒只在首次进入待复盘（或改高退出后再次跌入）时发，已在待复盘重复低分不刷屏；正文只带分数、阈值与会话标题，不带回答正文。
- 任务提醒只覆盖任务会话的完成与失败终态，普通聊天与用户主动停止不提醒；等待用户确认的中间状态不提醒。陈旧生成恢复判失败的路径未接通知，用户打开会话可直接看到。
- 全站写通知只有一个入口（通知域 create_notification），类型枚举校验、标题截断 300 字、与业务同事务提交，业务回滚通知不落库。

## 四、数据与 SQL

- notifications 表已在 docs/sql/001_init.sql 建好，字段齐全。
- 增量 docs/sql/010_notifications.sql 幂等：建表 IF NOT EXISTS（每字段 COMMENT）、type 列注释补 task_failed 与 low_score_review、补未读查询索引与关联去重索引。新类型写入不依赖执行 010（varchar 无枚举约束），部署时仍应执行补索引。

## 五、部署与验证清单

部署顺序：提交推送，腾讯云 git pull，备份后执行 docs/sql/010_notifications.sql，重启主服务，桌面端更新后逐项验证。

在腾讯云服务器执行（命令可直接复制，密码在提示时输入，不要写进命令）：

```bash
# 进项目目录（按开发机实际路径调整）
cd ~/savawork
# 拉取最新代码，只允许快进，避免服务器本地改动被合并进来
git pull --ff-only
# 备份当前库，文件名带日期；--no-tablespaces 避开 PROCESS 权限报错
mysqldump --no-tablespaces -u savawork -p savawork > ~/backup-before-010-$(date +%F).sql
# 执行增量脚本，幂等，重复执行已存在的表与索引自动跳过
mysql -u savawork -p savawork < docs/sql/010_notifications.sql
```

执行后核对（应返回 13 行列定义且注释非空；索引含主键、idx_noti_user、idx_noti_user_unread、idx_noti_related 共四个）：

```bash
mysql -u savawork -p savawork -e "SELECT COLUMN_NAME, COLUMN_TYPE, IS_NULLABLE, COLUMN_COMMENT FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'notifications' ORDER BY ORDINAL_POSITION; SHOW INDEX FROM notifications;"
```

核对无误后重启主服务并健康检查：

```bash
# 按现有方式重启主服务（停旧进程后在 server/ 下启动，开发联调绑 0.0.0.0）
cd ~/savawork/server
uv run uvicorn app.main:app --host 0.0.0.0 --port 8000
# 另开终端健康检查，应全 ok
curl -s http://127.0.0.1:8000/health
```

1. 员工提交权限申请，管理员桌面端角标加一、弹系统通知，点通知直达管理页申请区，标已读后角标减一。
2. 管理员批准与驳回各一次，申请人收到对应通知并能跳到我的申请。
3. 撤销一份授权，被授权人收到授权撤销通知；造一份已到期授权，巡检后收到授权到期通知且不重复。
4. 任务会话跑完与失败各一次，本人收到任务完成/失败通知并能跳回会话；普通聊天完成不发通知。
5. 给回答打低于阈值的分，管理员收到低分复盘通知并能跳到管理页低分复盘区；重复低分不重复发。
6. 全部标为已读后角标清零；删除通知后列表不再出现；只看未读筛选与分页正常。
7. 断网后产生通知，恢复联网后 SSE 重连补推、角标校准、不重复弹窗；退出登录角标清零。
8. 中英文切换后通知页与侧栏文案完整。

## 六、未做与待办

- 自动化完成/失败、插件停用两类触发点待自动化域与插件域实施时接入，类型与前端跳转已预留。
- 陈旧生成恢复判失败未接任务失败通知，如需可补。
- 通知保留期限与定期清理未做，后续按量评估。
