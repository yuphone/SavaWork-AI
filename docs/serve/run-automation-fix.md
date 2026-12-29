# 自动化立即运行修复执行说明（017）

## 一、这一步解决什么

2026-12-28 自动化立即运行实测失败，两处原因：

1. 路由把预设指令误判成等附件待确认，写任务状态
   `waiting_confirmation`（20 字符）时字段只有
   varchar(16)，数据库报错，执行记录卡在重试中，
   页面提示正在执行不能重复触发。
2. 自动化执行会话无人在场确认，本就不该进等附件
   待确认分支；弱否定语义噪声也不该抑制工具执行。

修复：017 把 `conversations.task_status` 加宽到
varchar(32)；路由新增自动化执行口径——不进等附件
分支、不递归创建定时任务、弱否定不抑制工具、命中
技能直接工具路线。

## 二、执行（腾讯云）

代码先在 Mac 提交推送，腾讯云拉取。执行前备份会话表：

```bash
cd ~/savawork && git pull
mysqldump -u savawork -p --no-tablespaces savawork conversations > backup-before-017.sql
mysql -u savawork -p savawork < docs/sql/017_task_status_width.sql
```

最后一条输出应返回一行：`task_status`、类型
`varchar(32)`。

## 三、重启主服务

先停旧进程，再在 `server/` 目录启动：

```bash
cd ~/savawork/server && uv run uvicorn app.main:app --host 0.0.0.0 --port 8000
```

## 四、桌面端验证

自动化页对“生成上周周报”点立即运行。预期执行完成：
执行记录有成功记录，聊天收到推送结果，通知有一条；
周报内容没给工作事项时是追问补充或待确认模板，
不编造。若旧执行记录仍显示执行中，先等重试窗口
结束或重启主服务后看执行记录终态，再点立即运行。

## 五、通知图标说明

macOS 系统通知图标由应用包图标决定，代码里传的
通知图标在 macOS 不生效。开发模式运行的是 Electron
本体应用包，所以通知显示 Electron 标志；正式打包
后应用包图标是 SW 标志，通知随之显示 SW。窗口、
Dock 与弹窗图标开发模式已是 SW。
