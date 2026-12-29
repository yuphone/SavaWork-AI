# 语音识别部署执行说明（GPU 机 faster-whisper 服务）

方案与七项拍板（全 A）见 `docs/serve/voice-plan.md` 第九节：
Whisper large-v3-turbo、点击录音、追加回填、单次 120 秒、
语言自动检测、模型域新增语音类型登记、默认 int8_float16
（显存充分时可切 float16，只改配置不改代码）。

落点：GPU 机（RTX 4090 24G、驱动 560、CUDA 12.6）新增第四个
模型服务 `savawork-asr`，端口 8330，只绑 WireGuard 内网
10.66.0.2，与三模型（8300/8310/8320）同形态、同 Key；
腾讯云主服务经内网调用，公网不可达。所有安装走加速通道：
Python 包默认腾讯云 PyPI 镜像（实测快于清华源），慢或缺包时
换清华源备选；权重走 ModelScope（魔搭社区）下载。所有变更本地
Mac 先行、提交 Git 后服务器拉取执行，不在服务器直接改代码；
Key 只放两端服务器配置，不进 Git、不贴聊天。

前置：语音服务代码（仓库 `voice-service/`，FastAPI 薄封装
faster-whisper，接口 `GET /health`、`GET /v1/models`、
`POST /v1/audio/transcriptions`）与主服务、桌面端代码已提交
并在两端 `git pull` 到同一版本；GPU 机代码目录下文以
`/data/savawork`（GPU 机实际克隆目录），实际路径不同只替换路径不改步骤。

## 一、前置检查（GPU 机，先查后装）

```bash
nvidia-smi            # 确认 4090、驱动 560，并记录三模型+MinerU 当前显存占用作基线
df -h /data           # 权重约 1.62GB、依赖与 CUDA 库约数 GB，先确认空间
df -h /data/models    # 确认权重目录所在盘空间（与上行同盘时看一行即可）
ip addr show wg0      # 确认 WireGuard 内网 10.66.0.2 在，8330 只绑它
ping -c 3 10.66.0.1   # WireGuard 通腾讯云主服务机
ss -ltnp | grep ':8330 ' || echo '8330 空闲'   # 确认 8330 未被占用
python3 --version; which uv || echo no-uv       # 确认 Python 与 uv 是否已装
ls /data/models       # 确认三模型权重目录在，语音权重将放同一目录下
```

验收：驱动为 560、wg0 有 10.66.0.2、8330 空闲、/data 空间
足够；任一不符先处理再往下，不要带病安装。把基线显存数字
记下来，第六节实测要对照。

## 二、安装锁定版 faster-whisper（GPU 机，腾讯云镜像）

版本口径（2026-12-28 核对，全部精确锁死不用范围写法）：

- `faster-whisper==1.2.1`：当前正式版，Whisper 的 CTranslate2
  优化实现，MIT 许可证。
- `ctranslate2==4.6.2`：**不能装最新**。4.6.3 起以 CUDA 12.8
  编译、要求驱动 570 以上，本机驱动 560 会报
  `cudaErrorUnsupportedPtxVersion`；4.6.2 是 CUDA 12.4 编译的
  最后一版，与驱动 560/CUDA 12.6 配套。升级驱动前不升它。
- `av==18.1.1`：**不能装 19**。faster-whisper 1.2.1 解码音频
  时给 PyAV 传 `metadata_errors` 参数，av 19 已删该参数、
  首次转写即报错；18.1.1 兼容且含长驻进程内存泄漏修复。
- `nvidia-cublas-cu12==12.4.5.8`、`nvidia-cudnn-cu12==9.1.0.70`：
  GPU 运行必需的 cuBLAS（CUDA 12）与 cuDNN 9，按 pip 包装进
  本服务 venv，不动系统 CUDA、不影响 vLLM 三服务环境。
- `fastapi==0.168.4`、`uvicorn==0.58.0`、
  `python-multipart==0.0.37`、`pydantic==2.14.4`、
  `pydantic-settings==2.16.4`、`starlette==1.11.2`：薄封装服务
  框架，与主服务 `server/pyproject.toml` 同版本；
  python-multipart 是 FastAPI 文件上传隐式依赖，缺了启动报错；
  pydantic-settings 被 `app/config.py` 直接 import 读环境变量，
  starlette 被 `app/main.py` 直接 import，两者都必须显式装，
  缺了启动即报 `ModuleNotFoundError`（2026-12-28 GPU 机实测：
  安装清单漏 pydantic-settings，systemd 反复重启失败）。
