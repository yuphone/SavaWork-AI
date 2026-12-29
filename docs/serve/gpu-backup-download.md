# GPU 机必要内容备份下载到本地（muliao 停服）

先备份小而关键的配置与锁定文件（几分钟），大体量数据（Milvus/Neo4j）看盘点大小再决定。备份包含密钥，只放本地 Mac，不要提交 Git、不要发聊天。

## 第一步：GPU 机盘点并打包（SSH 登录 GPU 机执行）

```bash
# 看大目录体量：决定 Milvus/Neo4j 要不要整包下载（权重可重下不搬）
df -h /data
du -sh /data/* 2>/dev/null | sort -h
# 确认关键文件都在：缺哪个把输出发回核对，不要自己猜路径
ls -l /data/vllm/requirements-lock.txt /etc/savawork/models.env /etc/wireguard/wg0.conf
ls -l /etc/systemd/system/savawork*.service /etc/systemd/system/savawork-gpu.target
ls -la /data/savawork/mineru-service/.env
find /data -maxdepth 3 -name "docker-compose*.yml" -o -maxdepth 3 -name "compose*.yml" 2>/dev/null
# 代码是否有未提交改动：有则先处理，备份包不含代码
cd /data/savawork && git status --short
```

```bash
# 打包关键配置：vLLM 锁定、模型密钥、WireGuard 配置、systemd 单元、适配层 .env
# --ignore-failed-read：个别文件不存在不中断打包，事后对照清单核对
tar --ignore-failed-read -czf /data/savawork-gpu-config-backup-20261228.tar.gz \
  /data/vllm/requirements-lock.txt \
  /etc/savawork/models.env \
  /etc/wireguard/wg0.conf \
  /etc/systemd/system/savawork-llm.service \
  /etc/systemd/system/savawork-embedding.service \
  /etc/systemd/system/savawork-reranker.service \
  /etc/systemd/system/savawork-mineru.service \
  /etc/systemd/system/savawork-mineru-adapter.service \
  /etc/systemd/system/savawork-gpu.target \
  /data/savawork/mineru-service/.env
# 看包大小与校验值：校验值记下来，下载后在 Mac 对照
ls -lh /data/savawork-gpu-config-backup-20261228.tar.gz
sha256sum /data/savawork-gpu-config-backup-20261228.tar.gz
# 列包内容核对齐全：应含上面每个文件
tar -tzf /data/savawork-gpu-config-backup-20261228.tar.gz
```

## 第二步：Mac 下载并校验（Mac 终端执行）

```bash
# 建本地备份目录：放在项目仓库外，避免误提交含密钥的备份包
mkdir -p ~/SavaWork-backup-20261228
# 下载备份包：SSH 端口与地址是当前 GPU 机，停服迁移后失效
scp -P 15173 root@140.210.92.250:/data/savawork-gpu-config-backup-20261228.tar.gz ~/SavaWork-backup-20261228/
# 校验完整性：输出须与 GPU 机 sha256sum 一致
shasum -a 256 ~/SavaWork-backup-20261228/savawork-gpu-config-backup-20261228.tar.gz
ls -lh ~/SavaWork-backup-20261228/
```

## 第三步：大体量数据（看第一步 du 输出再定）

- 模型权重 `/data/models/`：ModelScope 重下，不下载。
- Milvus `/data/milvus`：向量可由 MySQL 元素表重建；体量不大（几 GB 内）建议整包下载作保险。打包前停 Milvus 容器保证一致，打包后立刻启动，期间知识检索暂停、聊天普通问答不受影响。
- Neo4j 数据：图可重抽；同理看体量决定。

```bash
# GPU 机：停 Milvus 三容器后打包数据目录，再立刻启动
# compose 文件路径以第一步 find 输出为准，下面按 /data/milvus 写
cd /data/milvus && docker compose stop
tar -czf /data/savawork-milvus-backup-20261228.tar.gz -C /data milvus
cd /data/milvus && docker compose start
ls -lh /data/savawork-milvus-backup-20261228.tar.gz
sha256sum /data/savawork-milvus-backup-20261228.tar.gz
```

```bash
# Mac：下载 Milvus 备份并校验（同第二步口径）
scp -P 15173 root@140.210.92.250:/data/savawork-milvus-backup-20261228.tar.gz ~/SavaWork-backup-20261228/
shasum -a 256 ~/SavaWork-backup-20261228/savawork-milvus-backup-20261228.tar.gz
```

## 注意

- 备份包含模型密钥、WireGuard 私钥、适配层共享密钥：只存本地，不进 Git、不发聊天；迁移时这些密钥全部轮换新值，备份只作配置结构参考与应急恢复。
- 下载校验不一致就重下，不要用损坏包。
- 旧机迁移完成前不要关机（2026-12-31 后停新开虚拟机）。
