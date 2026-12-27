# MinerU 解析改走远程 GPU 机部署说明（腾讯云主服务 + muliao GPU 机）

目标：腾讯云小服务器（2 核 / 1.9Gi）只跑主服务、MySQL、Redis，不再跑 MinerU
解析（同机解析已多次 OOM 被 Killed）；MinerU 本体（8100）与适配层（8200）
改到 muliao.com 租的 RTX 4090 GPU 机上跑，腾讯云主服务跨机连过去。
代码与任务协议不变，只改两端 `.env` 与连通方式，依据
`docs/serve/mineru-integration-plan.md` 八点五节「跑法二：独立 GPU 机」。

所有变更本地 Mac 先行、提交 Git、服务器 `git pull` 执行，不在服务器直接改
代码文件；`.env` 只放各自服务器、不进 Git、不贴聊天。GPU 机是第三方租用机：
只放解析所需的临时文件与共享密钥，不放数据库密码、模型 Key 等其他凭据；
真实企业资料会经它解析，正式长期使用前请评估数据合规，测完释放实例前
确认结果已回主服务。

## 一、跨机连通方案：一条 SSH 隧道起步（推荐先这样验证）

跨机一共四条链路，方向各不相同：

| 链路 | 发起方 | 目标 | 用途 |
| --- | --- | --- | --- |
| 1 | GPU 机适配层 | 腾讯云 Redis 6379 | 领解析任务（队列 `savawork:parse:queue`） |
| 2 | GPU 机适配层 | 腾讯云主服务 8000 | 换任务详情、报开始、回推结果、签名下载原文件 |
| 3 | 腾讯云主服务 | GPU 机适配层 8200 | 健康检查、巡检查询、下载结果包 |
| 4 | GPU 机适配层 | GPU 机本体 8100 | 本机解析，不跨机 |

红线：Redis 6379、适配层 8200、本体 8100 一律不裸奔公网（Redis 无强认证
裸奔等于把队列和数据送人；8200/8100 裸奔等于解析服务任人调用）。
主服务 8000 目前是公网 http 供桌面端联调，这是既有现状，本说明不扩大它；
内部接口 `/internal/*` 靠共享密钥与签名保护，但 8000 仍应尽快在安全组
收紧到只放行自己 IP，正式环境上 https。

起步方案：从腾讯云向 GPU 机建**一条** SSH 连接，三个端口转发全挂在上面，
两端程序都只连本机回环口，配置里全是 `127.0.0.1`，不开任何新公网端口：

- `-L 127.0.0.1:8200:127.0.0.1:8200`（本地转发）：腾讯云本机 8200 →
  GPU 机 8200。主服务连 `127.0.0.1:8200` 即连到 GPU 机适配层（链路 3）。
- `-R 127.0.0.1:18000:127.0.0.1:8000`（远程转发）：GPU 机本机 18000 →
  腾讯云 8000。适配层连 `127.0.0.1:18000` 即连到主服务（链路 2）。
- `-R 127.0.0.1:16379:127.0.0.1:6379`（远程转发）：GPU 机本机 16379 →
  腾讯云 Redis。适配层连 `127.0.0.1:16379` 即领到任务（链路 1）。

转发两端都显式绑 `127.0.0.1`，不会在任一台机器上对外监听。
长期方案：WireGuard 或 Tailscale 组虚拟内网，两机各拿一个内网 IP，
把下文 `.env` 里的 `127.0.0.1:18000/16379/8200` 换成对方内网 IP 与真实
端口（8000/6379/8200）即可，代码与流程不变；隧道方案先跑通验证，
再决定是否切长期方案。

占位符说明：下文 `<GPU机地址>`、`<GPU_SSH端口>`、`<GPU用户名>` 按
muliao.com 控制台给的 SSH 登录信息填；腾讯云侧命令在腾讯云服务器执行，
GPU 侧命令在 GPU 机执行，每节都标明在哪台机器上跑。

## 二、准备：腾讯云停掉本体与适配层，只留主服务

