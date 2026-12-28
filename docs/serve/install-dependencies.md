# 安装服务端依赖

在腾讯云开发机上执行。架构已定完（back-arch.md 12 项），依赖分两批装，版本由 uv.lock 锁死，不自动更新。走腾讯云镜像（默认，实测快于清华源；慢或缺包时换清华源 `https://pypi.tuna.tsinghua.edu.cn/simple`）。

## 第一步：初始化项目

进入项目目录初始化（只需一次）：

```bash
cd ~/savawork/server
uv init --python 3.12 --name savawork-server
```

## 第二步：第一批依赖（接口层与主库缓存）

```bash
uv add --index-url https://mirrors.cloud.tencent.com/pypi/simple fastapi uvicorn pydantic pydantic-settings sqlalchemy greenlet aiomysql alembic redis httpx python-multipart pyjwt passlib bcrypt cryptography apscheduler
```

说明：fastapi/uvicorn 接口层，sqlalchemy/aiomysql/alembic 连 MySQL 8.0，redis 缓存队列，pyjwt 双令牌，passlib/cryptography 密码与密钥加密，apscheduler 自动化调度。

## 第三步：第二批依赖（Agent 与检索）

```bash
uv add --index-url https://mirrors.cloud.tencent.com/pypi/simple langchain langchain-core langgraph langchain-openai pymilvus neo4j rank-bm25 mcp
```

说明：langchain 优先、复杂流程 langgraph，pymilvus 向量库，neo4j 图谱，rank-bm25 字面检索，mcp 调 MinerU 与插件。

## 第四步：验证

```bash
uv run python -c "import fastapi, sqlalchemy, redis, langchain, langgraph, pymilvus, neo4j; print('ok')"
ls -l uv.lock
```

打印 ok 且 uv.lock 存在即装好。把输出发回来，我把实际锁定版本写进架构文档版本节。

## 暂缓

- MinerU 单独服务，后续单独装，不进主项目依赖。
- 测试与测评依赖（pytest 等）写代码时再加开发依赖组。
