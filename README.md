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

## 目录结构

```
SavaWork-AI/
├── docs/               # 项目文档
│   ├── PRD/            # 产品需求文档
│   ├── api/            # 接口契约（OpenAPI，九个业务域）
│   ├── serve/          # 服务端架构与安装文档
│   └── prototypes/     # 界面原型
├── client/             # 前端代码
│   ├── desktop/        # 桌面客户端（Windows / macOS / Linux）
│   ├── web/            # 浏览器网页端
│   └── mobile/         # 手机 App 端
└── server/             # 服务端代码（FastAPI，九个业务域模块）
```
