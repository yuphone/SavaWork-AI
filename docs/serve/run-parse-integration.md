# MinerU 主服务对接部署联调说明

前提：`docs/sql/006_parse.sql` 已在服务器执行成功（见 `run-parse-sql.md`）；
MinerU 本体与适配层 demo 已在开发机验证（见 `run-mineru-demo.md`）。
本说明把主服务、适配层、MinerU 本体三方正式对接跑通：开发机 CPU 小文件先行，
GPU 大文件验证后置。所有变更本地 Mac 先行、提交 Git、服务器 `git pull` 执行，
不在服务器直接改文件；密钥只放服务器 `.env`，不进 Git、不贴聊天。

## 第一步：本地提交推送

在 Mac 项目根提交本次全部改动（server/、mineru-service/、client/desktop/、docs/）
并推送。注意 `mineru-service/uv.lock` 本次新增 redis 依赖后尚未更新，
首次在开发机 `uv sync` 生成后要带回 Mac 再提交一次（见第三步）。

## 第二步：服务器拉取并检查已装组件

```bash
cd ~/savawork && git pull
ls -l server/app/modules/knowledge/parse_service.py mineru-service/app/worker.py
python3 --version; uv --version; redis-cli ping; mysql -u savawork -p -e "SELECT VERSION();"
curl -s http://127.0.0.1:8100/health || echo "MinerU 本体未启动"
```

检查要点：Python 3.12、uv 可用、Redis 返回 PONG、MySQL 8.0。
MinerU 本体未启动时用兼容启动脚本启动（8100，只监听本机）：
`cd ~/savawork/mineru-service && bash scripts/start-mineru.sh`，
脚本自动判断有 GPU 用 GPU、无 GPU 降级 CPU，并按内存给护栏建议
（开发机内存 <4Gi 时 basic + 60 页，大文件可能 OOM，拆分或换 GPU 机；
适配层 .env 的封顶与护栏按脚本打印的建议同步）。
只看判定不启动用 `bash scripts/start-mineru.sh --check`。

## 第三步：配置两端 .env（同机跑法）

共享密钥先生成一个随机长串，两端填同值：

```bash
openssl rand -hex 32
```

主服务 `~/savawork/server/.env` 追加（对照 `server/.env.example` 第 89 行起）：

```bash
PARSE_SERVICE_URL=http://127.0.0.1:8200
PARSE_SERVICE_KEY=<上一步生成的随机串>
PARSE_PUBLIC_BASE_URL=http://127.0.0.1:8000
PARSE_TIER_CEILING=basic
PARSE_WORKER_ENABLED=true
```

其余 PARSE_*（下载有效期 30 分钟、重试 3 次退避 60/300 秒、超时封顶 7200 秒、
巡检 60 秒）用默认值即可，需要时再改。

适配层复制模板并改密钥：

```bash
cd ~/savawork/mineru-service && cp .env.example .env
```

编辑 `.env`：`SAVA_MINERU_PARSE_SERVICE_KEY` 改成与主服务同值；
同机其余默认（本体 8100、主服务 127.0.0.1:8000、Redis 本机、
封顶 basic、护栏 120、并发 1、demo 开）。正式环境把
`SAVA_MINERU_DEMO_ENABLED` 改 0。

独立 GPU 机跑法只改配置：主服务 `PARSE_SERVICE_URL` 改 GPU 机内网 8200、
`PARSE_PUBLIC_BASE_URL` 改主服务内网 8000；GPU 机适配层改主服务/Redis/
对外内网地址、封顶 standard、护栏 1000、并发 2、demo 关，
系统装 `libvulkan1` 启用 GPU（见对接说明八点五节）。

## 第四步：装依赖并按顺序启动

国内服务器直连 PyPI 慢，用腾讯云镜像加速（默认，实测快于清华源；慢或缺包时换清华源 `https://pypi.tuna.tsinghua.edu.cn/simple`；锁文件哈希仍校验，版本不变）：

```bash
export UV_INDEX_URL=https://mirrors.cloud.tencent.com/pypi/simple
cd ~/savawork/server && uv sync
cd ~/savawork/mineru-service && uv sync
```

镜像不可用时去掉 `UV_INDEX_URL` 回官方源重试；已装好的依赖走本地缓存，
中断后重跑同一命令即可续装。

`mineru-service/uv.lock` 若被更新，记下带回 Mac 提交。
启动顺序：MinerU 本体（8100）→ 适配层（8200）→ 主服务（8000）：

```bash
cd ~/savawork/mineru-service && uv run uvicorn app.main:app --host 127.0.0.1 --port 8200
```

主服务按既有方式重启。看主服务日志应出现「解析巡检与摘要 worker 已启动」
「解析启动恢复完成」；存量 14 份 pending_parse 与 14 个 queued 任务
启动恢复会自动派发，不用人工逐份操作。

健康检查：

```bash
curl -s http://127.0.0.1:8000/health
curl -s -H "X-Parse-Service-Key: <共享密钥>" http://127.0.0.1:8200/health
```