在腾讯云执行。先停同机解析，避免旧适配层抢队列、也避免隧道 `-L 8200`
与旧适配层端口冲突：

1. 到 MinerU 本体（8100）终端按 Ctrl+C 停掉；到适配层（8200）终端
   按 Ctrl+C 停掉。主服务（8000）终端不要动。
2. 确认端口已释放、主服务与 Redis 还在：

```bash
ss -ltnp | grep -E ':(8000|8100|8200|6379) '
redis-cli ping
curl -s http://127.0.0.1:8000/health
```

预期：8100、8200 无监听；8000、6379 有监听；Redis 返回 `PONG`；
主服务 health 有返回（此时 `parseService` 不 ok 属正常，GPU 机还没接上）。

注意：主服务须能经回环口访问（隧道把 GPU 机请求送到腾讯云
`127.0.0.1:8000`）。主服务以 `--host 0.0.0.0` 启动时回环口包含在内，
没问题；Redis 同理，默认监听本机即可，隧道送达的也是回环口。

## 三、准备：腾讯云生成专用 SSH 密钥并授权到 GPU 机

在腾讯云执行。给隧道单独生成一把密钥，不复用个人密钥，方便日后吊销：

```bash
ssh-keygen -t ed25519 -f ~/.ssh/savawork_gpu_tunnel -N '' -C 'savawork-parse-tunnel'
cat ~/.ssh/savawork_gpu_tunnel.pub
```

把打印出的公钥一行复制下来。在 GPU 机执行（先用 muliao 控制台给的
密码或既有方式登录一次）：

```bash
mkdir -p ~/.ssh && chmod 700 ~/.ssh
echo '<上一步复制的公钥整行>' >> ~/.ssh/authorized_keys
chmod 600 ~/.ssh/authorized_keys
```

回到腾讯云验证免密登录（首次会问是否信任主机指纹，核对后输 yes）。
命令里两个算法参数不能省：腾讯云到 muliao GPU 机这条链路用默认
`curve25519-sha256` + `chacha20-poly1305` 会卡在密钥交换
（`expecting SSH2_MSG_KEX_ECDH_REPLY` 后无响应），真机实测改用
`ecdh-sha2-nistp256` + `aes128-ctr` 后免密登录成功；下文隧道命令与
常驻服务同理。占位符替换：`<GPU_SSH端口>`、`<GPU用户名>`、
`<GPU机地址>` 换成 muliao 控制台给的实际值，其余原样复制：

```bash
ssh -o KexAlgorithms=ecdh-sha2-nistp256 -c aes128-ctr -i ~/.ssh/savawork_gpu_tunnel -p <GPU_SSH端口> <GPU用户名>@<GPU机地址> 'hostname; nvidia-smi --query-gpu=name --format=csv,noheader'
```

预期：直接输出 GPU 机主机名与 `NVIDIA GeForce RTX 4090`，不问密码。

## 四、GPU 机：复查硬件与 libvulkan（机器重开过必须复查）

在 GPU 机执行。GPU 机此前跑过 demo、装过 `libvulkan1`，但实例重开或
重装后系统库可能不在，先查后装：

```bash
nvidia-smi
free -h; df -h /data; nproc
ldconfig -p | grep libvulkan.so.1 || echo '缺 libvulkan，需要安装'
```

预期：RTX 4090、驱动 560、内存约 114G、`/data` 有足够空间；
`ldconfig` 有输出即 Vulkan 库在。缺失时按 `run-mineru-gpu.md` 第二节装：
先停 apt 自动更新再 `apt-get update && apt-get install -y libvulkan1`。
不要装 `mineru[full]`（torch 为 CUDA 13 构建，驱动 560 用不上，
基础包经 Vulkan 用 GPU 即可）。

## 五、GPU 机：拉代码并装依赖（清华镜像）

在 GPU 机执行。代码此前在 `/data/savawork`，先看在不在、在就拉最新：

```bash
ls /data/savawork/mineru-service/scripts/start-mineru.sh
cd /data/savawork && git pull
```

