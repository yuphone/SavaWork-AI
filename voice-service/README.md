# 随应AI SavaWork 语音识别独立服务（voice-service）

## 定位

聊天语音输入的服务端转写：前端点击录音（单次上限 120 秒），录音经主服务
`POST /api/v1/voice/transcriptions` 转发到本服务转成文字，追加回填输入框。
本服务与主服务、MinerU 解析服务一样独立部署、独立升级，只绑内网地址，
主服务经模型域登记的 `asr` 类型模型（公司指定、默认）转发调用。

拍板口径（七项全 A）：

- 模型 Whisper `large-v3-turbo`（faster-whisper + CTranslate2 推理）
- 点击开始/停止录音（前端实现），转写文本追加回填输入框不覆盖已有内容
- 单次录音上限 120 秒，超限明确报错不截断
- 语言自动识别，中英文混说按主导语言转写
- 模型域登记语音（asr）类型，默认按类型隔离，个人模型仍只许 chat
- 量化 `int8_float16`；备注：显存充分时可改 `float16` 精度优先，
  改后须用真实录音样本回归再上线

## 边界与安全

- 只绑内网：启动参数 `--host` 控制监听地址，GPU 机绑 WireGuard 内网
  地址（如 `10.66.0.2`），绝不绑 `0.0.0.0` 对公网开放。
- Key 校验：转写接口校验 Bearer Key（`ASR_API_KEY`，只放服务器 `.env`，
  与主服务模型域登记的 asr 模型 Key 同值）；未配置时一律 401 不放行。
  健康检查不鉴权供主服务探活，只因只绑内网才可接受。
- 录音不落盘：录音字节只在内存解码转写（BytesIO），不写临时文件；
  转写完成 finally 清缓冲。日志只记格式、时长、语言与耗时，
  不记录音与转写文本。主服务侧同样内存转发、finally 清缓冲。
- VAD 静音过滤开启（Silero VAD），去长静音防幻听。
- GPU 关机或模型不可用时主服务明示语音不可用，不自动改走在线模型。

## 接口

### GET /health

健康检查，返回 `status`、`model`、`device`、`computeType`、
`modelLoaded`（模型懒加载，首次转写才加载进显存，未加载如实为 false）。

### GET /v1/models

OpenAI 兼容模型列表，带 Bearer Key 返回唯一模型 `savawork-asr`；
无 Key 返回 401。供连通测试与登记核对。

### POST /v1/audio/transcriptions

OpenAI 兼容转写接口，`multipart/form-data`：

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| file | 是 | 录音文件，webm/ogg/mp4/wav/mp3/m4a/flac，按文件头魔数判定 |
| model | 是 | 模型名，须为 `savawork-asr`，填错明确报错 |
| language | 否 | 指定语言；不传或 `auto` 表示自动识别 |
| response_format | 否 | 只支持 `json`，其余明确报错 |

响应 JSON：`text` 转写文本、`language` 识别语言、
`languageProbability` 置信度、`duration` 录音时长秒数。
错误：401 Key 无效、400 格式/时长/参数问题、413 文件过大、
503 模型不可用。

## 配置

复制 `.env.example` 为 `.env` 填真实值，`.env` 不入库。
关键项：`ASR_API_KEY` 鉴权 Key（与三模型共用同串）、
`ASR_MODEL_DIR` 权重目录、`ASR_MODEL_NAME=savawork-asr` 对外模型名、
`ASR_DEVICE` 设备（cuda/cpu）、`ASR_COMPUTE_TYPE` 量化类型、
`ASR_HOST/ASR_PORT` 监听（只绑内网 8330）、
`ASR_MAX_CONCURRENCY` 转写并发上限、`ASR_LANGUAGE` 留空自动检测。
全部配置项注释见 `.env.example` 与 `app/config.py`。

## 版本锁定

全部直接依赖精确版本写在 `pyproject.toml`，`uv.lock` 必须提交 Git，
升级先在测试环境用真实录音样本回归。特别注意两处兼容锁定
（2026-12-28 核对）：

- `faster-whisper==1.2.1` 是当前 PyPI 稳定版；其传递依赖 PyAV 必须锁
  `av==18.1.1`，av 19 移除了 faster-whisper 1.2.1 仍在传的参数，
  装 av 19 第一次转写就报错。等 faster-whisper 发修复版再评估升级。
- `ctranslate2==4.6.2`：不能装最新，4.6.3 起 CUDA 12.8 编译要求
  驱动 570 以上，GPU 机驱动 560 会报 PTX 版本不支持；升级驱动前不升。
- `nvidia-cublas-cu12==12.4.5.8`、`nvidia-cudnn-cu12==9.1.0.70`：
  GPU 运行库装进本服务 venv，启动时 `LD_LIBRARY_PATH` 指向它们。
- `onnxruntime==1.28.0`：1.29.0 起官方 Linux 构建默认开启遥测，
  企业私有化不接受；升级前确认遥测可关且默认关。
- `modelscope==1.40.3`：权重下载工具，与三模型部署同版本。

Python 精确锁定 3.12.16，与主服务、解析服务统一。

## 启动

```bash
# 安装依赖（默认腾讯云镜像加速，慢或缺包换清华源 https://pypi.tuna.tsinghua.edu.cn/simple；uv sync 一次装齐，禁止服务器上 uv add 补装）
UV_INDEX_URL=https://mirrors.cloud.tencent.com/pypi/simple uv sync --locked

# 本机验证：只听本机
./scripts/start-asr.sh

# GPU 机正式部署：只绑 WireGuard 内网地址，端口 8330
./scripts/start-asr.sh 10.66.0.2 8330
```

正式部署经 ModelScope（魔搭社区）预下载 CTranslate2 格式权重到
`/data/models/faster-whisper-large-v3-turbo`，`ASR_MODEL_DIR` 填该目录；
部署步骤、systemd 守护与显存实测见 `docs/serve/run-voice-deploy.md`。

## 主服务登记

管理员在模型设置添加企业模型：类型选语音（asr）、地址填
`http://10.66.0.2:8330/v1`、模型名填 `savawork-asr`、
Key 填与三模型共用的同串，并标记公司指定、设为 asr 类型默认。
连通测试查 `/v1/models` 核对模型名（不触发权重懒加载）；
真实转写质量靠部署后真实录音验收，不拿静音冒充识别通过。
