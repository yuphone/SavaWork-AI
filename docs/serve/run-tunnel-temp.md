# 临时：从头重启清单（2026-12-27）

## 第一步：Mac 提交推送

提交 mineru-service/app/mineru_client.py 冒号修复并推送。

## 第二步：GPU 机拉代码（加速通道）

```bash
cd /data/savawork && git pull --ff-only
```

## 第三步：GPU 机启动本体（终端保持开启）

```bash
cd /data/savawork/mineru-service && bash scripts/start-mineru.sh
```

## 第四步：GPU 机启动适配层（新终端，保持开启）

```bash
cd /data/savawork/mineru-service && .venv/bin/uvicorn app.main:app --host 10.66.0.2 --port 8200
```

## 第五步：腾讯云启动主服务（终端保持开启）

```bash
cd ~/savawork/server && .venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000
```

## 第六步：腾讯云健康检查

```bash
curl -s http://127.0.0.1:8000/health; echo
```

## 第七步：桌面端整份重新解析三菱手册

可编程控制器MELSEC Q系列 C语言控制器模块用户手册(硬件设计:功能解说篇).pdf
