# MinerU 独立解析 demo 开发机运行说明

目的：先把 MinerU 独立解析服务本身在开发机真实跑一遍，用页面小 demo 测解析功能，记录内存峰值与耗时；demo 通过后再对接主服务。

结构：MinerU 本体监听本机 8100，适配层与 demo 页面监听本机 8200，两个端口都不开公网。Mac 通过 SSH 隧道打开 demo 页面。

## 一、先检查环境（已装的不重复装）

在开发机执行，逐项看输出：

```bash
free -h
df -h ~
python3 --version
uv --version
ls ~/savawork/mineru-service
```

预期：内存约 1.9Gi，磁盘剩余足够装依赖与 basic 模型（模型约 0.8GB，依赖另占数 GB）；uv 已装；`mineru-service` 目录存在（不存在先完成第二步拉代码）。

## 二、拉取代码

Mac 上先提交并推送本次变更，开发机再拉。分支名以 Mac 提交所在分支为准，下面以 `chat-task` 为例，换分支时改分支名：

```bash
cd ~/savawork
git pull --ff-only origin chat-task
ls mineru-service
```

预期：能看到 `pyproject.toml`、`app/`、`tests/`、`samples/`。

## 三、安装锁定依赖

```bash
cd ~/savawork/mineru-service
uv sync
```

说明：

- `pyproject.toml` 里全部是精确版本，MinerU 锁 `4.5.4`，不装最新版。
- 首次 `uv sync` 会生成 `uv.lock`。生成后必须把 `uv.lock` 带回 Mac 提交进 Git，之后所有机器只按锁文件安装。检查方法：`git status --short`，看到 `uv.lock` 是新增文件就说明要带回。
- 开发机公网带宽小，首次下载依赖可能很久，不要中途关终端；失败把完整报错发回来，不要自己改版本号绕过。
- 下载超时（报错含 `operation timed out`、`Invalid tar file` 这类）是网络问题不是版本问题，换国内镜像重试，版本不变：

```bash
UV_HTTP_TIMEOUT=300 uv sync --index-url https://mirrors.cloud.tencent.com/pypi/simple
```

注意：阿里云镜像没有 mineru 4.5.4（同步滞后），报 `no version of mineru==4.5.4` 时不要降版本，换腾讯云镜像（上面这条）或清华镜像 `https://pypi.tuna.tsinghua.edu.cn/simple`；镜像都没有就回官方源加长超时重试：`UV_HTTP_TIMEOUT=600 uv sync`。全部失败把完整报错发回来，不要改版本号、不要单独 pip 装包绕过。

验证版本：

```bash
.venv/bin/mineru version --json
.venv/bin/python -m unittest discover -s tests -v
```

预期：MinerU 版本为 4.5.4；9 个测试全部通过。

## 四、下载 basic 模型并校验

开发机先跑 basic 档（ONNX CPU 小模型，模型约 0.8GB，最低内存约 2GB，开发机临界，正好实测）：

```bash
cd ~/savawork/mineru-service
export MINERU_MODEL_SOURCE=modelscope
export MINERU_TELEMETRY_DISABLED=1
.venv/bin/mineru-kit hardware info --json
.venv/bin/mineru-kit models download --tier basic --small-backend onnx --source modelscope
.venv/bin/mineru-kit models verify --tier basic
```

预期：模型下载完成且校验通过。下载失败或校验失败，把完整输出发回来，不要换档位、不要改版本。

## 五、启动 MinerU 本体（终端一）

用兼容启动脚本，不要写死命令：脚本自动检测 GPU 与 libvulkan，
有 GPU 用 GPU、无 GPU 降级 CPU，并按可用内存给页数护栏建议
（内存 <4Gi 默认 basic + 60 页并警告大文件可能 OOM 被 Killed，
超过护栏的文件拆分或换 GPU/大内存机器）。先只检测看判定：

```bash
cd ~/savawork/mineru-service
bash scripts/start-mineru.sh --check
```

判定无误后正式启动（参数可经 SAVA_MINERU_TIER、
SAVA_MINERU_MAX_MODEL_PAGES、SAVA_MINERU_HOST、SAVA_MINERU_PORT 覆盖）：

```bash
bash scripts/start-mineru.sh
```

预期：先打印运行模式（gpu/cpu 及原因）、可用内存、档位与护栏建议，
再显示服务在 127.0.0.1:8100 启动。这个终端不要关。

另开终端二验证健康：

```bash
curl -s http://127.0.0.1:8100/v1/health
curl -s http://127.0.0.1:8100/v1/tiers
```

预期：健康接口有正常 JSON 返回；tiers 里能看到 basic。

## 六、启动适配层与 demo 页面（终端二）

```bash
cd ~/savawork/mineru-service
.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8200
```

预期：终端显示服务在 127.0.0.1:8200 启动。这个终端不要关。

## 七、Mac 打开 demo 页面

在 Mac 终端执行 SSH 隧道，用户名换成开发机登录名：

```bash
ssh -L 8200:127.0.0.1:8200 <用户名>@118.25.113.146
```

保持这个终端开着，浏览器打开 `http://127.0.0.1:8200`。

预期：看到「随应AI MinerU 解析 demo」页面。不要把 8100、8200 开到公网安全组。

## 八、页面测试步骤与预期

1. 点「检查 MinerU 健康」。预期：状态区显示健康检查结果，`ok` 为 true。
2. 选一份小的 TXT 或 Markdown，档位选自动，点「开始解析」。预期：预检定性原生文档，实际档位 flash，结果区出现 Markdown 全文，能下载结果 ZIP。TXT 与 Markdown 由适配层原生解析不进 MinerU（MinerU 4.5.4 不支持 txt），版本显示 savawork-text-native 属正常。
3. 选一份带表格的 Word，自动档位解析。预期：实际档位 flash，表格在 Markdown 里不拍扁。
4. 选一份小的文字版 PDF，自动档位解析。预期：预检定性文字版 PDF，建议 flash，Markdown 有正文与页码相关结构。
5. 选一份小的扫描件 PDF，自动档位解析。预期：预检定性扫描件，建议 standard 但被开发机封顶 basic，实际档位 basic；解析期间在开发机另开终端看内存：`free -m`，记下最低可用内存。
6. 每份样本记录：文件名、预检定性、请求档位、实际档位、页面显示耗时、结果对不对。样本清单在 `mineru-service/samples/README.md`。

任何一步失败：把页面状态区文字和两个终端的报错原样发回来，不要改代码、不要改版本号。

## 九、停止与回报

测试完在终端一、终端二分别按 Ctrl+C 停止，Mac 隧道终端也 Ctrl+C。

回报内容：

- `uv.lock` 是否已生成，文件大小。
- MinerU 版本输出。
- basic 模型下载耗时与校验结果。
- 每份样本的记录（第八步第 6 条）。
- 扫描件解析时内存最低可用值，机器有没有卡死或重启。
- 失败步骤的完整报错。

根据回报判断开发机够不够用；确认硬件不够，再租更高规格服务器。