预期：主服务 health 含 `parseService` 且为 ok；适配层 health 返回
ok、MinerU 版本 4.5.4、队列积压数。密钥不对时适配层返回 401，属预期。

管理员另需在模型设置里把一个企业模型标记为公司指定模型，
否则图片/表格摘要一直 pending（资料仍 ready，徽标显示摘要生成中）。

## 开发机应急：加 4G swap（内存不足被 Killed 时）

仅开发机应急：1.9Gi 内存同机跑主服务、适配层、MinerU 本体、MySQL、
Redis，解析峰值会 OOM 被 Killed。加 swap 后解析会变慢（换页），但不被杀。
正式环境不要靠 swap 顶，应加大内存或用独立 GPU 机。

先查现有 swap 与磁盘空间（40G 盘，确认剩余大于 6G 再继续）：

```bash
free -h
swapon --show
df -h /
ls -lh /swapfile 2>/dev/null || echo "无 /swapfile，可创建"
```

已有 4G 左右 swap 就跳过创建，只做下面 swappiness 与验证。
创建并启用 4G swap 文件：

```bash
sudo fallocate -l 4G /swapfile
sudo chmod 600 /swapfile
sudo mkswap /swapfile
sudo swapon /swapfile
```

`fallocate` 报错时改用 `sudo dd if=/dev/zero of=/swapfile bs=1M count=4096 status=progress`，
再从 `chmod 600` 继续。写入 fstab 持久化（重启后自动启用，先备份、防重复追加）：

```bash
sudo cp /etc/fstab /etc/fstab.bak-$(date +%F)
grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
```

swappiness 建议 10：平时少换页保速度，内存真不够时才用 swap 兜底防 Killed。
立即生效并持久化：

```bash
sudo sysctl vm.swappiness=10
echo 'vm.swappiness=10' | sudo tee /etc/sysctl.d/99-savawork-swap.conf
```

验证（预期：Swap 行总量约 4.0Gi、swapon 列出 /swapfile、swappiness 为 10）：

```bash
free -h
swapon --show
cat /proc/sys/vm/swappiness
grep swapfile /etc/fstab
```

回滚删除（不用时执行，顺序不可颠倒，先停用再删文件与配置行）：

```bash
sudo swapoff /swapfile
sudo rm /swapfile
sudo sed -i '\|^/swapfile |d' /etc/fstab
sudo rm -f /etc/sysctl.d/99-savawork-swap.conf
free -h && swapon --show
```

加好 swap 后用兼容启动脚本重启 MinerU 本体（内存 <4Gi 时脚本自动注入
省内存配置：处理窗口 8 页、ONNX/CPU 线程 2、malloc_trim 等），
再重新解析之前被 Killed 的文件验证。

## 第五步：开发机 CPU 小文件联调（页面五步验证）

用管理员账号登录桌面端，管理 → 企业资料库，逐项验：

1. 看存量资料：徽标从「待解析」灰变「解析中」橙，约 3 秒自动刷新不用手动刷页。
   预期：小文件（TXT/Word/小 PDF）陆续变「已入库可引用」绿，下方小字显示
   档位·页数·元素数；大文件在 CPU 机可能慢或超页数护栏失败，属预期，
   失败行写明原因。
2. 看摘要徽标：有图片表格的资料多一个「摘要生成中 x/y」橙徽标，x 递增，
   补完徽标消失。预期：无公司指定模型时 x 不动，先去标记模型再看。
3. 上传一份新的小 Word 或 PDF：预期自动走待解析→解析中→就绪，
   不用点任何按钮；表格不拍扁、图片不丢失（元素数大于 0）。
4. 上传一份加密 PDF 或改后缀的损坏文件：预期标「处理失败」红徽标，
   下方写明失败原因（如文件已加密）与可否重新处理；点操作菜单
   「整份重新解析」弹确认框，确认后回待解析再失败，不卡死。
5. 对一份就绪且有图片表格的资料点「只补摘要」：预期保持就绪、
   摘要 x/y 从 0 重新递增，不整份重解析。

服务端核对（可选）：

```bash
mysql -u savawork -p savawork -e "SELECT status, summary_status, COUNT(*) FROM documents WHERE deleted_at IS NULL GROUP BY status, summary_status; SELECT COUNT(*) AS elements FROM document_elements WHERE deleted_at IS NULL; SELECT task_type, status, COUNT(*) FROM ingestion_tasks WHERE deleted_at IS NULL GROUP BY task_type, status;"
```

预期：ready 资料增多、elements 大于 0、parse 任务陆续 succeeded；
ready_pending_count 随摘要补齐自然归零。

## 回报清单

联调后把以下结果发回：git pull 到的提交、两端 uv sync 是否成功
（mineru-service/uv.lock 是否更新）、health 两条输出、日志两行启动信息、
页面五步各自结果、上面 SQL 核对输出、失败资料的 failureCode。
有报错保留完整日志，不要改服务器文件，回 Mac 修正再同步。

注意：内部接口 `/internal/*` 只走内网与共享密钥；联调期主服务 8000
若仍开公网，安全组尽快收紧到只放行自己 IP，正式环境上 https。
