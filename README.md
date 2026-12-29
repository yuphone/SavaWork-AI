# SavaWork-AI

SavaWork AI is an enterprise-level AI Agent engine for private deployment.

随应AI（SavaWork）——面向中小企业的开源多 Agent 企业办公智能助手，企业私有化自托管，数据不出企业。随叫随应，事事有回应。

## 文档导航

| 文档 | 说明 |
| --- | --- |
| [产品需求文档（PRD）](docs/PRD/SavaWork-PRD.md) | 产品定位、功能需求与一期范围 |
| [桌面端前端架构](client/desktop/front-arch.md) | Electron 桌面客户端前端架构定稿 |
| [桌面端原型](docs/prototypes/desktop/index.html) | 桌面应用三栏界面原型 |
| [服务端说明](server/README.md) | 服务端目录树、启动方法与通用约定 |
| [开发机检查记录](docs/serve/check-server.md) | 腾讯云开发机配置与端口服务实测 |
| [停服记录](docs/serve/stop-services.md) | 暂时停掉人事系统正式与测试环境及恢复命令 |
| [安装服务端开发环境](docs/serve/install-environment.md) | uv、Python 3.12、项目目录、git |
| [安装服务端依赖](docs/serve/install-dependencies.md) | 两批依赖安装，uv.lock 锁死版本 |
| [后端架构](docs/serve/back-arch.md) | 后端大纲 12 项定稿与版本节 |
| [内部数据检索架构](docs/serve/retrieval-arch.md) | 数据工程、检索工程、流程图与测评体系 |
| [检索架构图](docs/serve/retrieval-arch.html) | 分层架构图，浏览器打开 |
| [安装 Redis 并确认 MySQL](docs/serve/install-redis-mysql.md) | 先检查后安装，含 MySQL 8.0 未装步骤 |
| [服务器拉代码并启动](docs/serve/deploy-server.md) | git pull、同步依赖、配置、启动与健康检查 |
| [建库建账号并填配置](docs/serve/init-database.md) | 建 savawork 库与专用账号、填 .env、验证健康检查 |
| [SQL 架构文档](docs/sql/sql-arch.md) | 九域 36 表逻辑关系、索引与派生同步 |
| [建表 SQL](docs/sql/001_init.sql) | 建库建表，每表每字段带 COMMENT |
| [SQL 目录说明](docs/sql/README.md) | 执行顺序与增量变更规则 |
| [验证账号域接口](docs/serve/test-auth.md) | 初始化管理员、登录、个人信息验证 |
| [配置验证码邮件发送](docs/serve/config-email.md) | SMTP 配置、465/25 选择、注册收码测试 |
| [权限/申请/审批域实现说明](docs/serve/permissions-plan.md) | 角色、员工管理、申请审批、个人授权的接口、规则与联调清单 |
| [执行权限域增量 SQL](docs/serve/run-permissions-sql.md) | 服务器拉代码、执行 002 增量、验证 target_name 列 |
| [验证权限域接口](docs/serve/test-permissions.md) | 角色、员工、申请审批、授权 curl 逐条验证与客户端页面清单 |
| [知识库/资料域实现说明](docs/serve/knowledge-plan.md) | 资料上传、可见范围四档、版本、下载的接口、规则与联调清单 |
| [执行知识库域增量 SQL](docs/serve/run-knowledge-sql.md) | 服务器拉代码、执行 003 增量、验证 status 注释含 pending_parse |
| [验证知识库/资料域接口](docs/serve/test-knowledge.md) | 上传、四档判权、版本、下载 curl 逐条验证与客户端页面清单 |
| [企业资料库回收站实现说明](docs/serve/recycle-bin-plan.md) | 删除进回收站保留 30 天、恢复、手动/到期自动物理删除、审计与部署验证 |
| [模型/设置域实现说明](docs/serve/models-plan.md) | 企业/个人模型、Key 加密、个人记忆、个人/企业设置的接口、规则与联调清单 |
| [执行模型/设置域增量 SQL](docs/serve/run-models-sql.md) | 服务器拉代码、执行 004 增量、验证 company_name 与 allow_personal_model 列 |
| [配置加密主密钥](docs/serve/config-encryption-key.md) | ENCRYPTION_KEY 生成、填 .env、备份与丢失后果，先配再重启 |
| [验证模型/设置域接口](docs/serve/test-models.md) | 企业/个人模型、连通测试、记忆文本框、个人/企业设置 curl 逐条验证与客户端页面清单 |
| [聊天/任务域第一版实现说明](docs/serve/chat-plan.md) | 会话与消息、五路意图路由、SSE 流式、停止重连、评分、权限护栏与待拍板清单 |
| [执行聊天/任务域增量 SQL](docs/serve/run-chat-sql.md) | 服务器拉代码、备份检查、执行 005 增量、验证分支路由附件摘要与公司指定模型字段 |
| [验证聊天/任务域第一版](docs/serve/test-chat.md) | 服务器重启、桌面端启动、会话流式评分附件路由与公司指定模型页面逐项验证 |
| [MinerU 解析服务](mineru-service/README.md) | 独立文档解析服务，与主服务轻量交互，目录已建待设计 |
| [MinerU 解析服务实现说明](docs/serve/mineru-plan.md) | 架构、任务契约、状态重试、部署档位、版本锁定与待拍板清单 |
| [MinerU 解析 demo 运行说明](docs/serve/run-mineru-demo.md) | 开发机安装锁定依赖、下载 basic 模型、启动本体与 demo 页面、页面测试步骤 |
| [MinerU GPU 测试机部署说明](docs/serve/run-mineru-gpu.md) | GPU 测试机装锁定版 MinerU、下载 standard 模型、SSH 隧道开 demo 页面、494 页与扫描件测试记录 |
| [MinerU 主服务对接实现说明](docs/serve/mineru-integration-plan.md) | 派任务、签名下载、结果回推、元素落库、摘要异步补、同机与独立 GPU 机两种部署配置 |
| [执行 MinerU 解析对接增量 SQL](docs/serve/run-parse-sql.md) | 服务器拉代码、备份、执行 006 增量、验证摘要状态与元素任务字段 |
| [MinerU 主服务对接部署联调](docs/serve/run-parse-integration.md) | 两端 .env 配置、启动顺序、健康检查、开发机 CPU 小文件页面五步验证与回报清单 |
| [MinerU 解析改走远程 GPU 机](docs/serve/run-parse-gpu-remote.md) | 腾讯云主服务经 WireGuard 内网连 muliao GPU 机解析，密钥与 wg0.conf、两端 .env、启动顺序、健康检查与失败对照 |
| [主应用与 MinerU 交互说明](docs/serve/mineru-interaction.md) | 架构图、四条链路、派单领任务/签名下载/结果回推/元素落库/摘要异步、失败重试、安全与全部服务端口表 |
| [模型部署方案](docs/serve/model-deploy-plan.md) | GPU 机部署大模型（含视觉）/向量/重排序模型：选型与 24G 显存预算、推理框架对比、端口与内网形态、主服务对接、十项拍板结果与具体型号核对 |
| [模型部署执行说明](docs/serve/run-model-deploy.md) | GPU 机 vLLM 三服务（8300/8310/8320 绑 WireGuard 内网）：腾讯云镜像装 cu126 版（清华源备选）、ModelScope 下权重、显存分配、健康检查与登记企业模型步骤 |
| [知识库检索接入实现说明](docs/serve/retrieval-plan.md) | 元素向量化入库、Milvus 落点与版本锁定、BM25、重排序、权限前置过滤、引用校验、聊天问答链路、删除同步索引与待拍板清单 |
| [Milvus 部署执行说明](docs/serve/run-milvus-deploy.md) | GPU 机 Docker 单独服务部署 Milvus v3.0.8 Standalone：腾讯云镜像装 Docker 与镜像加速（清华源备选）、compose 三容器逐项注释、只绑 WireGuard 内网 19530、数据落 /data、健康检查与腾讯云连通验证 |
| [执行知识库检索接入增量 SQL](docs/serve/run-retrieval-sql.md) | 服务器拉代码、备份、执行 007 增量、验证资料与元素索引状态字段，存量 ready 资料落 pending 等向量化补一轮 |
| [知识库检索部署与验证](docs/serve/run-retrieval.md) | 腾讯云拉代码、007、Milvus 地址配置、腾讯云镜像装依赖（清华源备选）、登记重排序模型与验证清单 |
| [知识库路由架构](docs/serve/knowledge-routing-arch.md) | 默认检索探测加相关性分数裁决，语义路由只判通用意图不猜资料主题，证据门槛、降级与验收 |
| [知识图谱与图关系召回实现说明](docs/serve/graph-plan.md) | Neo4j 部署落点与版本锁定、实体关系抽取与消歧、三路召回融合、图路权限过滤，八项拍板全 A |
| [Neo4j 部署执行说明](docs/serve/run-neo4j-deploy.md) | GPU 机 Docker 部署 Neo4j 5.26.35-community，只绑 WireGuard 内网 7687，腾讯云执行 008 与图谱验证清单 |
| [智能搜索联网配置与验证](docs/serve/run-smart-search.md) | 选中智能搜索经 Serper 真联网带来源链接，SERPER_API_KEY 填服务器 server/.env，未配 Key 明示与验证清单 |
| [语音识别实现说明](docs/serve/voice-plan.md) | Whisper large-v3-turbo 选型与显存预算、GPU 机 8330 独立服务、录音上传转写追加回填与删录音口径、七项拍板全 A |
| [语音识别部署执行说明](docs/serve/run-voice-deploy.md) | GPU 机腾讯云镜像装锁定版 faster-whisper（清华源备选）（驱动 560 锁 ctranslate2 4.6.2）、ModelScope/镜像下 large-v3-turbo 权重、8330 只绑 WireGuard 内网 systemd 守护、健康检查与显存实测、腾讯云配置与语音模型登记、桌面验证与故障对照 |
| [本地能力执行说明](docs/serve/local-capability-exec.md) | 读/写工作区边界校验、运行命令逐次弹窗确认、访问本地网络只许私网、执行审计与验证清单 |
| [对话分享与导出部署验证](docs/serve/run-share-export.md) | 分享两档快照与令牌哈希、009 建表、SHARE_BASE_URL 与公开分享开关、导出三格式与逐项验证清单 |
| [通知域实现说明](docs/serve/notifications-plan.md) | 站内通知与未读角标、SSE 实时推送补推、审批/任务/低分复盘/授权到期提醒触发点、010 增量与验证清单 |
| [管理统计实现说明](docs/serve/admin-stats-plan.md) | 用量总览与按员工统计、CSV/XLSX 导出、低分复盘、员工对话查看、操作审计、011 索引增量部署与验证清单 |
| [自动化定时任务实现说明](docs/serve/automation-plan.md) | 聊天建定时任务、排期五档含每 N 分钟、每人上限 20 管理员可调、暂停恢复删除立即运行、结果通知防重复、失败重试一次、012 增量与验证清单 |
| [客户端更新与签名公证](docs/serve/client-update.md) | 双通道更新源（内网/公网 https）、不强制更新与下载进度、三平台打包产物、macOS Developer ID 签名公证与 Windows 代码签名配置、验证清单 |
| [插件/MCP/Skills 实现说明](docs/serve/plugins-plan.md) | MCP 连接器与 Skills 技能 tab 选项卡、公司管理员上架下架与个人插件开关管控、高风险工具确认、聊天工具调用链路与九项拍板结果 |
| [插件部署与验证](docs/serve/run-plugins.md) | 013 增量执行、依赖锁版与腾讯云镜像（清华源备选）、OAuth 回调基址、真实 MCP 上架连通、周报与 Excel 技能验证、沙箱检查与故障对照 |
| [GPU 机服务 systemd 守护](docs/serve/run-gpu-systemd.md) | 三模型与 MinerU 本体/适配层改 systemd 守护：开机自启、崩溃自动拉起、SSH 断开不再被杀，安装脚本与健康检查、运维命令、故障对照 |
| [GPU 机迁移与备份计划](docs/serve/gpu-migration-plan.md) | muliao 2027-01-25 停服：时间线、GPU 机数据清单与处理方式、新机硬性条件（真虚拟机/systemd/WireGuard/Docker）、迁移步骤与盘点命令 |
| [GPU 机备份下载到本地](docs/serve/gpu-backup-download.md) | 停服前先备份关键配置与锁定文件到 Mac：GPU 机盘点打包、Mac scp 下载校验、Milvus 大体量数据可选整包，含密钥不进 Git |
| [执行周报技能防编造增量 SQL](docs/serve/run-weekly-skill-sql.md) | 015 升级内置周报技能正文到 1.0.1：无具体事项时先追问或给待确认模板，禁止示例进展冒充真实周报，备份执行验证与桌面两条验证；016 升级到 1.0.2 已提供事项直接成文不重复追问 |
| [自动化立即运行修复执行说明](docs/serve/run-automation-fix.md) | 017 任务状态字段加宽 varchar(32)、自动化执行路由不进等附件待确认，备份执行重启与立即运行验证，含 macOS 通知图标说明 |
| [全部服务启动说明](docs/serve/run-start-all.md) | 两台机器重启后按顺序启动全部服务：GPU 机 WireGuard+六个 systemd 服务+Milvus/Neo4j 容器，腾讯云 WireGuard+MySQL+Redis+主服务，含健康检查与桌面验证 |
| [Excel 图表技能修复执行说明](docs/serve/run-excel-skill-fix.md) | 弱否定误抑制工具路线修复、SUMIF 公式求值与 018 技能包升级、输入框拖拽添加文件，部署与桌面验证 |
| [数据清理与新企业重置执行说明](docs/serve/run-clean-data.md) | 清空业务数据保留插件/模型/企业设置与验证码邮箱，脚本删 Milvus 旧向量与 Neo4j 旧图谱，清完从注册管理员重新开始 |
| [解析状态 500 修复执行说明](docs/serve/run-parse-status-fix.md) | parse-status Out of sort memory 修复：只查三列 LIMIT 1、同类查询延迟加载大字段、038 补版本复合索引，执行与验证步骤 |
| [批量问答测评执行说明](docs/serve/run-eval-qa.md) | 脚本批量发题集测路由/回答/引用/拒答，生成 Markdown+JSON 报告发回定位问题，凭据走环境变量 |
| [问答测评方法](docs/serve/eval-method.md) | 60 题来源分布、通过判定、问题分析与环节定位、各环节解决办法，对应代码文件方法名与行号 |
| [问答测评指标](docs/serve/eval-metrics.md) | 指标脚本口径与基线实测：检索/生成/端到端/延迟可算指标、代理指标标注、不能计算的指标与所缺数据 |
| [批量删除测评会话执行说明](docs/serve/run-clean-eval.md) | 按标题/首问匹配题集批量删测评会话，先 --dry-run 看清单、输入 DELETE 确认，凭据走环境变量 |
| [Excel 图表视觉优化执行说明](docs/serve/run-excel-chart-visual.md) | 039 升级 Excel 技能到 1.1.9：大画布 220 DPI、大字体、数值标注、中文标题轴名、高对比配色与网格，部署与桌面验证 |

## 目录结构

```
SavaWork-AI/
├── docs/               # 项目文档
│   ├── PRD/            # 产品需求文档
│   ├── api/            # 接口契约（OpenAPI，九个业务域）
│   ├── serve/          # 服务端架构与安装文档
│   ├── sql/            # SQL 架构文档与建表文件
│   └── prototypes/     # 界面原型
├── client/             # 前端代码
│   ├── desktop/        # 桌面客户端（Windows / macOS / Linux）
│   ├── web/            # 浏览器网页端
│   └── mobile/         # 手机 App 端
├── server/             # 服务端代码（FastAPI，九个业务域模块）
└── mineru-service/     # MinerU 独立文档解析服务（与主服务轻量交互）
```
