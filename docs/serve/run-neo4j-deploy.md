# Neo4j 部署执行说明（GPU 机）

图谱八项拍板全 A：Neo4j 放 GPU 机 Docker 单独服务，锁 `neo4j:5.26.35-community`，Bolt 7687 只绑 WireGuard 内网 10.66.0.2，控制台 7474 不映射。驱动已锁 `neo4j==6.4.1`。

## 一、GPU 机建目录与 compose

在 GPU 机执行（密码改成自设强密码，不贴聊天、不进 Git）：

```bash
mkdir -p /data/neo4j/{data,logs,import,plugins}
chmod -R 777 /data/neo4j
cat > /data/neo4j/docker-compose.yml <<'YAML'
services:
  neo4j:
    image: neo4j:5.26.35-community
    container_name: savawork-neo4j
    restart: unless-stopped
    ports:
      # 只绑 WireGuard 内网，公网不可达
      - "10.66.0.2:7687:7687"
    environment:
      # 首次启动账号密码，改成自设强密码
      NEO4J_AUTH: neo4j/改成自设强密码
      # 堆与页缓存初值各 2G
      NEO4J_server_memory_heap_initial__size: 2G
      NEO4J_server_memory_heap_max__size: 2G
      NEO4J_server_memory_pagecache_size: 2G
    volumes:
      - /data/neo4j/data:/data
      - /data/neo4j/logs:/logs
      - /data/neo4j/import:/var/lib/neo4j/import
      - /data/neo4j/plugins:/plugins
YAML
cd /data/neo4j && docker compose up -d
docker logs -f savawork-neo4j
```

看到 `Started.` 后 Ctrl+C 退日志。镜像拉取走已配 daocloud 加速；拉不到先查 `/etc/docker/daemon.json` 直引号与加速地址（Milvus 踩坑同口径）。

## 二、腾讯云执行 008 并配 .env

腾讯云执行（先备份）：

```bash
cd ~/savawork && git pull
mysqldump -u savawork -p --no-tablespaces savawork > ~/savawork-before-008.sql
mysql -u savawork -p savawork < docs/sql/008_graph.sql
mysql -u savawork -p savawork -e "SELECT graph_status, COUNT(*) FROM documents WHERE deleted_at IS NULL GROUP BY graph_status; SELECT graph_status, COUNT(*) FROM document_elements WHERE deleted_at IS NULL GROUP BY graph_status;"
```

腾讯云 `~/savawork/server/.env` 改三行（密码与 GPU 机一致）：

```bash
NEO4J_URI=bolt://10.66.0.2:7687
NEO4J_USER=neo4j
NEO4J_PASSWORD=改成自设强密码
GRAPH_ENABLED=true
```

## 三、重启主服务验证

腾讯云重启主服务后健康检查应含 `"neo4j":"ok"`；日志出现「图谱抽取 worker 已启动」，存量元素 graph_status 逐步 pending→done（相邻合并加 4 路并发抽取，日志每批记元素数/跳过短元素/合并块/并发与 done/failed/skipped，期间双路照常；聊天变慢在腾讯云 `server/.env` 调小 `GRAPH_EXTRACT_CONCURRENCY` 后重启）。

验证清单：跨文档多跳题带引用答对；别名提问能链接；只授权一份资料问不到另一份关系；删资料图路问不到、恢复重抽、物理删无残留；停 Neo4j 回答明示图关系召回未生效。

## 四、故障对照

| 现象 | 处理 |
| --- | --- |
| 容器反复重启 permission denied | `chmod -R 777 /data/neo4j` 后重起 |
| 主服务 neo4j unavailable | 查 WireGuard ping 10.66.0.2、7687 监听、.env 密码一致 |
| 抽取一直 pending | 看主服务日志「图抽取跳过」原因：无公司指定对话模型 / Neo4j 不可达 uri / GRAPH_ENABLED 未启用；uri 应为 bolt://10.66.0.2:7687 不是 127.0.0.1，密码含 # 须加引号写 .env |
| 回答明示图路未生效 | Neo4j 不可达透明降级，按上行排查 |

停服不要删 `/data/neo4j` 数据目录；图谱可由 MySQL 全量重抽重建，不丢原始资料。Community 版 GPLv3，正式分发前逐条核对许可证义务。

## 五、失败分类与重试（014）

存量抽取出现较多 `failed` 时，先在腾讯云查失败分类分布再决定处理，不要直接全量重置重抽：

```bash
cd ~/savawork && git pull
mysqldump -u savawork -p --no-tablespaces savawork > ~/savawork-before-014.sql
mysql -u savawork -p savawork < docs/sql/014_graph_retry.sql
mysql -u savawork -p savawork -e "SELECT graph_error_code, graph_attempt_count, COUNT(*) FROM document_elements WHERE graph_status='failed' AND deleted_at IS NULL GROUP BY graph_error_code, graph_attempt_count;"
mysql -u savawork -p savawork -e "SELECT LEFT(graph_error, 80) AS err, COUNT(*) AS n FROM document_elements WHERE graph_status='failed' AND deleted_at IS NULL GROUP BY err ORDER BY n DESC LIMIT 20;"
```

重启主服务后存量 `failed` 按新口径自动退避重试：合并块逐次减半、最多尝试 3 次（`GRAPH_EXTRACT_MAX_ATTEMPTS`）、退避基数 300 秒（`GRAPH_EXTRACT_RETRY_BACKOFF_SECONDS`），达到上限停在 `failed` 不再无限重试；日志每批记 `failureCodes` 分类计数。分类处理：`OUTPUT_PARSE`/`MODEL_TIMEOUT` 等缩小块自动重试；`MODEL_AUTH` 查模型 Key 与登记；`MODEL_UNAVAILABLE` 查 GPU 机 LLM 8300 是否在跑；`GRAPH_WRITE` 查 Neo4j。修复配置后要重抽已封顶元素，管理员手动重置：`UPDATE document_elements SET graph_attempt_count=0, graph_next_retry_at=NULL WHERE graph_status='failed' AND deleted_at IS NULL;` 后等 worker 领取。
