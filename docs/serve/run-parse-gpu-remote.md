# MinerU 解析改走远程 GPU 机部署说明（腾讯云主服务 + muliao GPU 机，WireGuard 组网）

目标：腾讯云小服务器（2 核 / 1.9Gi）只跑主服务、MySQL、Redis，不再跑 MinerU
解析（同机解析已多次 OOM 被 Killed）；MinerU 本体（8100）与适配层（8200）
改到 muliao.com 租的 RTX 4090 GPU 机上跑。两机用 WireGuard 组虚拟内网，
代码与任务协议不变，只改两端 `.env` 地址与连通方式。依据
`docs/serve/mineru-integration-plan.md` 八点五节「跑法二：独立 GPU 机」，
主应用与 MinerU 的交互细节见 `docs/serve/mineru-interaction.md`。

状态：2026-12-27 已实测打通。WireGuard ping 约 27ms，主服务健康检查
`status/mysql/redis/parseService` 全 ok；82 页资料快速档 486 个元素、
67 页资料基础档 757 个元素均已入库可引用；三菱 14.7MB 手册
（文件名带冒号）修复后解析成功。图片/表格摘要生成失败是摘要模型
未就绪（公司指定/视觉模型未确认），与解析链路无关，先 ready 后台异步补。

所有变更本地 Mac 先行、提交 Git、服务器 `git pull` 执行，不在服务器直接改
代码文件；`.env` 与 WireGuard 私钥只放各自服务器、不进 Git、不贴聊天。
GPU 机是第三方租用机：只放解析所需的临时文件与共享密钥，不放数据库密码、
模型 Key 等其他凭据；真实企业资料会经它解析，正式长期使用前请评估数据
合规，测完释放实例前确认结果已回主服务。

## 一、跨机连通方案：WireGuard 虚拟内网（2026-12-27 定版）

原 SSH 隧道方案（一条 SSH 连接挂三个端口转发）2026-12-27 下午长时间实测
不稳定：会话心跳活着但转发数据面超时、0 字节，三转发合一条必有一向不通，
反复调算法与参数无果。结论：SSH 隧道不适合硬撑三路跨机长连接，改用
WireGuard 组网，两机各拿一个内网 IP，程序直接连对方内网 IP 与真实端口。
SSH 隧道只作历史记录与临时回滚手段，见第十一节，不再作为推荐方案。

内网规划：

| 机器 | WireGuard 内网 IP | 角色 |
| --- | --- | --- |
| 腾讯云（主服务、MySQL、Redis） | `10.66.0.1/24` | WireGuard 监听端，UDP 51820 |
| muliao GPU 机（MinerU 本体、适配层） | `10.66.0.2/24` | 主动连接腾讯云，`PersistentKeepalive = 25` |

GPU 机主动向腾讯云发起连接，GPU 机侧不需要开放任何入站端口；腾讯云侧
只需在防火墙/安全组放行 UDP 51820 入站。WireGuard 本身加密，内网流量
不走公网明文。

跨机一共四条链路，方向各不相同：

| 链路 | 发起方 | 目标 | 用途 |
| --- | --- | --- | --- |
| 1 | GPU 机适配层 | 腾讯云 Redis `10.66.0.1:6379` | 领解析任务（队列 `savawork:parse:queue`） |
| 2 | GPU 机适配层 | 腾讯云主服务 `10.66.0.1:8000` | 换任务详情、报开始、回推结果、签名下载原文件 |
| 3 | 腾讯云主服务 | GPU 机适配层 `10.66.0.2:8200` | 健康检查、巡检查询、下载结果包 |
| 4 | GPU 机适配层 | GPU 机本体 `127.0.0.1:8100` | 本机解析，不跨机 |