- `onnxruntime==1.28.0`：faster-whisper 内置 Silero VAD 用；
  必须显式锁 1.28.0，只装 faster-whisper 会带出最新版
  （1.29.0 起官方 Linux 构建默认开启遥测，企业私有化不接受）。
- `modelscope==1.40.3`：权重下载工具，与三模型部署同版本。

```bash
cd /data/savawork/voice-service   # 进语音服务代码目录（git pull 后应存在）
export UV_INDEX_URL=https://mirrors.cloud.tencent.com/pypi/simple   # 腾讯云镜像加速（默认，实测快于清华源），全部包走它；慢或缺包时换清华源 https://pypi.tuna.tsinghua.edu.cn/simple
export UV_LINK_MODE=copy   # /data 与 uv 缓存不同文件系统时免硬链接警告
which uv || pip install uv -i https://mirrors.cloud.tencent.com/pypi/simple   # uv 未装才装，同样走腾讯云镜像
uv venv --python 3.12 --seed   # 独立 venv，与 vLLM 环境隔离，互不污染版本
source .venv/bin/activate      # 激活本服务 venv，后续命令都在它里面跑
# 依赖一次装齐、全部锁死，与 voice-service/pyproject.toml 直接依赖逐项一致；不要只装 faster-whisper 让它带出最新 ctranslate2/av/onnxruntime
uv pip install "faster-whisper==1.2.1" "ctranslate2==4.6.2" "av==18.1.1" \
  "nvidia-cublas-cu12==12.4.5.8" "nvidia-cudnn-cu12==9.1.0.70" "onnxruntime==1.28.0" \
  "fastapi==0.168.4" "starlette==1.11.2" "uvicorn==0.58.0" \
  "python-multipart==0.0.37" "pydantic==2.14.4" "pydantic-settings==2.16.4" \
  "modelscope==1.40.3" \
  --reinstall-package onnxruntime   # 此前误装过新版 onnxruntime 时强制降回锁版；全新 venv 无副作用
# 验证关键版本与 GPU 可见性：输出须与上面锁版一致、cuda 设备数须为 1
python -c "import faster_whisper, ctranslate2, av; print(ctranslate2.__version__, av.__version__, ctranslate2.get_cuda_device_count())"
uv pip freeze > /data/voice-requirements-lock.txt   # 锁死记录，带回本地提交，与仓库依赖声明核对
```

验收：ctranslate2 输出 4.6.2、av 输出 18.1.1、CUDA 设备数 1；
任一不符停下回报，不要改装最新版硬上。注意 uv pip 默认不
降级已装包：若此前误装过新版，须加 `--reinstall-package`
逐个降回锁版（方法同 `run-model-deploy.md` 第七节），降完
重跑上面验证命令。

## 三、下载权重 large-v3-turbo（GPU 机，ModelScope 魔搭社区）

权重是 CTranslate2 格式（`model.bin` 约 1.62GB 加几个 json/
txt 小文件），不是原版 Whisper 的 `.pt` 文件，别下错格式。

```bash
cd /data/savawork/voice-service && source .venv/bin/activate   # 用本服务 venv 里的 modelscope 工具
mkdir -p /data/models   # 权重根目录，与三模型权重放一起
# ModelScope（魔搭社区）下载 CTranslate2 格式权重到固定目录；仓库 mobiuslabsgmbh/faster-whisper-large-v3-turbo 已核对在魔搭存在
modelscope download --model mobiuslabsgmbh/faster-whisper-large-v3-turbo \
  --local_dir /data/models/faster-whisper-large-v3-turbo
ls -lh /data/models/faster-whisper-large-v3-turbo   # 核对 model.bin 约 1.62GB 及 config/tokenizer 文件齐全
du -sh /data/models/faster-whisper-large-v3-turbo    # 记录权重总大小，与预期约 1.6GB 对照
sha256sum /data/models/faster-whisper-large-v3-turbo/model.bin   # 记录校验值，换机/重下后比对防损坏
```

下载失败先重试同一条 ModelScope 命令（工具支持断点续传），
不要换源混下同一目录；重试仍失败把报错回报再处理。

验收：`model.bin` 约 1.62GB、`config.json`、`tokenizer.json`
等小文件齐全；大小明显偏小说明下到一半或下错格式，删目录
重下，不要带着残缺权重启动。

## 四、配置与守护启动（GPU 机，8330 只绑内网）

