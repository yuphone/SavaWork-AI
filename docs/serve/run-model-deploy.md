# 模型部署执行说明（GPU 机 vLLM 三服务）

方案与十项拍板见 docs/serve/model-deploy-plan.md 第十、十二节。
在 GPU 机（RTX 4090 24G、驱动 560、CUDA 12.6）执行，代码目录 /data。
三服务只绑 WireGuard 内网 10.66.0.2，不开公网。所有安装走加速通道：
Python 包腾讯云镜像（默认，实测快于清华源；慢或缺包时换清华源备选），权重 ModelScope 国内源。

## 一、前置检查（先查后装）

```bash
nvidia-smi            # 确认 4090、驱动 560、显存占用（MinerU 在跑）
df -h /data           # 权重约需 15~25G，先确认空间
ip addr show wg0      # 确认 10.66.0.2 在
ping -c 3 10.66.0.1   # WireGuard 通腾讯云
python3 --version; which uv || echo no-uv
```

## 二、安装 vLLM（锁 0.19.1 + cu126 后端）

版本口径（2026-12-27 实测修正）：vLLM 自 0.20.0 起默认 wheel 改为
CUDA 13.0 编译，`--torch-backend=cu126` 只换 PyTorch 后端、换不掉
vLLM 本体二进制；驱动 560/CUDA 12.6 装最新版（实测 0.34.0）会在
`vllm --version` 报 `libcudart.so.13: cannot open shared object file`。
故锁 CUDA 13 默认化之前的最后一版 0.19.1（配 torch 2.10 cu126），
不升驱动、不装 CUDA 13。已装坏的环境不要在原地降级，整目录重建。

```bash
mkdir -p /data/models /data/vllm && cd /data/vllm
# uv 未装才装（腾讯云镜像，清华源备选）
export UV_INDEX_URL=https://mirrors.cloud.tencent.com/pypi/simple
export UV_LINK_MODE=copy   # /data 与缓存不同文件系统，免硬链接警告
which uv || pip install uv -i https://mirrors.cloud.tencent.com/pypi/simple
# 若已按旧版装过最新 vLLM（报 libcudart.so.13），先整目录挪走重建：
# deactivate; mv .venv .venv-cu13-broken
uv venv --python 3.12 --seed
source .venv/bin/activate
# 关键：版本锁死 0.19.1 且显式 cu126，两者缺一不可
# transformers 必须同锁 5.5.3（vLLM 0.19.1 发布时配套版）：不锁会装到
# 最新版（实测 5.27.1），其 processor 新增 image_pad 校验，Qwen2.5-VL
# 启动 profile dummy 阶段报 image_pad no images、EngineCore 起不来。
# kernels 必须同锁 0.14.1：0.15 起 LayerRepository 强制要 version/revision，
# transformers 5.5.3 的 hub_kernels 映射没传，import 即报 Either a revision
# or a version must be specified（实测 kernels 0.19.3）；0.14.1 接受旧写法。
uv pip install "vllm==0.19.1" "transformers==5.5.3" "kernels==0.14.1" --torch-backend=cu126
uv pip install "modelscope==1.40.3"
python -c "import torch, transformers, kernels; print(torch.__version__, torch.cuda.is_available(), transformers.__version__, kernels.__version__)"
vllm --version
uv pip freeze > /data/vllm/requirements-lock.txt   # 锁死记录，带回提交
```

验收：torch 应为 2.10.x+cu126 且 cuda True、transformers 输出 5.5.3、
kernels 输出 0.14.1，
`vllm --version` 输出 0.19.1 不报错；任一不符停下回报，不要硬上。确认无误后可删
`.venv-cu13-broken` 释放磁盘。

## 三、下载权重（ModelScope）