目录不存在（新实例）时按 `run-mineru-gpu.md` 第三节重新克隆到
`/data/savawork`（加速通道只拉公开代码；不通时从 Mac 打包 scp）。
uv 不在时先装：`curl -LsSf https://astral.sh/uv/install.sh | sh` 后重开终端。

装依赖走清华镜像（锁文件哈希仍校验，MinerU 锁 4.5.4 不变）：

```bash
cd /data/savawork/mineru-service
export UV_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
uv sync
```

镜像不可用时去掉 `UV_INDEX_URL` 回官方源重试；中断后重跑同一命令
走缓存续装。`uv.lock` 若被更新，记下带回 Mac 提交。

下载 standard 模型（此前下过会走缓存秒过）：

```bash
export MINERU_MODEL_SOURCE=modelscope
export MINERU_TELEMETRY_DISABLED=1
.venv/bin/mineru-kit models download --tier standard
```

## 六、两端 .env 逐项配置（对照真实配置名）

共享密钥两端同值：沿用腾讯云主服务 `.env` 里现有的 `PARSE_SERVICE_KEY`
（不要新生成，否则两端要一起改）；把同一个值填到 GPU 机适配层。
密钥只在两台服务器 `.env` 里出现，不贴聊天、不进 Git。

### 6.1 GPU 机适配层 `/data/savawork/mineru-service/.env`

没有就 `cp .env.example .env` 后改下面几项，其余保持模板默认
（结果包有效期 1800 秒、保留 86400 秒、单文件上限 200MB、超时口径等）：

```bash
# 作用：适配层调用 MinerU 本体的地址。本体与适配层同在 GPU 机，只监听回环口 8100、不开公网；填公网地址会绕出去且可能被安全组拦，填错端口则健康检查显示本体不可用、任务全部失败。
SAVA_MINERU_API_URL=http://127.0.0.1:8100
# 作用：适配层调用 MinerU 本体时带的本体 API 密钥，本体未启用鉴权时留空。这不是两端共享密钥，别把共享密钥填这里；本体启用鉴权而这里为空或不一致会返回 401、解析失败。
SAVA_MINERU_API_KEY=
# 作用：本机解析档位封顶。GPU 机算力足，封顶 standard 保结构与表格质量；填 basic 扫描件表格大量丢失。须与主服务 PARSE_TIER_CEILING 一致，以低的一方为准。
SAVA_MINERU_TIER_CEILING=standard
# 作用：模型档单文件页数护栏，超过直接判 PAGE_LIMIT_EXCEEDED 不解析。GPU 机内存足放宽到 1000 页；填太小（如小机用的 60/120）大手册被误拦，填过大超大文件可能耗尽显存/内存拖死本体。
SAVA_MINERU_MAX_MODEL_PAGES=1000
# 作用：是否开启适配层后台 worker 去 Redis 领解析任务，1 开 0 关。必须为 1；填 0 适配层只剩健康检查，任务永远 queued 没人领。
SAVA_MINERU_WORKER_ENABLED=1
# 作用：适配层同时领几个解析任务，设 2 最多同时处理 2 份资料；本体启动脚本当前并发 1，两个任务到本体处排队串行、不报错。填太大多个大文件同时进本体可能显存/内存不足被系统杀。
SAVA_MINERU_WORKER_CONCURRENCY=2
# 作用：适配层访问腾讯云主服务的地址（换任务详情、回调、签名下载）。写 GPU 机本机 18000 是因反向隧道把本机 18000 转发到腾讯云主服务 8000（见第一节端口对照）；填腾讯云公网 IP 内部接口走公网 http 明文，填 8000 则连 GPU 机本机、那里没有主服务。
SAVA_MINERU_MAIN_SERVICE_URL=http://127.0.0.1:18000
# 作用：适配层领任务用的 Redis 地址。写本机 16379 同理，经反向隧道转发到腾讯云 Redis 6379，末尾 /0 是 0 号库；填错端口连不上，填错库号领不到任务（派单队列不在那个库）。
SAVA_MINERU_REDIS_URL=redis://127.0.0.1:16379/0
# 作用：解析任务队列名，适配层从这个队列领任务。必须与主服务派单队列名逐字一致；改名或打错字任务只进不出、永远待解析。
SAVA_MINERU_PARSE_QUEUE=savawork:parse:queue
# 作用：适配层与主服务互认的共享密钥（请求头 X-Parse-Service-Key）。必须与腾讯云主服务 PARSE_SERVICE_KEY 同值，沿用现有值不要新生成；不一致内部接口一律 401，换详情、回调、巡检全失败。
SAVA_MINERU_PARSE_SERVICE_KEY=<与主服务一致的共享密钥>
# 作用：结果包下载地址前缀，拼给主服务下载用，写主服务视角地址：主服务经隧道 -L 从其本机 8200 取。填 GPU 机公网地址会被主服务防 SSRF 校验拦下（主机须与 PARSE_SERVICE_URL 一致）。
SAVA_MINERU_PUBLIC_BASE_URL=http://127.0.0.1:8200
# 作用：是否开放 demo 测试页面，1 开 0 关。远程 GPU 机关闭，避免多一个可上传文件入口；填 1 不影响解析，但多一分暴露面。
SAVA_MINERU_DEMO_ENABLED=0
```

