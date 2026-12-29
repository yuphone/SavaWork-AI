# GPU 机迁移与备份计划（muliao 停服）

## 一、停服时间线（平台公告，2026-12-28 收到）

- 2026-12-28 起：停止新用户注册。
- 2026-12-31 起：停止新开虚拟机。现有机器关机后能否再开不确定，迁移完成前不要关机。
- 2027-01-09 起：停止微信充值。余额须提前充够到迁移完成，迁移后剩余余额在 2027-01-25 18:00 前申请结算。
- 2027-01-25 18:00：全部服务停止，平台数据不保留、无法恢复。迁移与验证必须在此之前完成，建议 2027-01-15 前完成切换，留一周回退期。

## 二、GPU 机上有什么、怎么处理

| 内容 | 位置 | 处理 |
|---|---|---|
| 项目代码 | `/data/savawork` | GitHub 已有，新机 git pull；先确认 GPU 机无未提交改动 |
| 三模型权重（LLM/Embedding/Reranker） | `/data/models/` | ModelScope 可重新下载，不必搬；记录确切模型名与版本 |
| ASR 权重与服务 | GPU 机 8330 | 确认权重来源与启动方式，能重下则重下 |
| vLLM 环境 | `/data/vllm/` | `requirements-lock.txt` 在机上，须先备份回 Mac 并提交 Git |
| MinerU 本体与模型 | `/data/savawork/mineru-service` 及模型目录 | 代码走 Git，模型 ModelScope 重下 |
| Milvus 数据 | `/data/milvus`（Docker 卷） | 向量可由 MySQL 元素表重建；仍建议整目录备份一份到 Mac 作保险 |
| Neo4j 数据 | GPU 机 Docker | 图数据可由元素重抽；确认数据目录后决定备份或重建 |
| WireGuard 配置与密钥 | `/etc/wireguard/` | 私钥只在 GPU 机：新机重新生成密钥对，腾讯云端换公钥，不搬私钥 |
| 模型服务密钥 | `/etc/savawork/models.env` | 迁移时顺便轮换新 Key，同步三模型服务与桌面端企业模型登记 |
| systemd 单元 | 仓库 `deploy/gpu-systemd/` | 已在 Git，新机跑安装脚本 |
| 适配层 .env | `mineru-service/.env` | 记录配置项清单（不记密钥值），新机重填并轮换共享密钥 |

腾讯云主服务与 MySQL/Redis 不受影响，只需在切换时改 WireGuard 对端公钥与地址（保持内网 10.66.0.2 不变则主服务 .env 不用改）。

## 三、新 GPU 机硬性条件（选型先看这条，再看价格）

当前架构依赖真虚拟机能力，容器型 GPU 平台多数不满足：

1. root 权限真虚拟机或裸金属，能跑 systemd（五服务守护）。
2. 内核支持 WireGuard 模块，能主动连腾讯云 UDP 51820（或有公网 IP 可被连）。
3. 能装 Docker（Milvus/Neo4j）。
4. RTX 4090 24G 或同级，驱动支持 CUDA 12.6（vLLM 锁定 cu126 版）。
5. 内存至少 64G、数据盘至少 100G（权重、Milvus、MinerU 模型与解析临时文件）。
6. Ubuntu 22.04，与现有部署文档一致。
7. 与腾讯云之间网络延迟低、带宽够（解析文件与向量往返）。

只提供 SSH 入口的容器平台（无 systemd、无内核模块、无公网入站）不能直接平移，除非改架构，不优先考虑。

## 四、迁移步骤

1. 盘点：GPU 机执行第五节命令，输出发回核对；备份 `requirements-lock.txt` 等只在机上的文件回 Mac 提交。
2. 选型租机：按第三节条件选新机，先短租验证 systemd、WireGuard、Docker、驱动四项。
3. 新机部署：按既有文档顺序——WireGuard、模型三服务、MinerU 本体与适配层、Milvus、systemd 守护；权重 ModelScope 重下，密钥全部轮换新值。
4. 数据：Milvus 向量重建（或恢复备份），Neo4j 重抽或恢复；核对元素数与向量数一致。
5. 切换：腾讯云 WireGuard 对端换新机公钥与地址，健康检查五服务全 ok，桌面端实测聊天引用问答、解析一份文件、语音转写。
6. 回退期：旧机保持开机到验证通过后至少数天；确认无误再停旧机，2027-01-25 前处理余额结算与发票。

## 五、盘点命令（GPU 机执行，输出发回）

```bash
# 磁盘与大目录占用：确认要备份/重下的体量
# （加速通道不涉及，本组只读盘点）
df -h /data
du -sh /data/* 2>/dev/null | sort -h
du -sh /data/models/* 2>/dev/null
# 代码是否有未提交改动：有则先处理再迁移
cd /data/savawork && git status --short && git log --oneline -3
# Docker 容器与卷：Milvus/Neo4j 数据位置
docker ps -a
docker volume ls
# systemd 五服务状态基线
systemctl is-active savawork-llm savawork-embedding savawork-reranker savawork-mineru savawork-mineru-adapter
# 显存与驱动基线
nvidia-smi
# 只在机上的锁定文件是否存在（存在则备份回 Mac）
ls -l /data/vllm/requirements-lock.txt
```

## 六、风险与注意

- 2026-12-31 后不要关旧机：停新开虚拟机后关机可能开不回来。
- 余额与充值：2027-01-09 停微信充值，提前充够；欠费停机同样可能开不回来。
- 迁移是轮换密钥的好时机：模型 Key、适配层共享密钥、MinIO 密码一并换新，不把旧密钥搬到新机。
- 新机先验证四项硬条件再下长租，避免租了容器机发现跑不了 systemd/WireGuard。
