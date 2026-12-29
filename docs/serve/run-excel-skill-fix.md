# Excel 图表技能修复执行说明

## 一、问题与修复（2026-12-29 实测）

上传电商销售报表调用 Excel 图表技能，只回公式讲解、没生成图表。
语义分数：immediate_tool=0.515、tool_action=0.347、
negated_tool=0.410。否定抑制逐对比较，弱否定压过低分的
tool_action，把整条工具路线误抑制。修复：工具否定与两个
正向标签的最高分比较；带附件走工具时状态显示正在执行任务。
回归样本已加 `server/tests/test_chat_pure.py`。

渠道汇总表是 SUMIF 公式且文件无缓存值，旧脚本读到公式
字符串、图表数值为空。技能脚本升级 1.0.1：公式先取缓存值、
无缓存求值 SUMIF，合计行不进图表，非饼图按数值降序，
图表中文优先 Noto Sans CJK 字体。数据库技能包经
`docs/sql/018_excel_skill_formula.sql` 更新。

桌面端输入框补拖拽添加文件：拖到输入框上方橙色高亮，
松手走与点选相同的预检与上传
（`client/desktop/src/renderer/features/chat/components/ChatInput.vue`）。

## 二、部署（腾讯云执行）

Mac 提交推送后，腾讯云拉代码、备份 plugins 表、执行 018、
装中文字体、重启主服务：

```bash
cd ~/savawork && git pull --ff-only
mysqldump --no-tablespaces -u root -p savawork plugins > ~/plugins-backup-20261229.sql
mysql -u root -p savawork < docs/sql/018_excel_skill_formula.sql
sudo apt-get install -y fonts-noto-cjk   # 图表中文不乱码，已装会提示最新
cd ~/savawork/server && uv run uvicorn app.main:app --host 0.0.0.0 --port 8000
```

018 验证行应 skill_version=1.0.1、sumif_ok=1。
主服务旧窗口先 Ctrl+C 停掉再启动。

## 三、桌面端验证

1. 重启桌面端，把 xlsx 文件拖到输入框，边框变橙、松手出现附件标签。
2. 发：调用 Excel 图表技能，根据附件里渠道汇总表的成交金额，生成各渠道成交金额对比柱状图，按金额从高到低排序。
3. 预期：状态正在执行任务，出现技能脚本执行记录，回复含图表产物与汇总数字：抖音小店 915310、天猫旗舰店 686600、京东自营 510396、拼多多专营店 313858，中文不乱码。
