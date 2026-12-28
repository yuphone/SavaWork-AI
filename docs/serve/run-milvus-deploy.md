# Milvus 部署执行说明（GPU 机单独服务）

在 muliao GPU 机上以单独服务部署 Milvus Standalone，作为知识库检索的向量索引。腾讯云主服务经 WireGuard 内网连接它。拍板口径见 `docs/serve/retrieval-plan.md` 第十二节第 1 项：Milvus 单独服务、放 GPU 服务器。

## 一、形态与版本锁定

| 项 | 值 | 说明 |
| --- | --- | --- |
| Milvus 本体 | `milvusdb/milvus:v3.0.8` | 精确锁定，不用 latest；升级先在测试环境真实样本回归 |
| etcd | `quay.io/coreos/etcd:v3.5.25` | Milvus 元数据存储，官方 compose 配套版本 |
| MinIO | `milvusdb/minio:RELEASE.2024-12-18T13-15-44Z` | Milvus 数据文件对象存储，官方 compose 配套版本 |
| 主服务 SDK | `pymilvus==3.0.7` | 已在服务端依赖锁定，与本体同为 3.0 线 |
| 部署方式 | Docker Compose 三容器 | Standalone 官方形态；这是全项目唯一用 Docker 的服务，主服务与解析服务仍不用 Docker |
| 监听地址 | `10.66.0.2:19530`（gRPC/REST）、`10.66.0.2:9091`（健康检查与 WebUI） | 只绑 WireGuard 内网，绝不绑公网；etcd 与 MinIO 端口不映射到宿主机，只在 compose 内网互通 |
| 数据目录 | `/data/milvus/` 下 etcd、minio、milvus 三个子目录 | 放数据盘，容器删了数据还在；MySQL 仍是唯一事实来源，Milvus 索引可由元素表重建 |
| 资源要求 | 内存至少 8G | GPU 机 114G 内存足够；腾讯云 1.9Gi 装不下，所以放 GPU 机 |

注意：GPU 机是按时计费的测试机，关机或释放前 Milvus 数据会随机器消失。索引可重建，重新开机后按本文重装、主服务自动补齐向量化即可，不丢资料原件与元素（都在腾讯云 MySQL 与文件存储）。

## 二、安装 Docker（带加速通道）

先检查是否已装、版本是否可用，已装且 `docker compose version` 正常就跳过本节：

```bash
docker --version            # Docker 引擎版本
docker compose version      # Compose 插件版本，须为 v2.x
```

未装时在 GPU 机执行（Ubuntu 22.04，root 用户；apt 走腾讯云镜像源（清华源备选））：

```bash
# 1. 更新包索引并装基础依赖（ca-certificates 校验证书、curl 下载、gnupg 处理签名密钥）
apt-get update
apt-get install -y ca-certificates curl gnupg

# 2. 建 apt 密钥目录，从腾讯云镜像站下载 Docker 官方签名密钥（清华源备选）
install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://mirrors.cloud.tencent.com/docker-ce/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
chmod a+r /etc/apt/keyrings/docker.asc

# 3. 写入 Docker 软件源（腾讯云镜像，清华源备选；代号自动取 jammy，架构自动取 amd64）
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://mirrors.cloud.tencent.com/docker-ce/linux/ubuntu $(. /etc/os-release && echo "$UBUNTU_CODENAME") stable" > /etc/apt/sources.list.d/docker.list

# 4. 装 Docker 引擎、命令行、containerd 与 Compose 插件
apt-get update
apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
```

配置镜像加速与数据目录（`/etc/docker/daemon.json`，JSON 不能写注释，逐项说明在命令后）：

```bash
mkdir -p /etc/docker /data/docker
cat > /etc/docker/daemon.json <<'EOF'
{
  "registry-mirrors": ["https://docker.m.daocloud.io"],
  "data-root": "/data/docker",
  "log-driver": "json-file",
  "log-opts": { "max-size": "50m", "max-file": "3" }
}
EOF
systemctl enable --now docker   # 开机自启并立即启动
docker info | grep -A2 "Registry Mirrors"   # 必须能看到加速地址；无输出说明配置没生效，先别拉镜像
```

实测坑（2026-12-28）：从聊天或文档复制命令时，引号可能被替换成中文弯引号，daemon.json 写进去的是弯引号，Docker 读不进去、镜像加速不生效，拉 milvusdb 镜像直连 Docker Hub 超时。写入后先 `cat /etc/docker/daemon.json` 检查全部为英文直引号，再用上面的 grep 确认 `Registry Mirrors` 有输出；不对就按本节命令整段重写文件并 `systemctl restart docker`。