红线：Redis 6379、适配层 8200、本体 8100 一律不裸奔公网（Redis 无强认证
裸奔等于把队列和数据送人；8200/8100 裸奔等于解析服务任人调用）。
它们只监听回环口或 WireGuard 内网 IP。主服务 8000 目前是公网 http 供桌面端
联调，这是既有现状，本说明不扩大它；内部接口 `/internal/*` 靠共享密钥与
签名保护，但 8000 仍应尽快在安全组收紧到只放行自己 IP，正式环境上 https。

占位符说明：下文 `<腾讯云公网IP>`、`<GPU机公钥>`、`<腾讯云公钥>` 按实际值填；
腾讯云侧命令在腾讯云服务器执行，GPU 侧命令在 GPU 机执行，每节都标明
在哪台机器上跑。所有安装命令默认带国内加速（腾讯云镜像，清华源备选），不等提醒。

## 二、准备：腾讯云停掉本体与适配层，只留主服务

在腾讯云执行。先停同机解析，避免旧适配层抢队列：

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

## 三、安装 WireGuard 工具（两端，腾讯云镜像加速，清华源备选）

先查内核是否支持、工具是否已装，未装再装：

```bash
modinfo wireguard | head -3; which wg wg-quick
```

2026-12-27 实测：GPU 机内核 `5.15.0-91-generic`、腾讯云内核
`5.15.0-190-generic` 均自带 `wireguard.ko`，只需装用户态工具
`wireguard-tools`。安装时若弹内核升级提示，选确定、服务列表保持默认勾选
回车即可，不必当场重启。

GPU 机（root 执行；先把 Ubuntu 官方源换腾讯云镜像源再装（慢或缺包时换清华源备选））：

```bash
sed -i 's|http://archive.ubuntu.com|https://mirrors.cloud.tencent.com|g; s|http://security.ubuntu.com|https://mirrors.cloud.tencent.com|g' /etc/apt/sources.list && apt-get update && apt-get install -y wireguard-tools
```

腾讯云（ubuntu 用户，sudo 执行；同样换腾讯云镜像源（清华源备选））：

```bash
sudo sed -i 's|http://archive.ubuntu.com|https://mirrors.cloud.tencent.com|g; s|http://security.ubuntu.com|https://mirrors.cloud.tencent.com|g' /etc/apt/sources.list && sudo apt-get update && sudo apt-get install -y wireguard-tools
```

## 四、生成密钥（两端各一把，私钥不出本机）

每台机器生成自己的密钥对，私钥只留在本机 `/etc/wireguard/privatekey`，
不进 Git、不贴聊天、不发给任何人；只有公钥需要交换，写进对方配置。

GPU 机：

```bash
umask 077 && wg genkey | tee /etc/wireguard/privatekey | wg pubkey > /etc/wireguard/publickey && cat /etc/wireguard/publickey
```

腾讯云：

```bash
sudo sh -c 'umask 077; wg genkey | tee /etc/wireguard/privatekey | wg pubkey > /etc/wireguard/publickey; cat /etc/wireguard/publickey'
```

把两边输出的公钥记下来，下一步填进对方的 `wg0.conf`。

## 五、写两端 wg0.conf 并启动

### 5.1 腾讯云：防火墙放行 UDP 51820

在腾讯云控制台防火墙添加入站规则：协议 UDP、端口 51820、来源全部
IPv4（及 IPv6 如需）、策略允许，备注如 `savawork解析通道`。
2026-12-27 已实测放行后握手成功。WireGuard 只认配置里登记的公钥，
来源放宽不等于谁都能连进来。

### 5.2 腾讯云：写配置并启动（监听端）

```bash
sudo sh -c 'cat > /etc/wireguard/wg0.conf <<EOF
[Interface]
Address = 10.66.0.1/24
ListenPort = 51820
PrivateKey = $(cat /etc/wireguard/privatekey)
[Peer]
PublicKey = <GPU机公钥>
AllowedIPs = 10.66.0.2/32
EOF
chmod 600 /etc/wireguard/wg0.conf'
sudo wg-quick up wg0
```

