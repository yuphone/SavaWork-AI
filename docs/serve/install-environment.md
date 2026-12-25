# 安装服务端开发环境

目标：在腾讯云服务器上装好 Python 3.12 开发环境。不用 Docker，依赖版本锁死。
前提：两个人事系统已暂时停掉，内存已释放（已用约 297Mi）。

执行方式：SSH 连上服务器，按顺序逐条复制执行，每条执行完看一眼输出再下一条。
遇到报错停下来，把报错发回，不要继续往下执行。

## 第 1 步：安装 uv（Python 环境与依赖管理工具，负责锁版本）

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

## 第 2 步：让 uv 命令生效并验证

```bash
source $HOME/.local/bin/env && uv --version
```

输出类似 `uv 0.x.x` 即成功。

## 第 3 步：安装 Python 3.12（不动系统自带的 3.10）

```bash
uv python install 3.12
```

带宽 1Mbps，这一步可能要几分钟，耐心等它跑完。

## 第 4 步：验证 Python 3.12

```bash
uv python list | grep 3.12
```

能看到 3.12 的一行即成功。

## 第 5 步：建服务端项目目录

```bash
mkdir -p ~/savawork/server && cd ~/savawork/server && pwd
```

## 第 6 步：确认 git 可用（以后同步代码用）

```bash
git --version
```

有版本号即可；如果提示没装，停下来发回报错。

## 完成标志

第 2、4、6 步的输出发回确认，环境就算装好。下一步再建服务端项目骨架和锁依赖版本。