两个地址最容易填错，记住口径：`SAVA_MINERU_PUBLIC_BASE_URL` 是
「主服务下载结果包时用的地址」，主服务代码还会校验结果包地址主机与
`PARSE_SERVICE_URL` 主机一致（防 SSRF），隧道方案下两者都是
`127.0.0.1` 才对得上；`SAVA_MINERU_MAIN_SERVICE_URL` 是「适配层
访问主服务用的地址」，经反向隧道是 GPU 机本机 18000。

### 6.2 腾讯云主服务 `~/savawork/server/.env`

改下面五项，其余 PARSE_*（下载有效期、重试、超时、巡检）保持现状：

```bash
# 作用：主服务调用适配层的地址（健康检查、巡检、取结果包）。适配层在 GPU 机，经隧道 -L 映射到腾讯云本机 8200，与同机跑法同值不用改；填 GPU 机公网地址既连不进（8200 不开公网）也不安全。
PARSE_SERVICE_URL=http://127.0.0.1:8200
# 作用：主服务与适配层互认的共享密钥。保持现有值不动，GPU 机适配层 SAVA_MINERU_PARSE_SERVICE_KEY 填同一个值；两端不一致内部接口一律 401，解析链路全断。
PARSE_SERVICE_KEY=<现有共享密钥，不动>
# 作用：原文件签名下载与结果回调地址前缀，拼给适配层访问用，写适配层视角地址：适配层在 GPU 机经反向隧道从其本机 18000 访问。填腾讯云公网 IP 虽能通，但内部接口绕公网 http 明文。
PARSE_PUBLIC_BASE_URL=http://127.0.0.1:18000
# 作用：全公司解析档位封顶，派单时告诉适配层最高可用档位。GPU 机算力足升 standard；仍填 basic 扫描件表格质量明显下降。须与适配层 SAVA_MINERU_TIER_CEILING 一致，以低的一方为准。
PARSE_TIER_CEILING=standard
# 作用：是否开启主服务侧解析巡检与摘要 worker（巡检兜底取结果、超时重试、图片/表格摘要生成），true 开 false 关。必须为 true；关掉回调丢失时没人兜底、摘要永远 pending。
PARSE_WORKER_ENABLED=true
```

`PARSE_PUBLIC_BASE_URL` 同样易错：它拼出的原文件签名下载地址与
结果回调地址是给 GPU 机适配层访问的，写腾讯云公网 IP 虽然也能通，
但等于让内部接口绕公网 http 明文走，不要这样填；写隧道回环口
`127.0.0.1:18000` 全程加密在 SSH 隧道里。

改完 `.env` 后主服务要重启才生效，放在第八节启动顺序里一起做。

## 七、建 SSH 隧道（腾讯云执行，先手动验证）

