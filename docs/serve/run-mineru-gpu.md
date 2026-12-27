# MinerU GPU 测试机部署说明

目标：在租用的 GPU 测试机（RTX 4090）上跑 MinerU 4.5.4，验证解析质量与耗时。
测试机只放测试样本与脱敏文件，不放真实企业资料与任何密钥；测完下载结果后释放实例。
按下面顺序一次执行，不要跳步。2026-12-26 已按此顺序实测通过。

## 一、检查机器

SSH 登录 GPU 测试机后执行：

```bash
nvidia-smi
df -h
free -h
nproc
```

预期：RTX 4090、驱动 560、CUDA 12.6、内存约 114G、16 核。
代码与模型放数据盘 `/data`（系统盘空间小）。

## 二、先装 Vulkan 系统库（用 GPU 的关键，别漏）

基础包在 Linux 下靠 Vulkan 用 GPU，缺 `libvulkan.so.1` 就全走 CPU，显存占用为 0。
先停系统自动更新（它占 apt 锁，不停会装不上），再装库：

```bash
systemctl stop apt-daily.timer apt-daily-upgrade.timer unattended-upgrades
apt-get update && apt-get install -y libvulkan1
ldconfig -p | grep libvulkan.so.1
```

安装中弹出服务重启选择界面时，按 Tab 移到 `<Ok>` 回车，默认勾选即可。
`ldconfig` 有输出即装好。

不要装 `mineru[full]`：它拉到的 torch 是 CUDA 13 构建，
驱动 560 只支持 CUDA 12.6，装了也用不上 GPU，还白下好几 GB。

## 三、装 uv 并拉代码

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
source ~/.bashrc
uv --version
cd /data
git clone https://gh-proxy.com/https://github.com/yuphone/SavaWork-AI.git savawork
cd /data/savawork/mineru-service
```

加速通道只用于测试机拉公开代码；不通时改从 Mac 打包传：
Mac 上 `tar --exclude='mineru-service/.venv' --exclude='mineru-service/data' -czf /tmp/mineru-service.tar.gz mineru-service`，
`scp` 到测试机 `/data/` 后 `mkdir -p savawork && tar -xzf mineru-service.tar.gz -C savawork`。

## 四、装依赖（走国内镜像，别用官方源干等）

```bash
cd /data/savawork/mineru-service
uv sync --index-url https://mirrors.cloud.tencent.com/pypi/simple
```

按锁定版本安装，MinerU 固定 4.5.4，不要改版本。
腾讯云镜像慢或缺包时换清华源 `https://pypi.tuna.tsinghua.edu.cn/simple`。
阿里云镜像同步滞后没有 4.5.4，不要用，更不要因此降版本。

## 五、下载 standard 模型并启动 MinerU 本体

```bash
cd /data/savawork/mineru-service
export MINERU_MODEL_SOURCE=modelscope
export MINERU_TELEMETRY_DISABLED=1
.venv/bin/mineru-kit models download --tier standard
bash scripts/start-mineru.sh
```

GPU 机同样用兼容启动脚本 `scripts/start-mineru.sh` 自动判定：
检测到 GPU 且 libvulkan 存在走 GPU 模式（默认 standard + 1000 页护栏），
缺 libvulkan 时打印安装命令并降级 CPU，不写死。
本体只监听本机 8100，不开公网。启动日志出现 torch CUDA 驱动过旧警告可忽略，
那是 full 包残留的 torch，基础包走 Vulkan 不受影响。
另开窗口验证档位（`/health` 路径不存在，用 `/v1/tiers`）：

```bash
curl -s http://127.0.0.1:8100/v1/tiers
```

预期返回 flash、basic、standard 三档，模型 `mineru-4.5.4`。

## 六、启动适配层（两个环境变量别漏）

另开一个 SSH 窗口。页数护栏与档位封顶必须带上，
漏了会拦 494 页大文件、把扫描件 standard 压回 basic：

```bash
cd /data/savawork/mineru-service
export SAVA_MINERU_MAX_MODEL_PAGES=1000
export SAVA_MINERU_TIER_CEILING=standard
.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8200
```

## 七、Mac 开 SSH 隧道打开页面

Mac 终端执行（换成测试机 SSH 地址与端口）：

```bash
ssh -L 8200:127.0.0.1:8200 -p <SSH端口> <用户名>@<测试机地址>
```

浏览器打开 `http://127.0.0.1:8200`，健康检查应显示 MinerU version 4.5.4。

## 八、测试与实测基准（2026-12-26）

页面选文件、自动选档、开始解析。解析中在测试机跑 `nvidia-smi` 看显存与利用率。

| 样本 | 档位 | 耗时 | 说明 |
| --- | --- | --- | --- |
| 494 页文字版 PDF | basic | 约 3.5 分钟 | GPU 版；纯 CPU 约 6.7 分钟，开发机跑死 |
| 扫描件 PDF | standard | 约 4.4 分钟 | 显存约 4.4GB；basic 约 47.7 秒但表格少很多 |
| Word 说明书 | flash | 约 2.6 秒 | Office 原生解析，不吃 GPU |
| TXT / Markdown | 原生 | 秒级 | 适配层解析，不进 MinerU |

每项记录：文件名、页数、实际档位、耗时、显存峰值、成功或失败原因。

## 九、收尾

结果 ZIP 下载回 Mac 保存；确认无误后在平台释放实例，停止计费。
不要把样本与结果只留在测试机上。