说明：`Address` 是本机内网 IP；`ListenPort` 固定 51820 与防火墙规则一致；
`PrivateKey` 由命令从本机私钥文件读入，不手填、不外传；`[Peer]` 段登记
GPU 机公钥，`AllowedIPs = 10.66.0.2/32` 只允许对方使用这一个内网 IP。

### 5.3 GPU 机：写配置并启动（主动连接端）

```bash
cat > /etc/wireguard/wg0.conf <<EOF
[Interface]
Address = 10.66.0.2/24
PrivateKey = $(cat /etc/wireguard/privatekey)
[Peer]
PublicKey = <腾讯云公钥>
Endpoint = <腾讯云公网IP>:51820
AllowedIPs = 10.66.0.1/32
PersistentKeepalive = 25
EOF
chmod 600 /etc/wireguard/wg0.conf && wg-quick up wg0
```

说明：GPU 机不写 `ListenPort`（系统随机选源端口）；`Endpoint` 指向腾讯云
公网 IP 的 UDP 51820；`PersistentKeepalive = 25` 每 25 秒发保活包，
防止 NAT 映射过期断连，GPU 机重启或网络抖动后会自动重新握手。

### 5.4 验证连通（GPU 机执行）

```bash
ping -c 3 10.66.0.1 && wg show
```

预期：3 个包全通、0% 丢包（2026-12-27 实测约 27ms）；`wg show` 里
`latest handshake` 在几十秒内、`transfer` 有收发字节。ping 不通先查
腾讯云防火墙 UDP 51820 是否放行、两端公钥是否填反（Peer 里填的是对方的）。

开机自启（可选，两端执行）：`systemctl enable wg-quick@wg0`，
重启后内网自动恢复；不设则每次重启手动 `wg-quick up wg0`。

## 六、GPU 机：复查硬件与 libvulkan（机器重开过必须复查）

在 GPU 机执行。GPU 机此前跑过 demo、装过 `libvulkan1`，但实例重开或
重装后系统库可能不在，先查后装：

```bash
nvidia-smi
free -h; df -h /data; nproc
ldconfig -p | grep libvulkan.so.1 || echo '缺 libvulkan，需要安装'
```

预期：RTX 4090、驱动 560、内存约 114G、`/data` 有足够空间；
`ldconfig` 有输出即 Vulkan 库在。缺失时按 `run-mineru-gpu.md` 第二节装：
先停 apt 自动更新再换腾讯云镜像源（清华源备选） `apt-get update && apt-get install -y libvulkan1`。
不要装 `mineru[full]`（torch 为 CUDA 13 构建，驱动 560 用不上）。

代码同步：Mac 提交推送后，GPU 机经加速通道拉取（仅限公开代码测试机）：

```bash
cd /data/savawork && git pull --ff-only
```

## 七、两端 .env 切 WireGuard 内网地址

### 7.1 腾讯云 Redis 绑内网并重启

Redis 默认只绑回环口，GPU 机适配层经内网连 6379 前必须把内网 IP 加进
`bind`。在腾讯云执行：

```bash
sudo sed -i 's/^bind .*/bind 127.0.0.1 10.66.0.1/' /etc/redis/redis.conf && sudo systemctl restart redis-server && redis-cli -h 10.66.0.1 ping
```

预期返回 `PONG`。这样 Redis 只监听回环口与 WireGuard 内网，不开公网；
内网里只有登记过公钥的 GPU 机能到达。正式环境仍建议给 Redis 设密码，
适配层连接串相应带上。

### 7.2 腾讯云主服务 `~/savawork/server/.env`

改下面五项，其余 PARSE_*（下载有效期、重试、超时、巡检）保持现状：