```bash
cd /data/vllm && source .venv/bin/activate
modelscope download --model qwen/Qwen2.5-VL-7B-Instruct-AWQ --local_dir /data/models/Qwen2.5-VL-7B-Instruct-AWQ
modelscope download --model Qwen/Qwen3-Embedding-0.6B --local_dir /data/models/Qwen3-Embedding-0.6B
modelscope download --model Qwen/Qwen3-Reranker-0.6B --local_dir /data/models/Qwen3-Reranker-0.6B
ls /data/models/*/LICENSE 2>/dev/null; du -sh /data/models/*
```

注：LLM 用官方 AWQ 的 Qwen2.5-VL-7B（Qwen3-VL-8B 官方暂无 AWQ，
见方案第十二节）。下载后核对各目录 LICENSE。

## 四、启动三服务（systemd 守护，勿再开窗口前台跑）

2026-12-28 起三服务改 systemd 守护：SSH 断开会杀前台进程，窗口跑法
已弃用。安装与运维见 `docs/serve/run-gpu-systemd.md`，单元在
`deploy/gpu-systemd/`。下面窗口命令只作参数口径对照与临时排障，
日常启动用 `systemctl restart savawork-gpu.target`。

显存分配（24G 总量，含 MinerU 约 0.3~2G）：LLM 上限 55%、
Embedding 12%、Reranker 12%，留余量防 OOM。API Key 三服务共用一个
自设强随机串，只放命令与主服务配置，不进 Git、不贴聊天。

生成模型Key
```
openssl rand -hex 32
```

窗口一 LLM 8300：

```bash
cd /data/vllm && source .venv/bin/activate
export VLLM_API_KEY=在此填自设强随机串
vllm serve /data/models/Qwen2.5-VL-7B-Instruct-AWQ \
  --host 10.66.0.2 --port 8300 \
  --served-model-name savawork-llm \
  --quantization awq --dtype float16 --max-model-len 32768 \
  --limit-mm-per-prompt '{"image": 4, "video": 0}' \
  --gpu-memory-utilization 0.55 --max-num-seqs 4 \
  --api-key "$VLLM_API_KEY"
```

窗口二 Embedding 8310：

```bash
cd /data/vllm && source .venv/bin/activate
export VLLM_API_KEY=同上一个串
vllm serve /data/models/Qwen3-Embedding-0.6B \
  --host 10.66.0.2 --port 8310 \
  --served-model-name savawork-embedding \
  --runner pooling --max-model-len 8192 \
  --gpu-memory-utilization 0.12 \
  --api-key "$VLLM_API_KEY"
```

窗口三 Reranker 8320：

```bash
cd /data/vllm && source .venv/bin/activate
export VLLM_API_KEY=同上一个串
vllm serve /data/models/Qwen3-Reranker-0.6B \
  --host 10.66.0.2 --port 8320 \
  --served-model-name savawork-reranker \
  --runner pooling --max-model-len 8192 \
  --hf-overrides '{"architectures": ["Qwen3ForSequenceClassification"], "classifier_from_token": ["no", "yes"], "is_original_qwen3_reranker": true}' \
  --gpu-memory-utilization 0.12 \
  --api-key "$VLLM_API_KEY"
```

注：vLLM 0.19.1 已用 `--runner pooling` 替代旧 `--task embed/score`；
Qwen3-Reranker 官方原版必须带上面的 `--hf-overrides` 转序列分类，
否则按生成模型加载、/score 与 /rerank 不可用。LLM 限每请求最多 4 图、
0 视频，防多图预留显存 OOM；摘要单图、聊天多图都在此限内。

## 五、健康检查

GPU 机本机（另开窗口）：