在腾讯云新开一个终端执行，终端保持开启（Ctrl+C 即断隧道）。
算法参数同第三节：默认算法在此链路卡密钥交换，必须指定
`ecdh-sha2-nistp256` + `aes128-ctr`。占位符替换：
`<GPU_SSH端口>`、`<GPU用户名>`、`<GPU机地址>` 换成实际值：

```bash
ssh -N \
  -o KexAlgorithms=ecdh-sha2-nistp256 \
  -c aes128-ctr \
  -o ExitOnForwardFailure=yes \
  -o ServerAliveInterval=30 \
  -o ServerAliveCountMax=3 \
  -i ~/.ssh/savawork_gpu_tunnel \
  -L 127.0.0.1:8200:127.0.0.1:8200 \
  -R 127.0.0.1:18000:127.0.0.1:8000 \
  -R 127.0.0.1:16379:127.0.0.1:6379 \
  -p <GPU_SSH端口> <GPU用户名>@<GPU机地址>
```

参数说明：`-o KexAlgorithms=ecdh-sha2-nistp256 -c aes128-ctr` 避开默认算法在此链路卡密钥交换的问题（见第三节）；`-N` 只转发不执行远程命令；`ExitOnForwardFailure=yes`
任一转发建不起来就直接报错退出，不带病运行；`ServerAlive*`
每 30 秒探活、连续 3 次无响应断开，避免半死连接占着端口。

隧道起来后另开终端逐跳验证（此时 GPU 机适配层还没启动，
第一条连不上属正常，先验后两条的反向方向）：

```bash
# 腾讯云上：8200 转发口已监听（连通性等适配层启动后在第八节验）
ss -ltnp | grep 127.0.0.1:8200
# GPU 机上：经反向隧道能到主服务与 Redis
curl -s http://127.0.0.1:18000/health
redis-cli -p 16379 ping
```

预期：腾讯云 8200 有监听；GPU 机 curl 返回主服务 health JSON；
`redis-cli` 返回 `PONG`（GPU 机没装 redis-cli 时跳过，第八节适配层
健康检查里的 queueDepth 能侧面证明 Redis 通）。

手动验证跑通后，把隧道做成常驻：装 autossh 并用 systemd 托管
（腾讯云执行；占位符 `<腾讯云运行账号>`、`<GPU_SSH端口>`、
`<GPU用户名>`、`<GPU机地址>` 全部换成实际值，`ExecStart` 里的
算法参数同第三节不能省，默认算法在此链路卡密钥交换）：

```bash
sudo apt-get install -y autossh
sudo tee /etc/systemd/system/savawork-parse-tunnel.service >/dev/null <<'EOF'
[Unit]
Description=SavaWork MinerU parse SSH tunnel to GPU machine
After=network-online.target
Wants=network-online.target

[Service]
User=<腾讯云运行账号>
ExecStart=/usr/bin/autossh -M 0 -N -o KexAlgorithms=ecdh-sha2-nistp256 -c aes128-ctr -o ExitOnForwardFailure=yes -o ServerAliveInterval=30 -o ServerAliveCountMax=3 -i /home/<腾讯云运行账号>/.ssh/savawork_gpu_tunnel -L 127.0.0.1:8200:127.0.0.1:8200 -R 127.0.0.1:18000:127.0.0.1:8000 -R 127.0.0.1:16379:127.0.0.1:6379 -p <GPU_SSH端口> <GPU用户名>@<GPU机地址>
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
EOF
sudo systemctl daemon-reload
sudo systemctl enable --now savawork-parse-tunnel
systemctl status savawork-parse-tunnel --no-pager
```

注意：手动隧道终端与 systemd 隧道不能同时跑（端口冲突，
`ExitOnForwardFailure` 会让后起的报错退出）；切常驻前先 Ctrl+C
停掉手动那条。GPU 机释放或换地址后，改 unit 里地址端口再
`systemctl restart savawork-parse-tunnel`。

## 八、启动顺序与健康检查

顺序：隧道（第七节）→ GPU 机本体 8100 → GPU 机适配层 8200 →
腾讯云主服务重启（加载新 `.env`）。

