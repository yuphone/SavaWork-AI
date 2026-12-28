# 服务器拉代码并启动服务端（一次到位版）

目标：照本文顺序执行一遍，主服务就起来，不中途缺包、不临时补装。
依赖在 `server/pyproject.toml` 全部精确锁定（含代码不直接 import、
但运行时隐式需要的 greenlet、bcrypt、python-multipart），
`uv sync` 按 `server/uv.lock` 一次装齐；服务器上禁止 `uv add` 补装，
补装会改锁文件、与仓库不一致。真缺包时回 Mac 改 pyproject 并提交，
再到服务器拉代码重装。

前提：Mac 上代码已提交并推送到 Git 仓库；服务器已装 uv、Python 3.12、
Redis、MySQL 8.0（环境安装见同目录 install-environment.md、
install-redis-mysql.md、install-dependencies.md）。

## 一、加速通道（先设好，后面所有命令都受益）

### 1. Python 包加速：腾讯云镜像（默认就用，清华源备选）

每个新终端先执行一次，后续 `uv sync` 自动走镜像；
锁文件哈希仍校验、版本不变，只是下载快：

```bash
export UV_INDEX_URL=https://mirrors.cloud.tencent.com/pypi/simple
```

镜像不可用时去掉这个变量（`unset UV_INDEX_URL`）回官方源，命令不变。

### 2. Git 拉代码加速（国内直连 GitHub 慢时才用）

先直连试：`git pull` 能在可接受时间内完成就不用加速。
直连太慢时，公开仓库可用 GitHub 加速通道克隆/拉取，例如：

```bash
git clone https://gh-proxy.com/https://github.com/yuphone/SavaWork-AI.git savawork
```

红线：加速通道是第三方转发，只适合公开代码的测试机拉取；
私有仓库、正式环境、带密钥的仓库一律不用第三方转发，
改走 SSH 密钥直连 GitHub 或企业内网 Git 镜像。

## 二、拉最新代码

```bash
cd ~/savawork && git status && git pull --ff-only
```

- 提示不是 git 仓库：服务器还没克隆，按第一节克隆到 `~/savawork`
  （直连或加速通道二选一）。
- `git status` 有本地改动：先看清是什么，不要直接覆盖；
  服务器原则上不改文件，改动应回 Mac 提交后再拉。
- 分支没有 upstream 时显式写分支：`git pull --ff-only origin <分支名>`。

## 三、同步依赖（一次装齐，不补装）

```bash
export UV_INDEX_URL=https://mirrors.cloud.tencent.com/pypi/simple
cd ~/savawork/server && uv sync --locked
```

- `--locked`：严格按仓库 `uv.lock` 装，锁文件与 pyproject 不一致时
  直接报错停下，而不是悄悄改锁。报错说明 Mac 上改了依赖没更新锁，
  回 Mac 跑 `uv lock` 提交后再拉，不要在服务器上改。
- 首次安装包多、耗时长属正常；装完即全部就绪，
  不会出现启动后再缺 greenlet、bcrypt 之类的情况。

## 四、启动前自检（缺包在这里暴露，不等启动后）

```bash
cd ~/savawork/server && uv run python -c "
import greenlet, bcrypt, multipart, starlette
from passlib.context import CryptContext
assert CryptContext(schemes=['bcrypt']).hash('check')
import app.main
print('self-check ok')
"
```

预期输出 `self-check ok`。这一步同时验：异步引擎的 greenlet、
密码哈希后端 bcrypt、表单解析 python-multipart、直接 import 的
starlette，以及主服务全部模块能正常导入。
任一报错都不要在服务器补装，把报错发回 Mac 修 pyproject 后重走二、三步。

## 五、准备配置（只需一次）

```bash
cd ~/savawork/server && cp -n .env.example .env && ls -l .env
```

然后编辑 `.env` 填真实值：MySQL、Redis、JWT 密钥、加密主密钥
`ENCRYPTION_KEY`（未配置或非法时服务启动失败，属预期保护）、
SMTP、解析服务 `PARSE_*` 等。`cp -n` 表示已存在不覆盖，
避免冲掉已填配置。`.env` 不提交 Git，密钥不要贴到聊天里。

## 六、启动服务端

桌面端联调统一用这一条（监听全部网卡，客户端才能直连）：

```bash
cd ~/savawork/server && uv run uvicorn app.main:app --host 0.0.0.0 --port 8000
```

看到 Uvicorn running 且日志出现「解析巡检与摘要 worker 已启动」
即启动成功。保持这个终端开着，另开终端做第七步。

正式环境收紧：改 `--host 127.0.0.1` 只监听回环，
前面放 nginx 加企业证书走 https，不直接暴露明文 8000；
安全组只放行必要来源。联调期用 0.0.0.0 时同样要把
安全组 8000 限制为自己的 IP，不要对全网开放。

## 七、验证健康检查

```bash
curl -s http://127.0.0.1:8000/health
```

预期返回 status ok，MySQL、Redis 均正常，含 `parseService` 且 ok
（解析服务未启动时该项异常属预期，先看主服务本身）。
返回 degraded 时把完整返回发回来排查，不要先重启碰运气。

## 八、常见问题对照

| 现象 | 原因 | 处理 |
|---|---|---|
| `uv sync --locked` 报锁文件不一致 | Mac 改了 pyproject 没更新 uv.lock | 回 Mac `uv lock` 提交，服务器重拉 |
| 自检 import 报错 | 依赖声明缺失（不应再发生） | 报错发回 Mac 修 pyproject，禁止服务器 `uv add` |
| 启动报 ENCRYPTION_KEY | 主密钥未配置或格式非法 | 按 config-encryption-key.md 配置后重启 |
| 桌面端连不上、日志不动 | 用了 127.0.0.1 监听 | 按第六步用 0.0.0.0 重启，并查安全组 |
| git pull 很慢或超时 | 国内直连 GitHub 慢 | 按第一节加速通道；私有/正式不用第三方转发 |
| uv sync 下载很慢 | 没设镜像变量 | 先执行第一节的 UV_INDEX_URL 再装 |
