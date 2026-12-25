# 随应AI SavaWork 服务端

FastAPI + Uvicorn，Python 3.12，模块化单体，按九个业务域分模块。接口契约见项目 `docs/api/`（OpenAPI，91 路径 112 接口），后端架构见 `docs/serve/back-arch.md`，检索架构见 `docs/serve/retrieval-arch.md`。

## 环境检查与安装

先检查再安装，未装才装：

- Python 3.12 与 uv：见 `docs/serve/install-environment.md`
- 项目依赖（版本锁死）：见 `docs/serve/install-dependencies.md`
- Redis 与 MySQL 8.0：见 `docs/serve/install-redis-mysql.md`，含未装时的安装步骤，保证可移植部署

## 启动方法

```bash
cp .env.example .env   # 填数据库、Redis、密钥等真实配置，.env 不入库
uv sync                # 按 uv.lock 装依赖，不自动更新
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000
```

健康检查：`GET /health` 返回 MySQL、Redis 连通状态；接口统一前缀 `/api/v1`。

## 目录说明

- `app/main.py`：应用入口，挂载九域路由、统一错误处理、来源端中间件、健康检查
- `app/core/`：共享基础层，配置、数据库、Redis、安全、错误、分页、日志
- `app/modules/`：九个业务域各一包，域内 `router.py` 接口层、`service.py` 业务层、`models.py` 数据层、`schemas.py` 出入参；域间只通过业务层接口调用，不跨域直查表

九域：auth 账号、chat 聊天任务、knowledge 知识库、permissions 权限审批、admin 管理统计、plugins 插件、automation 自动化、models 模型设置、notifications 通知流式。

## 通用约定

成功直接返回数据，HTTP 状态码表成败；出错统一 Error（code/message/requestId/details）；列表页码分页 pageSize 可选 10/20/30/50/100 默认 10，聊天历史游标分页；字段小驼峰，ID 字符串，时间 ISO 8601 带时区 UTC；每请求带 X-Client-Platform 头标记来源端；全部逻辑删除。

## 目录树

```
server/
├── pyproject.toml            # 项目与依赖声明，版本与 uv.lock 锁定一致
├── .env.example              # 配置模板，复制为 .env 填真实值，.env 不入库
├── README.md                 # 本文件
└── app/                      # 服务端代码包
    ├── __init__.py
    ├── main.py               # 入口：挂载九域路由、统一错误、来源端中间件、健康检查
    ├── core/                 # 共享基础层
    │   ├── __init__.py
    │   ├── config.py         # 配置读取（环境变量）
    │   ├── database.py       # MySQL 连接池与会话
    │   ├── redis_client.py   # Redis 客户端
    │   ├── security.py       # 双令牌、密码哈希、密钥加密
    │   ├── errors.py         # 统一 Error 与业务异常
    │   ├── pagination.py     # 页码分页与游标分页
    │   └── logging_config.py # 日志配置
    └── modules/              # 九个业务域，域内 router/service/models/schemas 四层
        ├── __init__.py
        ├── auth/             # 账号：初始化、注册、登录、令牌、个人信息
        ├── chat/             # 聊天任务：会话、流式回答、分享、导出
        ├── knowledge/        # 知识库：资料上传、解析、检索
        ├── permissions/      # 权限审批：角色、员工、申请批准
        ├── admin/            # 管理统计：用量、低分复盘、审计
        ├── plugins/          # 插件：市场、个人 MCP、启停
        ├── automation/       # 自动化：定时任务与执行记录
        ├── models/           # 模型设置：企业模型、个人 Key、记忆、设置
        └── notifications/    # 通知流式：通知、SSE 推送、语音转文字
```

每域目录内含 `__init__.py`、`router.py`（接口层）、`service.py`（业务层）、`models.py`（数据层）、`schemas.py`（出入参）五个文件。