GPU 机先只检测不启动，确认判定为 gpu：

```bash
cd /data/savawork/mineru-service
bash scripts/start-mineru.sh --check
```

预期输出要点：`运行模式：gpu`（检测到 RTX 4090 且 libvulkan 存在）、
本体档位 standard、建议页数护栏 1000 页、无低内存警告。
若判定 cpu 并提示缺 libvulkan，回第四节装库后重查，不要带病启动
（CPU 跑大文件正是这次要避开的问题）。

判定正确后启动本体（终端保持开启）：

```bash
bash scripts/start-mineru.sh
```

另开终端启动适配层（只监听回环口，靠隧道对外提供服务）：

```bash
cd /data/savawork/mineru-service
.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8200
```

已知口径：适配层并发设 2，但本体启动脚本当前 `--concurrency 1`，
两个任务到本体处会排队串行解析，不报错；要真并行需回 Mac 改脚本
再同步，不要直接改 GPU 机文件。

腾讯云重启主服务加载新配置（8000 终端 Ctrl+C 后按既有命令重启，
桌面端联调仍用 `--host 0.0.0.0 --port 8000`）。

健康检查逐跳验，全部通过再验资料：

```bash
# GPU 机：本体档位（/health 路径不存在，用 /v1/tiers）
curl -s http://127.0.0.1:8100/v1/tiers
# GPU 机：适配层健康（带共享密钥；mineruMode 应为 gpu）
curl -s -H "X-Parse-Service-Key: <共享密钥>" http://127.0.0.1:8200/health
# 腾讯云：经隧道到适配层（证明 -L 方向通）
curl -s -H "X-Parse-Service-Key: <共享密钥>" http://127.0.0.1:8200/health
# 腾讯云：主服务健康（parseService 应为 ok）
curl -s http://127.0.0.1:8000/health
```

预期：本体返回 flash/basic/standard 三档与 `mineru-4.5.4`；
适配层 health `ok=true`、`mineruOk=true`、`mineruMode=gpu`、
`tierCeiling=standard`、`queueDepth` 为数字（证明 Redis 经隧道通）、
`runningCount` 为 0；主服务 health 含 `parseService` 且 ok。
密钥不对返回 401 属预期，先核对两端 `.env` 是否同值。

## 九、验证一份资料整份重新解析

用管理员账号登录桌面端，管理 → 企业资料库：

1. 先挑之前失败的最小一份（如 1.7MB 快速档那份），点
   「操作 → 整份重新解析」确认。预期：徽标待解析灰 → 解析中橙
   （约 3 秒自动刷新）→ 已入库可引用绿，显示档位·页数·元素数，
   元素数大于 0；GPU 机本体终端有新任务日志，`nvidia-smi`
   能看到显存占用。
2. 再验一份此前同机跑不动的：82 页或 139 页那份（护栏已放宽到
   1000 页，不应再报 `PAGE_LIMIT_EXCEEDED`），以及一份三菱手册
   （加密误判已修复，空打开密码应放行解析）。预期均能就绪；
   大文件耗时参考实测基准：494 页 basic 约 3.5 分钟、
   扫描件 standard 约 4.4 分钟。
3. 看摘要徽标：有图片表格的资料显示「摘要生成中 x/y」并递增，
   补完消失。无公司指定模型时 x 不动，先在模型设置标记，
   这与解析链路无关、不要误判为解析失败。

服务端核对（腾讯云执行，可选）：

```bash
mysql -u savawork -p savawork -e "SELECT status, summary_status, COUNT(*) FROM documents WHERE deleted_at IS NULL GROUP BY status, summary_status; SELECT COUNT(*) AS elements FROM document_elements WHERE deleted_at IS NULL; SELECT task_type, status, COUNT(*) FROM ingestion_tasks WHERE deleted_at IS NULL GROUP BY task_type, status;"
```

预期：ready 资料增多、elements 大于 0、parse 任务陆续 succeeded。
其余失败资料（真加密、损坏等）保持失败并写明原因属预期，
逐份点整份重新解析即可，不用批量脚本。