配置文件放 `/etc/savawork-asr.env`，只 root 可读。Key 与
三模型共用同一个自设串（`VLLM_API_KEY` 的值），从三模型
启动配置里抄，不新生成、不贴聊天：

注意：systemd 单元文件与 `EnvironmentFile` 都不支持行尾注释，
注释必须独立成行、以 `#` 开头；写在行尾会被当成参数或配置值
的一部分解析（`After=` 把注释当依赖名、`Restart=`/`RestartSec=`
解析失败、Key 值被注释污染导致鉴权对不上），2026-12-28
GPU 机实测踩坑。下文两个 heredoc 均已按独立行注释写，
复制时不要改回行尾注释。

```bash
# 生成配置文件（逐项注释为独立行）；ASR_API_KEY 一行填三模型同串
cat > /etc/savawork-asr.env <<'EOF'
# 鉴权 Key：请求头 Bearer 校验，与三模型同串
ASR_API_KEY=在此填三模型共用的Key
# 权重目录：第三节下载落点
ASR_MODEL_DIR=/data/models/faster-whisper-large-v3-turbo
# 对外模型名：模型登记与转写请求填它
ASR_MODEL_NAME=savawork-asr
# 推理设备：cuda 用 GPU；无 GPU 企业降级才改 cpu
ASR_DEVICE=cuda
# 精度档位：默认省显存；显存充分可改 float16 提精度，只改此行重启
ASR_COMPUTE_TYPE=int8_float16
# 监听地址：只绑 WireGuard 内网，禁止改 0.0.0.0 裸奔公网
ASR_HOST=10.66.0.2
# 监听端口：语音服务固定 8330
ASR_PORT=8330
# 转写并发上限：小并发防与大模型抢显存峰值，可配置
ASR_MAX_CONCURRENCY=2
# 语言：留空为自动检测（已拍板），不要写死 zh
ASR_LANGUAGE=
EOF
chmod 600 /etc/savawork-asr.env   # 含 Key，只 root 可读
cat /etc/savawork-asr.env | sed 's/=.*Key.*/=<已填，不回显>/'   # 核对配置项齐全（Key 行不回显明文）
```

守护形态用 systemd（禁止前台 SSH 窗口裸跑，SSH 超时断开会
连带杀进程，三模型已多次因此停服）：

```bash
# 写 systemd 单元：开机自启、崩溃自动拉起、日志进 journald
cat > /etc/systemd/system/savawork-asr.service <<'EOF'
[Unit]
# 服务说明：随应AI语音识别
Description=SavaWork ASR faster-whisper service
# 等网络与 WireGuard 起来再绑 10.66.0.2
After=network-online.target wg-quick@wg0.service
Wants=network-online.target

[Service]
Type=simple
# 代码目录：实际路径不同改这里
WorkingDirectory=/data/savawork/voice-service
# 配置与 Key 从上面文件读，不写进单元明文
EnvironmentFile=/etc/savawork-asr.env
# cuBLAS/cuDNN 的 pip 库路径：CTranslate2 启动时要能找到 .so，必须在启动前设好
Environment=LD_LIBRARY_PATH=/data/savawork/voice-service/.venv/lib/python3.12/site-packages/nvidia/cublas/lib:/data/savawork/voice-service/.venv/lib/python3.12/site-packages/nvidia/cudnn/lib
# 启动命令：单 worker（模型常驻显存，多 worker 会重复占显存），只绑内网 8330
ExecStart=/data/savawork/voice-service/.venv/bin/uvicorn app.main:app --host 10.66.0.2 --port 8330 --workers 1
# 崩溃自动重启
Restart=on-failure
# 重启间隔 5 秒，防 wg0 未起时疯狂重试
RestartSec=5

[Install]
# 开机自启
WantedBy=multi-user.target
EOF
systemctl daemon-reload   # 让 systemd 重新读单元文件
systemctl enable --now savawork-asr   # 设开机自启并立即启动
systemctl status savawork-asr --no-pager   # 看状态：应为 active (running)
journalctl -u savawork-asr -n 50 --no-pager   # 看启动日志：模型加载完成、无报错再往下
ss -ltnp | grep ':8330 '   # 确认只监听 10.66.0.2:8330，不是 0.0.0.0:8330
```

systemd 不可用时的临时兜底（nohup 后台守护，同样不许前台
裸跑；恢复 systemd 后停掉它避免双跑占显存）：

