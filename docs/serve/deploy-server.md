# 服务器拉代码并启动服务端

前提：Mac 上已把代码提交并推送到 Git 仓库；服务器已装 uv、Python 3.12、Redis、MySQL 8.0，依赖已装过一次。

## 第一步：检查服务器仓库状态

```bash
cd ~/savawork && git status && git remote -v
```

如果提示不是 git 仓库，说明服务器还没克隆，先执行克隆（仓库地址换成自己的）：

```bash
cd ~ && git clone <仓库地址> savawork
```

## 第二步：拉最新代码

```bash
cd ~/savawork && git pull
```

## 第三步：同步依赖（按 uv.lock，不自动更新）

```bash
cd ~/savawork/server && uv sync
```

## 第四步：准备配置（只需一次）

```bash
cp -n .env.example .env && ls -l .env
```

然后编辑 .env 填 MySQL、Redis、密钥等真实值。cp -n 表示已存在不覆盖，避免冲掉已填配置。.env 不提交 Git。

## 第五步：启动服务端

```bash
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000
```

看到 Uvicorn running 即启动。保持这个终端开着，另开一个终端做第六步。

## 第六步：验证健康检查

```bash
curl http://127.0.0.1:8000/health
```

返回 status ok 且 MySQL、Redis 均正常即成功；degraded 时把返回发回来排查。验证完在第五步终端按 Ctrl+C 停掉，后续用 systemd 守护常驻。

## 启动报 greenlet 缺失时

SQLAlchemy 异步模块需要 greenlet，补装后重新启动：

```bash
cd ~/savawork/server && uv add --index-url https://pypi.tuna.tsinghua.edu.cn/simple greenlet
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000
```

补装会更新 pyproject.toml 与 uv.lock，记得提交回 Git。

## 启动报 bcrypt 缺失时

passlib 密码哈希需要 bcrypt 后端，补装后重启：

```bash
cd ~/savawork/server && uv add --index-url https://pypi.tuna.tsinghua.edu.cn/simple bcrypt
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000
```

补装会更新 pyproject.toml 与 uv.lock，记得提交回 Git。

## 客户端联调时开放监听

防火墙放行 8000 后，服务端还要监听全部网卡，客户端才能直连公网地址：

```bash
cd ~/savawork/server && uv run uvicorn app.main:app --host 0.0.0.0 --port 8000
```

联调地址 http://服务器公网IP:8000。正式部署走 nginx 加企业证书，不直接暴露明文端口。