- `registry-mirrors`：Docker Hub 镜像加速，拉 milvusdb 镜像走国内缓存。加速地址可能失效，失效时换一个可用的并重启 Docker。注意 etcd 镜像在 quay.io，不走此加速，拉取慢时见第七节故障对照。
- `data-root`：镜像与容器数据放 `/data/docker`，不占系统盘。
- `log-opts`：容器日志单文件上限 50MB、保留 3 个，防日志打满磁盘。

若 `/etc/docker/daemon.json` 已存在，先备份再合并，不要直接覆盖掉已有配置。改完 daemon.json 必须重启 Docker 才生效，重启会中断正在运行的容器。

## 三、compose 文件

在 GPU 机建目录并写入 compose 文件。MinIO 账号密码自设一组强密码，minio 与 standalone 两处填同一个值；密码不贴聊天、不进 Git。

```bash
mkdir -p /data/milvus/etcd /data/milvus/minio /data/milvus/milvus
chmod -R 777 /data/milvus   # 必须执行：容器内进程非 root，目录权限不放开 standalone 建子目录报 permission denied 并反复重启（2026-12-28 实测）
cat > /data/milvus/docker-compose.yml <<'EOF'
# SavaWork Milvus Standalone：etcd 存元数据、MinIO 存数据文件、standalone 是向量数据库本体
services:
  etcd:
    container_name: milvus-etcd              # 容器名固定，方便看日志
    image: quay.io/coreos/etcd:v3.5.25       # 精确锁定版本
    environment:
      ETCD_AUTO_COMPACTION_MODE: revision    # 按版本数自动压缩历史，防元数据无限涨
      ETCD_AUTO_COMPACTION_RETENTION: "1000" # 保留最近 1000 个版本
      ETCD_QUOTA_BACKEND_BYTES: "4294967296" # 元数据配额 4GB，超限拒绝写入防爆盘
      ETCD_SNAPSHOT_COUNT: "50000"           # 每 50000 次写入做一次快照
    volumes:
      - /data/milvus/etcd:/etcd              # 元数据落数据盘
    command: etcd -advertise-client-urls=http://etcd:2379 -listen-client-urls=http://0.0.0.0:2379 --data-dir /etcd
    # 不映射端口：只在 compose 内网供 standalone 访问
    restart: unless-stopped                  # 机器重启后自动拉起，手动停则保持停
    healthcheck:
      test: ["CMD", "etcdctl", "endpoint", "health"]  # etcd 自带健康检查命令
      interval: 30s                          # 每 30 秒查一次
      timeout: 20s                           # 单次超时 20 秒
      retries: 3                             # 连败 3 次标记不健康

  minio:
    container_name: milvus-minio
    image: milvusdb/minio:RELEASE.2024-12-18T13-15-44Z  # 精确锁定版本
    environment:
      MINIO_ACCESS_KEY: milvusadmin          # MinIO 账号，自设；与 standalone 处一致
      MINIO_SECRET_KEY: 改成自设强密码        # MinIO 密码，自设强密码；与 standalone 处一致
    volumes:
      - /data/milvus/minio:/minio_data       # 数据文件落数据盘
    command: minio server /minio_data --console-address ":9001"
    # 不映射 9000/9001 端口：只在 compose 内网供 standalone 访问，控制台不对外
    restart: unless-stopped
    healthcheck:
      test: ["CMD", "curl", "-f", "http://localhost:9000/minio/health/live"]  # MinIO 存活检查
      interval: 30s
      timeout: 20s
      retries: 3

  standalone:
    container_name: milvus-standalone
    image: milvusdb/milvus:v3.0.8            # 精确锁定版本
    command: ["milvus", "run", "standalone"] # 单机模式启动
    security_opt:
      - seccomp:unconfined                   # 官方要求：放宽 seccomp，否则部分系统调用被拦
    environment:
      ETCD_ENDPOINTS: etcd:2379              # 元数据服务地址（compose 内网服务名）
      MINIO_ADDRESS: minio:9000              # 对象存储地址（compose 内网服务名）
      MINIO_ACCESS_KEY_ID: milvusadmin       # 与 minio 的 MINIO_ACCESS_KEY 一致
      MINIO_SECRET_ACCESS_KEY: 改成自设强密码 # 与 minio 的 MINIO_SECRET_KEY 一致
    volumes:
      - /data/milvus/milvus:/var/lib/milvus  # 本体本地数据落数据盘
    ports:
      - "10.66.0.2:19530:19530"              # 只绑 WireGuard 内网：gRPC/REST 接口，主服务经此连接
      - "10.66.0.2:9091:9091"                # 只绑 WireGuard 内网：健康检查与 WebUI
    depends_on:
      - etcd                                 # 先起 etcd
      - minio                                # 先起 MinIO
    restart: unless-stopped
    healthcheck:
      test: ["CMD", "curl", "-f", "http://localhost:9091/healthz"]  # 本体健康检查，返回 OK
      interval: 30s
      timeout: 20s
      retries: 3
EOF
```