## 十、常见失败对照

| 现象 | 先查 | 处理 |
| --- | --- | --- |
| 隧道启动报 `bind: Address already in use` | 腾讯云旧适配层没停，或手动隧道与 systemd 隧道同跑 | 按第二节停旧适配层；隧道只保留一条 |
| 腾讯云 curl 8200 连接拒绝 | 隧道没起、或 GPU 机适配层没起、或适配层绑错地址 | 依次查隧道进程、GPU 机 8200 监听（须 `127.0.0.1:8200`） |
| GPU 机 curl 18000 连接拒绝 | 反向转发没建、或腾讯云主服务没起 | 查隧道命令 `-R 18000` 一行与主服务 8000 监听 |
| 适配层 health 里 queueDepth 报错/队列不消费 | Redis 反向转发 16379 不通，或 `SAVA_MINERU_WORKER_ENABLED` 未开 | GPU 机 `redis-cli -p 16379 ping`；核对 `.env` 队列名与开关后重启适配层 |
| health 返回 401 | 两端共享密钥不一致 | 核对主服务 `PARSE_SERVICE_KEY` 与适配层 `SAVA_MINERU_PARSE_SERVICE_KEY` 同值，改后重启对应服务 |
| 任务报 `DOWNLOAD_FAILED` | `PARSE_PUBLIC_BASE_URL` 填错（常见误填腾讯云公网 IP 或 8000） | 改回 `http://127.0.0.1:18000` 并重启主服务，再整份重新解析 |
| 回推报结果包地址不合法 | `SAVA_MINERU_PUBLIC_BASE_URL` 与 `PARSE_SERVICE_URL` 主机不一致 | 两者都应为 `127.0.0.1`（端口 8200），改后重启适配层 |
| 仍报 `PAGE_LIMIT_EXCEEDED` | GPU 机 `.env` 护栏没改或适配层没重启 | 确认 `SAVA_MINERU_MAX_MODEL_PAGES=1000`、`SAVA_MINERU_TIER_CEILING=standard` 后重启适配层 |
| `--check` 判定 cpu | 缺 libvulkan 或驱动异常 | 回第四节装 `libvulkan1`、`nvidia-smi` 复查，不要 CPU 带病跑大文件 |
| 解析中途隧道断开 | 网络抖动、GPU 机重启 | autossh 会自动重连；任务靠重试与巡检回收，隧道恢复后观察徽标，必要时整份重新解析 |
| uv sync 极慢或缺包 | 镜像问题 | 换清华/腾讯镜像重试，不要降 MinerU 版本凑包 |

## 十一、回滚与收尾

回滚到同机解析：腾讯云主服务 `.env` 把 `PARSE_PUBLIC_BASE_URL`
改回 `http://127.0.0.1:8000`、`PARSE_TIER_CEILING` 改回 basic，
停隧道（`sudo systemctl stop savawork-parse-tunnel`），腾讯云按
`run-parse-integration.md` 重新启动本体与适配层，重启主服务。
任务协议不变、无数据迁移；同机小内存护栏与 OOM 风险随之回来，
只作临时回滚。

收尾清单：

- GPU 机释放前确认资料已 ready、结果包已回主服务（元素落库），
  不要把唯一副本留在租用机上；释放后隧道 unit 可停用删除，
  腾讯云上专用密钥 `~/.ssh/savawork_gpu_tunnel` 一并删除。
- 联调完成后轮换共享密钥：两端 `.env` 同步改新值并重启，
  旧值即失效（密钥曾在开发期多处使用，正式化前必须轮换）。
- 主服务 8000 安全组收紧到自己 IP、正式环境上 https，
  与本说明的隧道加密是两件事，都要做。

## 回报清单

部署后把以下结果发回：`--check` 判定输出、两端 health 输出、
隧道验证三条结果、验证资料的徽标变化与耗时、上面 SQL 核对输出、
失败资料的 failureCode。报错保留完整日志，不要改服务器文件，
回 Mac 修正再同步。