```bash
# 作用：主服务调用适配层的地址（健康检查、巡检、取结果包）。适配层在 GPU 机 WireGuard 内网 10.66.0.2 的 8200；填公网地址连不进也不安全，填 127.0.0.1 是连腾讯云本机、那里没有适配层。
PARSE_SERVICE_URL=http://10.66.0.2:8200
# 作用：主服务与适配层互认的共享密钥。保持现有值不动，GPU 机适配层 SAVA_MINERU_PARSE_SERVICE_KEY 填同一个值；两端不一致内部接口一律 401，解析链路全断。
PARSE_SERVICE_KEY=<现有共享密钥，不动>
# 作用：原文件签名下载与结果回调地址前缀，拼给适配层访问用，写适配层视角地址：适配层在 GPU 机经 WireGuard 内网访问腾讯云 10.66.0.1 的 8000。填腾讯云公网 IP 虽能通，但内部接口绕公网 http 明文。
PARSE_PUBLIC_BASE_URL=http://10.66.0.1:8000
# 作用：全公司解析档位封顶，派单时告诉适配层最高可用档位。GPU 机算力足升 standard；仍填 basic 扫描件表格质量明显下降。须与适配层 SAVA_MINERU_TIER_CEILING 一致，以低的一方为准。
PARSE_TIER_CEILING=standard
# 作用：是否开启主服务侧解析巡检与摘要 worker（巡检兜底取结果、超时重试、图片/表格摘要生成），true 开 false 关。必须为 true；关掉回调丢失时没人兜底、摘要永远 pending。
PARSE_WORKER_ENABLED=true
```

可用一条 sed 批量改两个地址（腾讯云执行）：

```bash
cd ~/savawork/server && sed -i 's|^PARSE_SERVICE_URL=.*|PARSE_SERVICE_URL=http://10.66.0.2:8200|; s|^PARSE_PUBLIC_BASE_URL=.*|PARSE_PUBLIC_BASE_URL=http://10.66.0.1:8000|' .env && grep -E '^PARSE_(SERVICE_URL|PUBLIC_BASE_URL)=' .env
```

