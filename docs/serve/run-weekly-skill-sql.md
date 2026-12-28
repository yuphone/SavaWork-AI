# 执行周报技能防编造增量 SQL（015）

## 一、这一步解决什么

2026-12-28 实测：用户未提供任何工作内容时，周报生成技能
编造了项目 A 至项目 I 的示例进展，冒充真实周报。015 把
内置周报技能正文升级到 1.0.1，明确无具体事项时先追问
或给【待确认】占位模板；同时编排层系统规则加了同样的
防编造约束，代码与技能正文双保险。

## 二、执行（腾讯云）

代码先在 Mac 提交推送，腾讯云拉取。执行前备份插件表：

```bash
cd ~/savawork && git pull
mysqldump -u savawork -p --no-tablespaces savawork plugins > backup-before-015.sql
mysql -u savawork -p savawork < docs/sql/015_weekly_skill_grounding.sql
```

最后一条输出应返回一行：周报生成、版本 1.0.1、
`grounding_ok` 为 1。

## 三、重启主服务

技能正文从数据库读取，执行 SQL 后即生效；编排层防编造
规则是代码改动，需要重启主服务。先停旧进程，再在
`server/` 目录启动：

```bash
cd ~/savawork/server && uv run uvicorn app.main:app --host 0.0.0.0 --port 8000
```

## 四、桌面端验证两条

1. 不给内容：新发“调用周报生成skills帮我写一篇周报”。
   预期先请你补充本周完成、进行中与下周计划，或给
   【待确认】占位模板，不再出现项目 A 至项目 I 这类
   编造进展。
2. 给真实内容：新发“用周报生成技能帮我写周报：本周
   完成了登录页联调，支付接口还在排查，下周做对账”。
   预期周报只写这三件事，不额外编造项目与数字。

## 五、不重复追问增量（016）

2026-12-28 实测：用户在追问后已补充具体工作内容，技能
仍重复追问、没有按四部分模板成文。016 把技能正文升级
到 1.0.2，编排层系统规则同步加“已提供具体事项必须直接
成文、缺失标【待确认】、不得重复追问”。腾讯云执行：

```bash
cd ~/savawork && git pull
mysqldump -u savawork -p --no-tablespaces savawork plugins > backup-before-016.sql
mysql -u savawork -p savawork < docs/sql/016_weekly_skill_no_repeat_ask.sql
cd ~/savawork/server && uv run uvicorn app.main:app --host 0.0.0.0 --port 8000
```

SQL 输出应返回一行：周报生成、版本 1.0.2、
`no_repeat_ask_ok` 为 1。重启主服务前先停旧进程。
桌面端新开聊天测两轮：先调用周报技能，再补充具体工作
内容。预期第二轮状态“正在执行任务”，直接按本周完成／
进行中与风险／下周计划／需要支持四部分成文，不重复追问。
