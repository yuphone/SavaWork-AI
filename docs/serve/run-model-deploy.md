# 模型部署执行说明（GPU 机 vLLM 三服务）

方案与十项拍板见 docs/serve/model-deploy-plan.md 第十、十二节。
在 GPU 机（RTX 4090 24G、驱动 560、CUDA 12.6）执行，代码目录 /data。
三服务只绑 WireGuard 内网 10.66.0.2，不开公网。所有安装走加速通道：
Python 包清华镜像，权重 ModelScope 国内源。

## 一、前置检查（先查后装）

```bash
nvidia-smi            # 确认 4090、驱动 560、显存占用（MinerU 在跑）
df -h /data           # 权重约需 15~25G，先确认空间
ip addr show wg0      # 确认 10.66.0.2 在
ping -c 3 10.66.0.1   # WireGuard 通腾讯云
python3 --version; which uv || echo no-uv
```

## 二、安装 vLLM（cu126 后端，版本锁死记录）

```bash
mkdir -p /data/models /data/vllm && cd /data/vllm
# uv 未装才装（清华镜像）
export UV_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
which uv || pip install uv -i https://pypi.tuna.tsinghua.edu.cn/simple
uv venv --python 3.12 --seed
source .venv/bin/activate
# 关键：驱动 560 只支持 CUDA 12.6，必须显式 cu126，不能默认（默认 cu128）
uv pip install vllm --torch-backend=cu126
uv pip install modelscope
python -c "import torch; print(torch.__version__, torch.cuda.is_available())"
vllm --version
uv pip freeze > /data/vllm/requirements-lock.txt   # 锁死记录，带回提交
```

torch.cuda.is_available() 必须为 True，否则停下回报，不要硬上。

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

## 四、启动三服务（各开一个窗口，顺序 LLM→Embedding→Reranker）

显存分配（24G 总量，含 MinerU 约 0.3~2G）：LLM 上限 55%、
Embedding 12%、Reranker 12%，留余量防 OOM。API Key 三服务共用一个
自设强随机串，只放命令与主服务配置，不进 Git、不贴聊天。

窗口一 LLM 8300：

```bash
cd /data/vllm && source .venv/bin/activate
export VLLM_API_KEY=在此填自设强随机串
vllm serve /data/models/Qwen2.5-VL-7B-Instruct-AWQ \
  --host 10.66.0.2 --port 8300 \
  --served-model-name savawork-llm \
  --quantization awq --max-model-len 32768 \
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
  --task embed --gpu-memory-utilization 0.12 \
  --api-key "$VLLM_API_KEY"
```

窗口三 Reranker 8320：

```bash
cd /data/vllm && source .venv/bin/activate
export VLLM_API_KEY=同上一个串
vllm serve /data/models/Qwen3-Reranker-0.6B \
  --host 10.66.0.2 --port 8320 \
  --served-model-name savawork-reranker \
  --task score --gpu-memory-utilization 0.12 \
  --api-key "$VLLM_API_KEY"
```

--task 参数名随 vLLM 版本可能变化（embed/score 或 pooling 任务），
启动报错先看 `vllm serve --help | grep -i task`，按实际版本调整并回报。

## 五、健康检查

GPU 机本机（另开窗口）：

```bash
nvidia-smi   # 记录三服务+MinerU 显存峰值
curl -s http://10.66.0.2:8300/v1/models -H "Authorization: Bearer $VLLM_API_KEY"
curl -s http://10.66.0.2:8310/v1/models -H "Authorization: Bearer $VLLM_API_KEY"
curl -s http://10.66.0.2:8320/v1/models -H "Authorization: Bearer $VLLM_API_KEY"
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

- torch.cuda False 或 CUDA 版本报错：装错后端，重装 cu126。
- OOM：降 --gpu-memory-utilization 或 --max-model-len，先停摘要批处理。
- 端口不通：查 wg0、服务是否绑 10.66.0.2、窗口是否还活着。
- GPU 关机：摘要与检索暂停并明确提示，不偷偷走在线模型（拍板第 7 项）。
- 停服务：各窗口 Ctrl+C；关机前先停主服务派单。