```bash
export VLLM_API_KEY=同启动时的串   # 新窗口变量不共享，先填
nvidia-smi   # 记录三服务+MinerU 显存峰值
curl -s http://10.66.0.2:8300/v1/models -H "Authorization: Bearer $VLLM_API_KEY"   # LLM 大模型 Qwen2.5-VL-7B-Instruct-AWQ（savawork-llm）：视觉一体，聊天问答与图片/表格摘要生成
curl -s http://10.66.0.2:8310/v1/models -H "Authorization: Bearer $VLLM_API_KEY"   # 向量模型 Qwen3-Embedding-0.6B（savawork-embedding）：文本向量化，语义路由与知识库检索召回
curl -s http://10.66.0.2:8320/v1/models -H "Authorization: Bearer $VLLM_API_KEY"   # 重排序模型 Qwen3-Reranker-0.6B（savawork-reranker）：对召回结果按相关性打分排序
```

腾讯云主服务机同样 curl 三地址（验证 WireGuard 链路），再测最小推理：
LLM 一句对话、Embedding 一句向量（记录维度，应为 1024）、
Reranker 一对打分。无 Key 调用应被拒。

## 六、登记企业模型（桌面端管理员操作）

1. 模型设置→添加企业模型：名称自拟，地址填
   http://10.66.0.2:8300/v1，模型名 savawork-llm，Key 填上一步串。
2. 连通测试通过后，标记为公司指定模型（可处理内部资料）。
3. 聊天选该模型发一句验证流式回答；聊天区内部资料提示应消失。
4. 资料库挑一份已 ready 有图/表的资料，点只补摘要，核对摘要质量。
5. Embedding/Reranker 本期不经模型设置登记，由服务端配置接入
   （语义路由切私有、检索接入时），地址 8310/8320。

## 七、故障对照

- `libcudart.so.13` 找不到：装了 0.20+ 的 CUDA 13 本体 wheel，
  按第二节整目录重建并锁 vllm==0.19.1，不要补装 CUDA 13 库硬凑。
- `torch.bfloat16 is not supported for quantization method awq`：
  AWQ 只支持 float16，LLM 启动命令必须带 `--dtype float16`
  （第四节窗口一第 79 行）。
- `Found 1 <|image_pad|> tokens in the text but no images were passed`
  （Qwen2.5-VL 启动 profile dummy 阶段、EngineCore failed）：
  transformers 版本太新（实测 5.27.1），与 vLLM 0.19.1 不兼容。
  已装环境直接降级（腾讯云镜像，清华源备选）后重跑启动命令，不用重建 venv。
  注意 uv pip 默认不降级已装包：只写 `uv pip install "transformers==5.5.3"`
  会静默保持新版（实测仍 5.27.1），必须加 `--reinstall-package`：
  `export UV_INDEX_URL=https://mirrors.cloud.tencent.com/pypi/simple`
  `uv pip install --reinstall-package transformers "transformers==5.5.3"`
  降完先验 `python -c "import transformers; print(transformers.__version__)"`
  输出 5.5.3，再 freeze 更新锁文件、重跑启动命令。
- `Either a revision or a version must be specified`
  （transformers/integrations/hub_kernels.py import 阶段）：
  kernels 太新（实测 0.19.3）。kernels 0.15 起 LayerRepository 强制
  version/revision，transformers 5.5.3 的映射没传。降到 0.14.1
  （接受旧写法），同样必须加 `--reinstall-package`：
  `export UV_INDEX_URL=https://mirrors.cloud.tencent.com/pypi/simple`
  `uv pip install --reinstall-package kernels "kernels==0.14.1"`
  降完验 `python -c "import kernels; print(kernels.__version__)"`
  输出 0.14.1，再 freeze 更新锁文件、重跑启动命令。
- torch.cuda False 或 CUDA 版本报错：装错后端，重装 cu126。
- OOM：降 --gpu-memory-utilization 或 --max-model-len，先停摘要批处理。
- 端口不通：查 wg0、服务是否绑 10.66.0.2、窗口是否还活着。
- GPU 关机：摘要与检索暂停并明确提示，不偷偷走在线模型（拍板第 7 项）。
- 停服务：各窗口 Ctrl+C；关机前先停主服务派单。