### 7.3 GPU 机适配层 `/data/savawork/mineru-service/.env`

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
# 作用：适配层访问腾讯云主服务的地址（换任务详情、回调、签名下载）。经 WireGuard 内网连腾讯云 10.66.0.1 的 8000；填腾讯云公网 IP 内部接口走公网 http 明文，填 127.0.0.1 是连 GPU 机本机、那里没有主服务。
SAVA_MINERU_MAIN_SERVICE_URL=http://10.66.0.1:8000
# 作用：适配层领任务用的 Redis 地址。经 WireGuard 内网连腾讯云 10.66.0.1 的 6379，末尾 /0 是 0 号库；填错端口连不上，填错库号领不到任务（派单队列不在那个库）。
SAVA_MINERU_REDIS_URL=redis://10.66.0.1:6379/0
# 作用：解析任务队列名，适配层从这个队列领任务。必须与主服务派单队列名逐字一致；改名或打错字任务只进不出、永远待解析。
SAVA_MINERU_PARSE_QUEUE=savawork:parse:queue
# 作用：适配层与主服务互认的共享密钥（请求头 X-Parse-Service-Key）。必须与腾讯云主服务 PARSE_SERVICE_KEY 同值，沿用现有值不要新生成；不一致内部接口一律 401，换详情、回调、巡检全失败。
SAVA_MINERU_PARSE_SERVICE_KEY=<与主服务一致的共享密钥>
# 作用：结果包下载地址前缀，拼给主服务下载用，写主服务视角地址：主服务经 WireGuard 内网从 GPU 机 10.66.0.2 的 8200 取。填 GPU 机公网地址会被主服务防 SSRF 校验拦下（主机须与 PARSE_SERVICE_URL 一致）。
SAVA_MINERU_PUBLIC_BASE_URL=http://10.66.0.2:8200
# 作用：是否开放 demo 测试页面，1 开 0 关。远程 GPU 机关闭，避免多一个可上传文件入口；填 1 不影响解析，但多一分暴露面。
SAVA_MINERU_DEMO_ENABLED=0
```

可用一条 sed 批量改三个地址（GPU 机执行）：

```bash
cd /data/savawork/mineru-service && sed -i 's|^SAVA_MINERU_MAIN_SERVICE_URL=.*|SAVA_MINERU_MAIN_SERVICE_URL=http://10.66.0.1:8000|; s|^SAVA_MINERU_REDIS_URL=.*|SAVA_MINERU_REDIS_URL=redis://10.66.0.1:6379/0|; s|^SAVA_MINERU_PUBLIC_BASE_URL=.*|SAVA_MINERU_PUBLIC_BASE_URL=http://10.66.0.2:8200|' .env && grep -E '^SAVA_MINERU_(MAIN_SERVICE_URL|REDIS_URL|PUBLIC_BASE_URL)=' .env
```

地址口径记住一条：凡是拼给对方访问的地址，写对方视角的内网 IP——
`PARSE_PUBLIC_BASE_URL` 与 `SAVA_MINERU_MAIN_SERVICE_URL` 都是腾讯云
`10.66.0.1:8000`；`PARSE_SERVICE_URL` 与 `SAVA_MINERU_PUBLIC_BASE_URL`
都是 GPU 机 `10.66.0.2:8200`（主服务还会校验结果包地址主机与
`PARSE_SERVICE_URL` 一致防 SSRF，两者同为 10.66.0.2 才对得上）。

改完 `.env` 后对应服务要重启才生效，放在第八节启动顺序里一起做。

## 八、启动顺序与健康检查

顺序：WireGuard 两端 up（第五节）→ 腾讯云 Redis 绑内网重启（7.1）→
GPU 机本体 8100 → GPU 机适配层 8200 → 腾讯云主服务重启（加载新 `.env`）。

GPU 机先只检测不启动，确认判定为 gpu：

```bash
cd /data/savawork/mineru-service
bash scripts/start-mineru.sh --check
```

预期输出要点：`运行模式：gpu`（检测到 RTX 4090 且 libvulkan 存在）、
本体档位 standard、建议页数护栏 1000 页、无低内存警告。
若判定 cpu 并提示缺 libvulkan，回第六节装库后重查，不要带病启动
（CPU 跑大文件正是这次要避开的问题）。

2026-12-28 起本体与适配层改 systemd 守护（SSH 断开杀前台进程），
安装与运维见 `docs/serve/run-gpu-systemd.md`；下面终端命令只作
参数口径对照与临时排障，日常用 `systemctl restart savawork-gpu.target`。

判定正确后启动本体（终端保持开启，只监听回环口 127.0.0.1:8100）：

```bash
bash scripts/start-mineru.sh
```

另开终端启动适配层（绑 WireGuard 内网 IP，只对内网提供服务）：

```bash
cd /data/savawork/mineru-service
.venv/bin/uvicorn app.main:app --host 10.66.0.2 --port 8200
```

注意适配层必须绑 `10.66.0.2` 而不是 `127.0.0.1`，绑回环口主服务经内网
连不进来；也不要绑 `0.0.0.0`，那会把 8200 暴露到 GPU 机公网网卡。
已知口径：适配层并发设 2，但本体启动脚本当前 `--concurrency 1`，
两个任务到本体处会排队串行解析，不报错；要真并行需回 Mac 改脚本
再同步，不要直接改 GPU 机文件。

腾讯云重启主服务加载新配置（8000 终端 Ctrl+C 后按既有命令重启，
桌面端联调仍用 `--host 0.0.0.0 --port 8000`，回环口与内网口都包含在内）：

```bash
cd ~/savawork/server && .venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000
```

健康检查逐跳验，全部通过再验资料：

```bash
# GPU 机：本体档位（/health 路径不存在，用 /v1/tiers）
curl -s http://127.0.0.1:8100/v1/tiers
# GPU 机：经内网到主服务与 Redis（证明链路 1、2 通）
curl -s http://10.66.0.1:8000/health
# 腾讯云：经内网到适配层（带共享密钥；证明链路 3 通，mineruMode 应为 gpu）
curl -s -H "X-Parse-Service-Key: <共享密钥>" http://10.66.0.2:8200/health
# 腾讯云：主服务健康（parseService 应为 ok）
curl -s http://127.0.0.1:8000/health; echo; redis-cli LLEN savawork:parse:queue
```

预期：本体返回 flash/basic/standard 三档与 `mineru-4.5.4`；
适配层 health `ok=true`、`mineruOk=true`、`mineruMode=gpu`、
`tierCeiling=standard`、`queueDepth` 为数字（证明 Redis 经内网通）、
`runningCount` 为 0；主服务 health 含 `parseService` 且 ok。
密钥不对返回 401 属预期，先核对两端 `.env` 是否同值。

## 九、验证一份资料整份重新解析

用管理员账号登录桌面端，管理 → 企业资料库：

1. 先挑之前失败的最小一份，点「操作 → 整份重新解析」确认。预期：徽标
   待解析灰 → 解析中橙（约 3 秒自动刷新）→ 已入库可引用绿，显示
   档位·页数·元素数，元素数大于 0；GPU 机本体终端有新任务日志，
   `nvidia-smi` 能看到显存占用。
2. 再验一份此前同机跑不动的：大页数那份（护栏已放宽到 1000 页，不应再报
   `PAGE_LIMIT_EXCEEDED`），以及一份三菱手册（加密误判已修复，空打开密码
   应放行解析；文件名带冒号曾被 MinerU 本体校验拒绝，适配层已把逻辑
   文件名里的冒号替换为下划线再送本体，2026-12-27 实测 14.7MB 三菱手册
   解析成功）。预期均能就绪；大文件耗时参考实测基准：494 页 basic
   约 3.5 分钟、扫描件 standard 约 4.4 分钟。
3. 看摘要徽标：有图片表格的资料显示「摘要生成中 x/y」并递增，补完消失。
   无公司指定模型时摘要生成失败或 x 不动，先在模型设置标记公司指定模型，
   这与解析链路无关、不要误判为解析失败。

2026-12-27 实测记录：82 页资料快速档 486 个元素、67 页资料基础档
757 个元素、三菱 14.7MB 手册均已入库可引用，摘要生成失败待模型就绪后
只补摘要（reprocess scope=summary）即可，不必整份重解析。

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
| `ping 10.66.0.1` 不通 | 腾讯云防火墙 UDP 51820、两端 `wg show` 握手时间 | 放行 UDP 51820；核对 Peer 公钥填的是对方的；GPU 机 `wg-quick down wg0 && wg-quick up wg0` 重连 |
| 腾讯云 curl 10.66.0.2:8200 连接拒绝 | GPU 机适配层没起、或绑错地址 | 查适配层进程与监听（须 `10.66.0.2:8200`，绑 127.0.0.1 内网连不进） |
| GPU 机 curl 10.66.0.1:8000 连接拒绝 | 腾讯云主服务没起 | 查主服务 8000 监听（须 `--host 0.0.0.0`，绑回环口内网连不进） |
| 适配层 health 里 queueDepth 报错/队列不消费 | Redis 没绑内网、或 `SAVA_MINERU_WORKER_ENABLED` 未开 | 腾讯云 `redis-cli -h 10.66.0.1 ping`；核对 `.env` 队列名与开关后重启适配层 |
| health 返回 401 | 两端共享密钥不一致 | 核对主服务 `PARSE_SERVICE_KEY` 与适配层 `SAVA_MINERU_PARSE_SERVICE_KEY` 同值，改后重启对应服务 |
| 任务报 `DOWNLOAD_FAILED` | `PARSE_PUBLIC_BASE_URL` 填错（常见误填腾讯云公网 IP） | 改回 `http://10.66.0.1:8000` 并重启主服务，再整份重新解析 |
| 回推报结果包地址不合法 | `SAVA_MINERU_PUBLIC_BASE_URL` 与 `PARSE_SERVICE_URL` 主机不一致 | 两者都应为 `10.66.0.2`（端口 8200），改后重启适配层 |
| 任务报文件名校验错误（冒号等） | 适配层版本旧、未含冒号修复 | Mac 提交后 GPU 机 `git pull` 重启适配层；逻辑文件名冒号会被替换为下划线 |
| 仍报 `PAGE_LIMIT_EXCEEDED` | GPU 机 `.env` 护栏没改或适配层没重启 | 确认 `SAVA_MINERU_MAX_MODEL_PAGES=1000`、`SAVA_MINERU_TIER_CEILING=standard` 后重启适配层 |
| `--check` 判定 cpu | 缺 libvulkan 或驱动异常 | 回第六节装 `libvulkan1`、`nvidia-smi` 复查，不要 CPU 带病跑大文件 |
| 解析中途内网断开 | 网络抖动、GPU 机重启 | WireGuard 靠保活自动重握手；任务靠重试与巡检回收，恢复后观察徽标，必要时整份重新解析；重启后记得两端 `wg-quick up wg0`（或设开机自启） |
| uv sync 极慢或缺包 | 镜像问题 | 换腾讯云镜像重试（`UV_INDEX_URL=https://mirrors.cloud.tencent.com/pypi/simple`；仍慢或缺包再换清华源备选 `https://pypi.tuna.tsinghua.edu.cn/simple`），不要降 MinerU 版本凑包 |

