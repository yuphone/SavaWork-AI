# 安装 Redis 并确认 MySQL

在腾讯云开发机上执行。先检查装没装，已装就跳过安装。MySQL 已在跑，只确认版本不重装。

## 第一步：检查是否已安装

```bash
which redis-server; redis-server --version; mysql --version; systemctl is-active redis-server mysql
```

把输出发回来：redis 有版本号且 active 就不用装，没有再执行下面安装。

## 第二步：安装 Redis（未装才执行）

```bash
sudo apt-get update && sudo apt-get install -y redis-server
```

## 第三步：启动并设开机自启

```bash
sudo systemctl enable --now redis-server
```

## 第四步：验证 Redis

```bash
redis-cli ping && redis-cli info server | grep redis_version
```

返回 PONG 和版本号即成功，输出发回来记版本。MySQL 建库建账号写代码时再做，不动现有库。

## MySQL 8.0 未装时（可移植部署）

检查输出里 mysql 无版本号或不是 8.0 时执行，已装 8.0 跳过：

```bash
sudo apt-get update && sudo apt-get install -y mysql-server
sudo systemctl enable --now mysql
mysql --version
```

版本号为 8.0.x 即成功。建库建账号在服务端初始化时做，不手动改现有库。
