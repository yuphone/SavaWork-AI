# MinerU GPU 测试机部署说明

目标：在租用的 GPU 测试机（RTX 4090）上跑 MinerU 4.5.4 standard 档，
验证 494 页 PDF 与扫描件的解析质量、耗时、显存与内存占用。
测试机只放测试样本与脱敏文件，不放真实企业资料与任何密钥；测完下载结果后释放实例。

## 一、先检查机器

SSH 登录 GPU 测试机后执行：

```bash
nvidia-smi
df -h
free -h
nproc
python3 --version
```

预期：能看到 RTX 4090 与驱动版本；内存约 114G；CPU 16 核。
把 `nvidia-smi` 输出截图或复制回来确认。

## 二、装 uv 并拉代码

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
source ~/.bashrc
uv --version
```

代码从 Mac 传过去（测试机直连 GitHub 不通，不要反复重试克隆）。
先在 Mac 终端打包，只传 `mineru-service` 目录，不含虚拟环境与结果数据：

```bash
cd /Users/xuyupeng/Software/SavaWork-AI
tar --exclude='mineru-service/.venv' --exclude='mineru-service/data' -czf /tmp/mineru-service.tar.gz mineru-service
scp -P <SSH端口> /tmp/mineru-service.tar.gz <用户名>@<测试机地址>:/data/
```

也可以先试 GitHub 加速通道克隆（第三方转发，只用于测试机拉公开代码；不通再用上面的 Mac 传包）：

```bash
cd /data
git clone https://gh-proxy.com/https://github.com/yuphone/SavaWork-AI.git savawork
```

再在测试机解包安装：

```bash
cd /data
mkdir -p savawork
tar -xzf mineru-service.tar.gz -C savawork
cd /data/savawork/mineru-service
uv sync
```

`uv sync` 按锁定版本安装，MinerU 固定 4.5.4，不要改版本。
下载慢时换腾讯云镜像重试：

```bash
uv sync --index-url https://mirrors.cloud.tencent.com/pypi/simple
```

## 三、下载 standard 模型并启动 MinerU 本体

```bash
cd /data/savawork/mineru-service
export MINERU_MODEL_SOURCE=modelscope
export MINERU_TELEMETRY_DISABLED=1
.venv/bin/mineru-kit models download --tier standard
```

下载完成后启动本体，档位上限 standard，只监听本机：

```bash
.venv/bin/mineru-kit api-server --host 127.0.0.1 --port 8100 --tier standard
```

另开一个 SSH 窗口验证：

```bash
curl -s http://127.0.0.1:8100/health
curl -s http://127.0.0.1:8100/v1/tiers
```

预期：健康检查返回版本 4.5.4，档位列表含 flash、basic、standard。

## 四、启动适配层（demo）

在 GPU 测试机上同样起适配层，页数护栏调大到 1000 页：

```bash
cd /data/savawork/mineru-service
export SAVA_MINERU_MAX_MODEL_PAGES=1000
.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8200
```

## 五、Mac 开 SSH 隧道打开页面

在 Mac 终端执行（把占位换成测试机 SSH 地址与端口）：

```bash
ssh -L 8200:127.0.0.1:8200 -p <SSH端口> <用户名>@<测试机地址>
```

浏览器打开 `http://127.0.0.1:8200`，健康检查应显示 MinerU version 4.5.4、档位上限 standard。

## 六、测试顺序与记录

1. 494 页 PDF：上传解析，记录页面显示的实际档位、总耗时；解析中另开窗口跑 `nvidia-smi` 看显存占用、`free -h` 看内存。
2. 扫描件小样本：确认升 standard，检查 OCR 文字质量。
3. Word 说明书：对比开发机结果，确认表格与图片完整。
4. 每项记录：文件名、页数、实际档位、耗时、显存峰值、内存峰值、成功或失败原因。

## 七、收尾

结果 ZIP 下载回 Mac 保存；确认无误后在平台释放实例，停止计费。
不要把样本与结果只留在测试机上。

## 八、启用 GPU（full 扩展包）

基础包在 Linux 下靠 Vulkan 用 GPU，测试机缺 Vulkan 库时全走 CPU（显存占用约 0）。
正式用 GPU 要装 full 扩展包：Torch 小模型 + Linux 上 vLLM 高吞吐推理。
先停掉正在运行的 MinerU 本体（其窗口按 Ctrl+C），再执行：

```bash
cd /data/savawork/mineru-service
uv pip install --python .venv/bin/python "mineru[full]==4.5.4"
```

装完验证 CUDA 可用、硬件被识别：

```bash
.venv/bin/python -c "import torch; print(torch.__version__, torch.cuda.is_available(), torch.cuda.get_device_name(0) if torch.cuda.is_available() else 'no-cuda')"
.venv/bin/mineru-kit hardware info --json
```

预期：输出 `True` 与 `NVIDIA GeForce RTX 4090`。
然后按第三节重新下载 standard 模型（full 包模型后端不同）并启动本体：

```bash
export MINERU_MODEL_SOURCE=modelscope
export MINERU_TELEMETRY_DISABLED=1
.venv/bin/mineru-kit models download --tier standard
.venv/bin/mineru-kit api-server --host 127.0.0.1 --port 8100 --tier standard
```

适配层不用重启。重新上传 494 页 PDF 解析，解析中跑 `nvidia-smi`，
预期显存占用明显上升、GPU 利用率大于 0；记录总耗时与 CPU 版对比。

注意：full 包依赖先在测试机验证，确认可用后再把精确版本写回
`mineru-service/pyproject.toml` 与 `uv.lock` 提交 Git，测试机不直接改依赖文件。