```bash
cd /data/savawork/voice-service   # 进代码目录
set -a; source /etc/savawork-asr.env; set +a   # 载入配置与 Key 到当前 shell
# cuBLAS/cuDNN 库路径，启动 Python 前必须设好
export LD_LIBRARY_PATH=$PWD/.venv/lib/python3.12/site-packages/nvidia/cublas/lib:$PWD/.venv/lib/python3.12/site-packages/nvidia/cudnn/lib
nohup .venv/bin/uvicorn app.main:app --host 10.66.0.2 --port 8330 --workers 1 > /data/asr.log 2>&1 &   # 后台守护启动，日志写 /data/asr.log
echo $! > /data/asr.pid   # 记录进程号，停服时按它杀
sleep 5; tail -n 50 /data/asr.log   # 等模型加载，看日志无报错
ss -ltnp | grep ':8330 '   # 确认只监听 10.66.0.2:8330
```

日常运维命令：

```bash
systemctl restart savawork-asr   # 改配置（如切 float16）后重启生效
systemctl stop savawork-asr      # 停语音服务（文字聊天不受影响）
journalctl -u savawork-asr -f    # 实时看日志（只看元数据，日志不记识别正文与录音）
# nohup 兜底形态的停服：kill $(cat /data/asr.pid)
```

## 五、健康检查与最小转写（GPU 机 + 腾讯云各一遍）

GPU 机本机：

```bash
# 健康检查：应返回 status ok 及模型名/精度档位，不带 Key 也可（仅内网可达）
curl -s http://10.66.0.2:8330/health
# 模型列表：带 Key 应返回 savawork-asr；地址形态与三模型一致（/v1 前缀）
curl -s http://10.66.0.2:8330/v1/models -H "Authorization: Bearer $(grep '^ASR_API_KEY=' /etc/savawork-asr.env | cut -d= -f2-)"
# 无 Key 调用应被拒（401），证明鉴权生效
curl -s -o /dev/null -w '%{http_code}\n' http://10.66.0.2:8330/v1/models
```

最小转写用一段真实短录音（自己录一句中文存为 test.wav
传到 GPU 机，测完删除；不要用静音文件冒充通过）：

```bash
# 上传录音转写：file 为音频文件，model 填 savawork-asr，language 不传为自动检测
curl -s http://10.66.0.2:8330/v1/audio/transcriptions \
  -H "Authorization: Bearer $(grep '^ASR_API_KEY=' /etc/savawork-asr.env | cut -d= -f2-)" \
  -F file=@test.wav -F model=savawork-asr
rm -f test.wav   # 测试录音用完即删，不留存
```

验收：返回 JSON 含识别文字 `text`、检测语言 `language`
（中文应为 zh）、音频时长；文字与所说基本一致。

腾讯云主服务机同样验证内网链路（Key 从模型登记或三模型
配置抄，不在命令行历史里留明文时可用环境变量中转）：

```bash
ping -c 3 10.66.0.2   # WireGuard 通 GPU 机
curl -s http://10.66.0.2:8330/health   # 跨机健康检查通，证明 8330 内网可达
curl -s http://127.0.0.1:8000/health   # 主服务健康检查应新增 asr 项且为 ok（代码同步后）
```

## 六、显存实测与精度档位切换

```bash
nvidia-smi   # 记录四服务+MinerU 总占用，与第一节基线对照，差值即语音服务占用
# 只看数字便于记录：已用/总量（MiB）
nvidia-smi --query-gpu=memory.used,memory.total --format=csv
# 看每个进程占多少，确认 savawork-asr 进程在列且量级合理
nvidia-smi --query-compute-apps=pid,used_memory --format=csv
```

实测口径：int8_float16 预期约 1.1～1.8GB，与三模型合计
约 21～22GiB，24G 卡留约 2G 余量。须在三模型都在跑、且
做一次大模型对话与一次转写并发时再测峰值，只测空载不算。
把基线、加载后、并发峰值三个数字回报并同步回
`voice-plan.md` 第三节。

切 float16 提精度（显存充分时，只改配置不改代码）：

```bash
sed -i 's/^ASR_COMPUTE_TYPE=.*/ASR_COMPUTE_TYPE=float16/' /etc/savawork-asr.env   # 改精度档位为 float16
grep '^ASR_COMPUTE_TYPE=' /etc/savawork-asr.env   # 核对已改
systemctl restart savawork-asr   # 重启语音服务加载新档位（约数十秒）
curl -s http://10.66.0.2:8330/health   # 确认恢复 ok 且档位为 float16
nvidia-smi --query-gpu=memory.used,memory.total --format=csv   # 记录 float16 显存（预期约 2.0～2.7GB）
```