两处密码改完后检查文件里没有残留占位文字：

```bash
grep -n "改成自设强密码" /data/milvus/docker-compose.yml   # 无输出才算改完
```

## 四、启动与健康检查

```bash
cd /data/milvus
docker compose up -d        # 后台启动三容器，首次会拉镜像，耐心等
docker compose ps           # 三容器都应为 Up 且 (healthy)，首次启动约 1～3 分钟
curl -s http://10.66.0.2:9091/healthz   # 返回 OK 表示本体就绪
```

看日志排障：

```bash
docker compose logs -f standalone   # 本体日志，Ctrl+C 退出查看（不影响容器运行）
docker stats --no-stream            # 三容器内存占用快照
```

停止与重启（数据保留在 /data/milvus，不丢）：

```bash
cd /data/milvus && docker compose down    # 停容器，不删数据；切勿加 -v
cd /data/milvus && docker compose up -d   # 重新启动
```

## 五、腾讯云连通验证

在腾讯云上验证经 WireGuard 能连到 Milvus（主服务将来就从这里连）：

```bash
curl -s http://10.66.0.2:9091/healthz   # 应返回 OK
curl -s -X POST http://10.66.0.2:19530/v2/vectordb/collections/list -H "Content-Type: application/json" -d '{}'
# 应返回 {"code":0,...} 形式的 JSON，新装时集合列表为空
```

两条都通，说明 WireGuard、端口绑定、Milvus 本体全链路正常。主服务侧连接地址配置在检索接入代码阶段写入 `.env`，形如 `MILVUS_URI=http://10.66.0.2:19530`，变量名以实现说明与代码为准，本文不预设。

## 六、安全口径

- 19530 与 9091 只绑 WireGuard 内网 `10.66.0.2`，公网扫不到；GPU 机安全组不要放行这两个端口。
- etcd、MinIO 端口不映射宿主机，MinIO 控制台不对任何人开放。
- MinIO 密码自设强密码，不用默认 minioadmin/minioadmin，不贴聊天、不进 Git。
- Milvus 本期未启用账号鉴权，靠内网隔离；正式生产部署时启用鉴权并给主服务单独账号，记入检索接入后续待办。
- WireGuard 未通时 Milvus 对主服务不可达，问答应按检索不可用明示，不偷偷降级为无依据回答。

## 七、故障对照

| 现象 | 原因与处理 |
| --- | --- |
| `docker compose up` 拉 etcd 镜像超时 | etcd 在 quay.io，不走 Docker Hub 加速。重试几次；仍不行换时段或给 Docker 配代理，不要改镜像版本绕过 |
| 拉 milvusdb 镜像直连 Docker Hub 超时（`dial tcp ... registry-1.docker.io ... i/o timeout`） | 镜像加速没生效，多半是 daemon.json 里混入中文弯引号。`cat /etc/docker/daemon.json` 检查引号，整段重写为英文直引号，`systemctl restart docker` 后 `docker info \| grep -i -A3 mirror` 必须看到加速地址，再重新 `docker compose up -d`（2026-12-28 实测） |
| standalone 反复重启，日志 `failed to mkdir ... permission denied` | 数据目录权限没放开。执行 `chmod -R 777 /data/milvus` 后 `docker compose up -d`，等约 1 分钟 healthz 返回 OK（2026-12-28 实测） |
| standalone 反复重启，日志报连不上 etcd/minio | 先 `docker compose ps` 看 etcd、minio 是否 healthy；再看两处 MinIO 密码是否一致 |
| healthz 长时间不返回 OK | 首次启动需 1～3 分钟；超过看 `docker compose logs standalone` 尾部报错，常见为内存不足或数据目录不可写 |
| 腾讯云 curl 超时，GPU 机本地正常 | 查 WireGuard：两端 `wg show` 握手时间、腾讯云 ping 10.66.0.2；再确认 compose 端口绑定写的是 10.66.0.2 而非 127.0.0.1 |
| 端口被占用 | `ss -tlnp \| grep -E '19530\|9091'` 看占用进程，确认不是旧 Milvus 容器残留 |
| 容器 healthy 但主服务连不上 | 核对主服务 `.env` 地址是否为 `http://10.66.0.2:19530`，以及主服务是否重启加载了新配置 |
| 磁盘涨得快 | `du -sh /data/milvus/* /data/docker` 看哪块涨；索引可重建，确认后可停服务清数据目录重装，资料原件不在这里 |
