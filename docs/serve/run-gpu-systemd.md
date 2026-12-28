# GPU 机服务 systemd 守护执行说明（三模型 + MinerU）

## 一、为什么改守护（2026-12-28 实测教训）

三模型与 MinerU 原先各开一个 SSH 终端窗口前台运行。SSH 连接超时
断开（终端显示 `Operation timed out`、`Broken pipe`）时，系统会
杀掉该终端的前台进程，服务随之自己停掉——2026-12-28 多次出现
向量/重排序进程不在、聊天报无法连接模型服务、语义路由不可用，
都是这个原因，不是模型自己崩溃。

改 systemd 守护后：服务由系统托管，与 SSH 终端无关，断开、关窗口
都不影响；崩溃自动拉起；机器重启开机自启；日志统一进 journald。
语音识别 `savawork-asr` 此前已是 systemd 守护，本说明补齐其余五个：

| 单元 | 服务 | 端口 | 监听 |
| --- | --- | --- | --- |
| `savawork-llm` | 大模型 Qwen2.5-VL-7B-Instruct-AWQ | 8300 | 10.66.0.2 |
| `savawork-embedding` | 向量模型 Qwen3-Embedding-0.6B | 8310 | 10.66.0.2 |
| `savawork-reranker` | 重排序模型 Qwen3-Reranker-0.6B | 8320 | 10.66.0.2 |
| `savawork-mineru` | MinerU 本体 | 8100 | 127.0.0.1 |
| `savawork-mineru-adapter` | MinerU 适配层 | 8200 | 10.66.0.2 |
| `savawork-gpu.target` | 上面五服务的组，一条命令整组启停 | — | — |

单元文件与安装脚本在仓库 `deploy/gpu-systemd/`，启动参数与
`docs/serve/run-model-deploy.md` 第四节、
`docs/serve/run-parse-gpu-remote.md` 第八节逐项一致。改参数回 Mac
改仓库文件、提交 Git、GPU 机 `git pull` 后重跑安装脚本，不在服务器
手改 `/etc/systemd/system/` 里的单元。

## 二、前置检查（GPU 机执行）

```bash
nvidia-smi                 # 确认 4090、驱动 560、当前显存占用
ip addr show wg0           # 确认 WireGuard 内网 10.66.0.2 在
ls /data/vllm/.venv/bin/vllm /data/savawork/mineru-service/.venv/bin/uvicorn   # 两处 venv 都在
ss -ltnp | grep -E ':(8100|8200|8300|8310|8320) '   # 看旧前台进程占了哪些端口
```

先停旧前台进程：到三模型、MinerU 本体、适配层各自的终端窗口按
Ctrl+C 停掉，确认上面 ss 无 8100/8200/8300/8310/8320 监听再往下。
不停的话端口被占，systemd 单元起不来；安装脚本会检测并拒绝继续，
不会擅自杀进程。语音 8330 不要动。

## 三、安装守护（GPU 机执行）

代码先同步（Mac 提交推送后，GPU 机经加速通道拉取，仅限公开代码测试机）：

```bash
cd /data/savawork && git pull --ff-only
bash /data/savawork/deploy/gpu-systemd/install.sh
```

首次运行脚本生成 `/etc/savawork/models.env` 模板后退出。填三模型
共用 Key（与桌面端登记的千问LLM、千问向量、重排序同一个串；
不进 Git、不贴聊天），再重跑脚本：

```bash
vi /etc/savawork/models.env   # 把 VLLM_API_KEY= 后面填上同串
bash /data/savawork/deploy/gpu-systemd/install.sh
```

脚本做的事：校验 venv 与 Key 非空、检测端口占用、打开 WireGuard
开机自启（`wg-quick@wg0`）、拷贝六个单元到 `/etc/systemd/system/`、
`daemon-reload`、五服务与服务组 `enable` 开机自启并立即启动、
打印状态汇总。重跑脚本安全：单元以仓库为准覆盖并整组重启。

注意 systemd 单元与 EnvironmentFile 都不支持行尾注释，注释必须
独立成行（语音部署 2026-12-28 实测踩坑，行尾注释会被当参数解析、
污染 Key 值）。仓库单元与模板已按此写，不要改回行尾注释。

## 四、健康检查（GPU 机执行）

模型加载需数十秒到几分钟，先看状态再 curl：