切换后用同一测评集对照字错率与并发峰值：余量不足或无
明显精度收益就切回 int8_float16（同法改回并重启）。

## 七、腾讯云主服务配置与模型登记

腾讯云 `~/savawork/server/.env` 加语音运行参数（地址与 Key
走模型登记，不在 .env 重复存 Key，避免两处不一致）：

```bash
# 语音录入运行参数：开关、单次上限、超时、限流（已拍板口径）
# 注释独立成行，不写行尾，避免配置解析把注释当值的一部分
# 语音总开关：false 时入口明示未开通，文字聊天不受影响
VOICE_ENABLED=true
# 单次录音时长上限（秒），到限自动结束转写
VOICE_MAX_SECONDS=120
# 单次录音文件大小上限（MB）
VOICE_MAX_MB=10
# 主服务等转写结果超时（秒），超时明示失败不冒充
VOICE_TIMEOUT_SECONDS=60
# 单用户同时转写数，防滥用占 GPU
VOICE_USER_CONCURRENCY=1
```

填好后按既有方式重启主服务（先 `git pull` 同步含语音接口
的代码），健康检查确认 `asr` 项出现。未登记语音模型时
点麦克风应明示语音未开通，不假装识别。

桌面端管理员登记语音模型（与三模型同口径）：

1. 模型设置 → 添加企业模型，类型选「语音模型」。
2. 名称自拟（如「语音识别 large-v3-turbo」），地址填
   `http://10.66.0.2:8330/v1`，模型名填 `savawork-asr`，
   Key 填与三模型共用的同一个串。
3. 连通测试通过后启用；界面有「可处理公司内部资料」类
   标记时一并标记（语音内容属企业数据，只走自有服务）。
4. 员工账号确认看不到地址与 Key、不能改语音模型，
   与企业模型既有口径一致。

## 八、桌面端验证清单（真机逐项过）

1. 聊天输入框点麦克风：首次弹操作系统授权；开始录音后
   图标变状态、显示时长，再点结束，识别文字追加到输入框
   已有文字之后，不自动发送，可修改后手动发送。
2. 输入框先打几个字再语音：原文字保留，识别文字追加在后。
3. 中文提问、型号专名（如 S7-1200）、中英混说、英文各一句，
   核对识别质量；静音录 5 秒应提示没听清，不编造文字。
4. 录音中点取消：直接丢弃不上传，输入框不变。
5. 录满 120 秒：自动结束并转写；超大小/错格式有明确提示。
6. 本地能力里关麦克风后点入口：提示去设置开启，不静默失败。
7. 停语音服务（`systemctl stop savawork-asr`）后点麦克风：
   明确提示语音不可用，文字聊天正常；重新启动后自动恢复。
8. 录音后查服务端无音频残留：腾讯云主服务与 GPU 机目录
   均无新增音频文件，失败与取消同样无残留。
9. 中英文界面切换：麦克风、录音状态、错误提示文案齐全。
10. 三模型与语音并发：聊天生成中同时语音转写，两边都成功，
    `nvidia-smi` 峰值不溢出（数字记入第六节实测）。

## 九、故障对照

- `Failed to add dependency on #` / `Failed to parse service
  restart specifier` / `Failed to parse sec value`：systemd
  单元或 `EnvironmentFile` 写了行尾注释。systemd 不支持行尾
  注释，注释会被当参数或值的一部分。按第四节新版重写
  `/etc/systemd/system/savawork-asr.service` 与
  `/etc/savawork-asr.env`（注释独立成行；env 重写时 Key 重新
  填三模型同串，旧文件里的 Key 值已被行尾注释污染不要照抄），
  再 `systemctl daemon-reload && systemctl enable --now
  savawork-asr`。

- `ModuleNotFoundError: No module named 'pydantic_settings'`
  （或 starlette 等）：安装清单漏装直接依赖，systemd 会
  反复重启失败。按第二节新版安装命令整条重跑（清单与
  `voice-service/pyproject.toml` 逐项一致、全部锁版，
  走腾讯云镜像），装完 `systemctl restart savawork-asr`
  再查第五节健康检查；不要在服务器上随手装最新版补洞。
