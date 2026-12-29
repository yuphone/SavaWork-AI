# 全部服务启动说明（腾讯云 + GPU 机）

两台机器关机或重启后，按本文顺序把全部服务启动起来。先 GPU 机、
后腾讯云：主服务启动时会巡检解析服务与模型，先起 GPU 侧再起主服务，
健康检查一次到位。

## 一、GPU 机（muliao，SSH 登录后执行）

开机后 WireGuard 与六个 systemd 服务已设开机自启，理论上自动起来；
下面逐条确认并补启没起来的，重复执行无害。

```bash
systemctl start wg-quick@wg0          # WireGuard 内网隧道（10.66.0.2），模型与适配层绑它，先起
ip addr show wg0                      # 确认 10.66.0.2 在，ping 不通先查这里
systemctl start savawork-gpu.target   # 服务组：大模型8300+向量8310+重排序8320+MinerU本体8100+适配层8200
systemctl start savawork-asr          # 语音识别 8330（独立单元，不在服务组内）
cd /data/milvus && docker compose up -d   # 向量库 Milvus 三容器（etcd+MinIO+Milvus，19530）
cd /data/neo4j && docker compose up -d    # 图数据库 Neo4j（7687）
docker ps                             # 确认四个容器 Up，Milvus 三容器 healthy
systemctl status savawork-llm savawork-embedding savawork-reranker savawork-mineru savawork-mineru-adapter savawork-asr --no-pager   # 六服务应全 active，模型加载需数分钟
curl -s http://127.0.0.1:8100/v1/tiers   # MinerU 本体档位，应含 standard
nvidia-smi                            # 看显存占用，六服务全起约 19-20GiB
```

三模型健康检查带 Key 查 `/v1/models`，命令见
`docs/serve/run-gpu-systemd.md` 第四节。

## 二、腾讯云（SSH 登录后执行）

```bash
systemctl start wg-quick@wg0     # WireGuard 内网隧道（10.66.0.1），与 GPU 机互通
ping -c 3 10.66.0.2              # 确认 GPU 机内网通，约 27ms
systemctl start mysql            # 业务数据库 MySQL 8.0（若已在跑会提示无变化）
systemctl start redis-server     # 队列与缓存 Redis（解析任务队列走它）
cd ~/savawork/server && uv run uvicorn app.main:app --host 0.0.0.0 --port 8000   # 主服务，前台运行，这个窗口不要关
```

主服务窗口看到启动完成、解析巡检与摘要 worker 启动后，另开窗口验：

```bash
curl -s http://127.0.0.1:8000/health   # 应 status/mysql/redis/parseService 全 ok
```

## 三、桌面端验证

打开桌面端登录，发一句普通聊天（验大模型）、问一句企业资料
（验向量+重排序+引用）、传一份小文件到资料库（验解析）、
按住语音说一句（验语音识别）。四样都通即全部服务正常。

## 四、常见情况

| 现象 | 处理 |
| --- | --- |
| ping 10.66.0.2 不通 | 两端 `systemctl restart wg-quick@wg0`，GPU 机先起 |
| 模型 curl 无返回 | 加载中，等几分钟看 `journalctl -u savawork-llm -n 50` |
| 主服务 health 里 parseService 不 ok | GPU 侧适配层没起，查 `systemctl status savawork-mineru-adapter` |
| docker compose 报网络或端口 | 先确认 wg0 已起，容器只绑 10.66.0.2，隧道不在绑不上 |
| 主服务 8000 被占 | 旧主服务窗口还在，关掉旧窗口或确认进程后再起 |