```bash
systemctl status savawork-llm savawork-embedding savawork-reranker savawork-mineru savawork-mineru-adapter --no-pager
# 三模型：带 Key 查模型列表，应各返回自己的 served-model-name
curl -s http://10.66.0.2:8300/v1/models -H "Authorization: Bearer $(grep '^VLLM_API_KEY=' /etc/savawork/models.env | cut -d= -f2-)"   # 大模型 savawork-llm
curl -s http://10.66.0.2:8310/v1/models -H "Authorization: Bearer $(grep '^VLLM_API_KEY=' /etc/savawork/models.env | cut -d= -f2-)"   # 向量模型 savawork-embedding
curl -s http://10.66.0.2:8320/v1/models -H "Authorization: Bearer $(grep '^VLLM_API_KEY=' /etc/savawork/models.env | cut -d= -f2-)"   # 重排序模型 savawork-reranker
curl -s http://127.0.0.1:8100/v1/tiers   # MinerU 本体档位，应含 standard 与 mineru-4.5.4
nvidia-smi   # 记录五服务加语音的显存占用基线
```

适配层健康在腾讯云查（带共享密钥）：
`curl -s -H "X-Parse-Service-Key: <共享密钥>" http://10.66.0.2:8200/health`，
应 `ok=true`、`mineruOk=true`、`mineruMode=gpu`。再到桌面端发一句
聊天、问一句企业资料，确认生成与检索都通。

## 五、日常运维命令（GPU 机执行）

```bash
systemctl status savawork-embedding --no-pager        # 看单个服务状态，换单元名看其他
journalctl -u savawork-llm -n 80 --no-pager           # 看最近日志，排障先看这里
journalctl -u savawork-embedding -f                  # 实时跟日志，Ctrl+C 退出跟随不停服务
systemctl restart savawork-reranker                  # 重启单个服务
systemctl restart savawork-gpu.target                # 整组重启五服务
systemctl stop savawork-gpu.target                   # 整组停止（关机省费前可用）
systemctl is-enabled savawork-llm savawork-embedding savawork-reranker savawork-mineru savawork-mineru-adapter wg-quick@wg0   # 应全为 enabled
```

崩溃自动拉起验证（可选，做一次心里有数）：
`systemctl kill -s SIGKILL savawork-embedding` 后等十几秒
`systemctl status savawork-embedding`，应自动回到 active 且
8310 健康检查恢复。开机自启验证：GPU 机重启后不登录，
从腾讯云 curl 三模型与适配层健康，应全部通（模型加载要几分钟）。

轮换三模型 Key：改 `/etc/savawork/models.env` 的 `VLLM_API_KEY`，
`systemctl restart savawork-llm savawork-embedding savawork-reranker`，
桌面端三个企业模型登记同步改 Key，语音 `savawork-asr` 的
`/etc/savawork-asr.env` 若共用同串也要同步改并重启。

## 六、故障对照

| 现象 | 先查 | 处理 |
| --- | --- | --- |
| 单元反复重启、日志 bind 失败 | `ip addr show wg0` 内网 IP 不在 | 先 `systemctl restart wg-quick@wg0`，确认 10.66.0.2 在再重启服务组 |
| 端口被占起不来 | `ss -ltnp` 看谁占 8300 等端口 | 旧前台窗口没停干净，Ctrl+C 停掉或确认进程后处理，不要与 systemd 双开 |
| 三模型 401 | models.env 的 Key 与桌面登记不一致、或值被行尾注释污染 | 核对同串、注释独立成行，改后重启三模型 |
| 显存不足 OOM | `nvidia-smi` 看占用、journalctl 看堆栈 | 先停摘要批处理；仍不足降单元里 gpu-memory-utilization，回 Mac 改仓库再同步 |
| MinerU 本体起不来 | `journalctl -u savawork-mineru`、start-mineru.sh --check 判定 | 缺 libvulkan 按 run-parse-gpu-remote.md 第六节装库；判定 cpu 不要带病跑 |
| 适配层 health 本体不可用 | 本体单元状态、8100 监听 | 先恢复 savawork-mineru，再重启适配层 |
| 服务又自己停了 | `journalctl -u <单元>` 末尾、是否有人 systemctl stop | systemd 守护下 SSH 断开不再杀服务；若仍停看日志是崩溃、OOM 还是被手动停 |