- `libcublas.so.12 / libcudnn.so.9 cannot open shared object
  file`：cuBLAS/cuDNN 库路径没设。确认 systemd 单元里
  `LD_LIBRARY_PATH` 指向本 venv 的 nvidia 库目录（第四节），
  且必须在启动 Python 前生效；nohup 形态先 export 再启动。
- `cudaErrorUnsupportedPtxVersion`：ctranslate2 装了 4.6.3+
  （CUDA 12.8 编译、要驱动 570+），本机驱动 560 用不了。
  降回锁版 4.6.2（加 `--reinstall-package`），不要升驱动硬凑。
- `TypeError: open() got an unexpected keyword argument
  'metadata_errors'`：av 装了 19。降回 `av==18.1.1`
  （加 `--reinstall-package`），重启服务再测。
- 启动报模型文件缺失/加载失败：权重没下全或下错格式。
  核对第三节 `model.bin` 约 1.62GB 与小文件齐全，残缺就
  删目录重下；`ASR_MODEL_DIR` 须指向权重目录本身。
- `Cannot assign requested address`（绑 10.66.0.2 失败）：
  WireGuard 没起、wg0 无此 IP。先恢复 wg0 再
  `systemctl restart savawork-asr`，禁止改绑 0.0.0.0 绕过。
- 主服务日志 `POST /api/v1/voice/transcriptions 400`：先看
  桌面端 multipart 字段名。契约与后端固定为 `file`，前端曾
  误写 `audio` 致 2026-12-28 真机转写 400（录音根本没到
  ASR 服务）；已改 `client/desktop/src/renderer/lib/api/voice.ts`
  为 `file` 并加测试断言无 `audio` 字段。字段名无误仍 400
  再查录音为空、格式魔数、超大小/超 120 秒。
- 健康检查与模型列表通、首次转写 ASR 返回 503（主服务
  502）、健康检查 `modelLoaded:false`：模型懒加载失败，
  先看 `journalctl -u savawork-asr` 的「语音转写失败」
  堆栈。2026-12-28 真机根因为代码字段名写错：
  `voice-service/app/engine.py` 引用不存在的
  `asr_model_dir_cache_dir`（配置字段为
  `asr_model_cache_dir`），首次加载必抛 AttributeError
  被入口转 503，与 Key、权重、显存无关；已修复并加
  懒加载回归测试。拉新代码后 `systemctl restart
  savawork-asr` 再录音验证，成功后 `modelLoaded:true`。
  堆栈若为权重缺失/CUDA 库/显存不足，按本节对应条目处置。
- 健康检查通但转写 401：Key 不一致。核对 GPU 机
  `/etc/savawork-asr.env` 与模型登记里填的是同一串，
  改完重启语音服务、重新连通测试。
- 转写 404 或模型不存在：模型名填错。登记与请求都填
  `savawork-asr`，地址带 `/v1` 后缀。
- 转写超时/排队久：先看 `journalctl -u savawork-asr` 与
  `nvidia-smi`，是否与大模型/摘要批处理抢显存或并发占满；
  必要时调小 `ASR_MAX_CONCURRENCY`，不要先改超时冒充解决。
- CUDA out of memory：显存峰值溢出。确认档位是
  int8_float16（float16 余量紧时切回）、单 worker、
  并发不超配置；仍溢出先停摘要批处理再测，并记录峰值。
- 静音出「谢谢观看」类幻觉文字：VAD 静音过滤未生效或
  无语音判定失效，属代码问题回报修复，不要靠改文案掩盖。
- 中文专名识别差：先用测评集量化，再评估企业术语热词
  （initial_prompt）与 float16 对照（第六节），不凭感觉换模型。
- SSH 断开后服务没了：用了前台裸跑。改 systemd 守护
  （第四节），nohup 兜底也要确认进程与 pid 文件都在。
- GPU 关机：语音与三模型一并暂停并明示，不自动改走
  第三方语音 API；开机后 systemd 自动拉起，查健康检查确认。

## 十、升级与回滚

- 升级 faster-whisper/CTranslate2/av/权重任一：先在测试
  环境用真实样本回归（字错率、专名、显存、耗时），再改
  本说明第二节锁版与仓库依赖声明，提交 Git 后部署；
  驱动未升 570+ 前 ctranslate2 不越过 4.6.2。
- 回滚：`systemctl stop savawork-asr` 后按上一版锁版重装
  依赖、权重目录切回上一版、重启并过第五节健康检查；
  语音停服期间文字聊天不受影响，入口明示不可用即可。