## 十一、回滚与收尾

回滚到同机解析：腾讯云主服务 `.env` 把 `PARSE_SERVICE_URL` 改回
`http://127.0.0.1:8200`、`PARSE_PUBLIC_BASE_URL` 改回
`http://127.0.0.1:8000`、`PARSE_TIER_CEILING` 改回 basic，Redis `bind`
改回只绑回环口并重启，腾讯云按 `run-parse-integration.md` 重新启动本体
与适配层，重启主服务。任务协议不变、无数据迁移；同机小内存护栏与 OOM
风险随之回来，只作临时回滚。WireGuard 配置可留着不用，不影响回滚。

历史方案简述：原 SSH 隧道方案（腾讯云向 GPU 机建一条 SSH 连接，
`-L 8200`、`-R 18000`、`-R 16379` 三转发，两端全连回环口）2026-12-27
实测数据面不稳定已弃用；仅在 WireGuard 不可用且急需临时验证时考虑，
且三转发合一条必有一向超时、单转发相对可用，不要再花时间调算法参数。

收尾清单：

- GPU 机释放前确认资料已 ready、结果包已回主服务（元素落库），
  不要把唯一副本留在租用机上；释放后腾讯云防火墙 UDP 51820 规则、
  两端 WireGuard 配置与腾讯云上旧隧道密钥 `~/.ssh/savawork_gpu_tunnel`
  一并清理。
- 联调完成后轮换共享密钥：两端 `.env` 同步改新值并重启，
  旧值即失效（密钥曾在开发期多处使用，正式化前必须轮换）。
- 主服务 8000 安全组收紧到自己 IP、正式环境上 https，
  与 WireGuard 内网加密是两件事，都要做。
- GPU 机不用时可关机省费：解析结果已落主服务后，检索不依赖 GPU 机
  （在线模型时）；有新文件再开机，依次起 WireGuard、本体、适配层即可。
  私有化大模型常开是另一回事，见 `mineru-interaction.md`。

## 回报清单

部署后把以下结果发回：`--check` 判定输出、两端 health 输出、
WireGuard ping 与 `wg show` 结果、验证资料的徽标变化与耗时、
上面 SQL 核对输出、失败资料的 failureCode。报错保留完整日志，
不要改服务器文件，回 Mac 修正再同步。
