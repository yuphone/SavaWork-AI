# 知识库检索接入部署与验证

## 顺序

1. 本地提交推送，腾讯云与 GPU 机拉取。
2. 腾讯云按 `docs/serve/run-retrieval-sql.md` 执行 007 SQL。
3. 腾讯云 `server/.env` 设置 `MILVUS_HOST=10.66.0.2`（变量名与 `server/app/core/config.py` 字段 `milvus_host`、`.env.example` 一致），其余检索参数可用默认值。注意 `.env` 多由示例复制、已有 `MILVUS_HOST=127.0.0.1` 旧行，只追加新行会被旧行或 grep 判断跳过，日志仍连 127.0.0.1；须替换旧行并核对：

   ```bash
   # 在腾讯云 ~/savawork/server 目录执行：把已有 MILVUS_HOST 行替换为 GPU 机 WireGuard 内网地址
   sed -i 's/^MILVUS_HOST=.*/MILVUS_HOST=10.66.0.2/' .env
   # 若无该行则追加一行（sed 无匹配时不报错，靠这步兜底）
   grep -q '^MILVUS_HOST=' .env || echo 'MILVUS_HOST=10.66.0.2' >> .env
   # 核对只剩一行且为 10.66.0.2，再重启主服务
   grep '^MILVUS_HOST=' .env
   ```
4. 腾讯云安装依赖带加速：`UV_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple uv sync --locked`。新增 jieba 后 `uv.lock` 须在本地生成并提交，服务器禁止临时补装改锁。
5. 重启主服务，健康检查应含 `milvus: ok`，日志含向量化索引 worker 已启动。
6. 桌面端企业模型新增重排序模型：地址 `http://10.66.0.2:8320/v1`、模型名 `savawork-reranker`、标记公司指定，测试连通。
7. 等存量资料索引状态变可检索，聊天问企业资料问题，回答带 [1] 引用与出处。
8. 证据门槛参数可用默认值：`RETRIEVAL_RELEVANCE_THRESHOLD=0.30`、`RETRIEVAL_WEAK_THRESHOLD=0.10`、`RETRIEVAL_VECTOR_MIN_SCORE=0.45`、`RETRIEVAL_DEGRADED_VECTOR_MIN_SCORE=0.60`，口径见 `docs/serve/knowledge-routing-arch.md` 第四节；改阈值前先跑测评集。

## 验证清单

- 不同可见范围账号提问，无权资料不出现。
- 删除资料后问不到，恢复后索引重建问得到，物理删后无残留。
- 停重排序服务提问，回答明示重排序未生效仍可答。
- 无依据问题明确说未找到，不编造。
- 规格表问题（如 S7-1200 CPU 的工作存储器有多大）：带引用回答各型号数值，不明示不知道；主服务日志 `knowledge probe` 行可查等级与命中分数供阈值校准。
- 任意领域问题默认探测：工业参数、医学、法律、制度各问一题，资料有依据带引用、无依据不冒充，换领域不改代码。
- 明确说不要查内部资料：不探测，回答标明通用信息不是公司规定。
- 明确指向内部来源但资料没有：明示无依据，不调用大模型编造。
- 非公司指定模型问到有依据问题：引导切换公司指定模型，证据不外发。
- GPU 关机时检索明示不可用，不走在线模型。

## 踩坑记录

- Milvus HNSW 搜索参数 `ef` 必须大于本次返回条数上限 `k`。向量召回为子块去重请求 `top_k*2` 条，当前 `top_k=40` 时 `k=80`；旧代码固定 `ef=64`，Milvus 直接报 `ef(64) should be larger than k(80)`，知识库整路召回失败，回答退回无引用通用内容。现由 `server/app/modules/knowledge/retrieval.py` 的 `milvus_search_ef(limit)` 自适应计算：`ef=max(128, limit*2)`，当前为 160；以后调整召回条数不需人工同步改 `ef`，也禁止再写固定小值。

- 重排序整批降级（2026-12-28 实测 S7-1200 工作存储器）：连通测试单条 `ping` 成功不等于真实精排成功。旧代码把最多 40 条候选原文整批一请求送重排序模型，任一候选超模型上下文、整批超时或接口报错都会全批失败，且异常被吞只记「重排序不可达」，界面只显示重排序未生效、回答按融合序答非所问，无从排查。现改为：单条送模型文本截断 1200 字（原文引用不截断）、候选每 8 条一批并行打分、单批失败只丢该批其余继续精排、全部失败才透明降级；日志记失败类型与 HTTP 状态码、批大小与最大字符数（不记正文），未登记公司指定重排序模型单独记日志。排查顺序：先看主服务日志 `重排序单批失败/全部批次失败/未找到公司指定`，再查 GPU 机 8320 窗口与桌面端重排序登记（类型、公司指定、地址 `http://10.66.0.2:8320/v1`、模型名 `savawork-reranker`）。

## 回滚

停主服务，`RETRIEVAL_ENABLED=false` 后重启，聊天知识库路线明示未启用；007 新增列保留不删。
