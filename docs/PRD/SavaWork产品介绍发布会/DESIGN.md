# 随应AI SavaWork 产品介绍发布会 · 设计说明

## 全局视觉约定

- 画布：1280×720；内容页安全区 60px；页眉 60–148，标题区 108–165，正文区 189–646，页脚 670–700。
- 风格：发布型产品介绍，暖白与炭黑交替，橙色作为唯一高饱和品牌色；统一 8px 圆角、1px 浅分隔线、无阴影。
- 配色：底色 #F7F5F2；卡片 #FFFFFF；正文 #171717；辅助 #6B6660；主色 #F36B21；主色深档 #B9430D；浅色 #FDEBDD；分隔 #E7E1D9；深底 #171412；深底文字 #FFFFFF。
- 字体：中文 Microsoft YaHei；西文与数字 Arial。主标题 36px Bold，封面主标 76–92px，巨字 72–120px，卡片小标 22–24px，正文 18–20px，注释 14–16px。
- 视觉母题：内容页统一“橙色眉题 + 主标题 + 贯通细线 + 底部品牌/页码”；封面与结尾统一橙色 SW 字标。
- 配图：全部来自用户提供的产品截图，已裁切并复制到 assets/；架构、权限边界、三端、部署、路线图等使用可编辑矢量结构，不冒充已交付界面。

## 逐页规划

| 页 | 标题 | 类型 | 角色 | 版式 | 视觉 | 密度 | 禁止项 |
|---|---|---|---|---|---|---|---|
| 1 | 随应AI SavaWork | cover | hero | 全屏截图+深色蒙层+巨字 | app_main.png | 低 | 禁止浅底小标题 |
| 2 | 企业用 AI 的三道坎 | content | supporting | 三条非均分纵向痛点 | 01/02/03 巨字 | 中 | 禁止等宽三卡 |
| 3 | 装进企业自己的 AI | content | hero | 企业边界架构图 | SVG 架构 | 中 | 禁止数据外流箭头 |
| 4 | 一个入口，四件事 | content | supporting | 左清单右大图 | app_main.png | 中 | 禁止对半开 |
| 5 | 答得准，还带出处 | content | supporting | 大证据图+右侧解读 | chat_qa.png | 中 | 禁止堆长文 |
| 6 | 没权限的资料，不进 AI 的脑子 | content | supporting | 双图拼版 | permission_modal.png / approval_list.png | 中 | 禁止真实敏感信息 |
| 7 | 几百页手册也能吃透 | content | supporting | 左状态大图+右量级 | library_list.png | 中 | 禁止承诺耗时 |
| 8 | 随叫随应，事事有回应 | content | supporting | 任务大图+附件小图 | task_exec.png / attachment_analysis.png | 中高 | 禁止平铺三卡 |
| 9 | 把公司的做法沉淀下来 | content | supporting | 技能市场+方法流程 | skill_market.png / analysis_chart.png | 中 | 禁止只讲功能不讲口径 |
| 10 | 连上企业已有的系统 | content | supporting | 左机制右空态截图 | connectors.png | 中 | 禁止承诺开箱打通所有系统 |
| 11 | 到点自动干活 | content | supporting | 巨字时间+任务列表 | scheduled_tasks.png | 中 | 禁止虚构通知截图 |
| 12 | 经授权，才操作你的电脑 | content | supporting | 电脑边界+授权开关示意 | SVG | 中 | 禁止表现无边界文件访问 |
| 13 | 企业自己决定用什么模型 | content | supporting | 四类模型+列表截图 | models.png | 中 | 禁止暴露真实内网地址 |
| 14 | 管得住，查得清 | content | supporting | 审计主图+用量副图 | audit.png / usage.png | 中高 | 禁止只摆指标不下判断 |
| 15 | 部门、角色、员工三层管理 | content | supporting | 左层级右截图 | org.png | 中 | 禁止堆账号流程细节 |
| 16 | 桌面端先行，三端是方向 | content | hero | 深底设备矩阵 | app_main.png + SVG 线框 | 低中 | 禁止把规划冒充交付 |
| 17 | 部署在企业自己的服务器 | content | supporting | 部署架构图 | SVG | 中 | 禁止报未测并发 |
| 18 | 谁最适合随应AI | content | supporting | 四类场景非对称清单 | FAIcon | 中 | 禁止泛泛行业口号 |
| 19 | 先把核心能力做扎实 | content | supporting | 三阶段时间轴 | SVG | 中 | 禁止承诺日期 |
| 20 | 为什么选随应AI | content | hero | 深底四条大字 | 纯文字 | 低 | 禁止五条以上 |
| 21 | 从一个部门开始试点 | content | supporting | 三步行动流程 | SVG | 低中 | 禁止空泛大跃进 |
| 22 | 随叫随应，事事有回应 | ending | hero | 深底字标收尾 | SW 字标 | 低 | 禁止虚构联系方式 |
