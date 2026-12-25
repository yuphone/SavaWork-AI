# 建库建账号并填配置

前提：MySQL 8.0 已装并运行，服务端已能启动，健康检查 MySQL 为 unavailable。先检查，再建库，不动现有其他库。

## 第一步：检查现有库与账号

```bash
sudo mysql -e "SHOW DATABASES; SELECT user, host FROM mysql.user WHERE user='savawork';"
```

已有 savawork 库和账号就跳过第二步，只填配置。

## 第二步：建库建专用账号

把下面命令里的密码换成自己定的强密码再执行，密码只记在服务器 .env，不要发到聊天或提交 Git：

```bash
sudo mysql -e "CREATE DATABASE IF NOT EXISTS savawork CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci; CREATE USER IF NOT EXISTS 'savawork'@'127.0.0.1' IDENTIFIED BY '换成你的强密码'; GRANT ALL PRIVILEGES ON savawork.* TO 'savawork'@'127.0.0.1'; CREATE USER IF NOT EXISTS 'savawork'@'localhost' IDENTIFIED BY '换成你的强密码'; GRANT ALL PRIVILEGES ON savawork.* TO 'savawork'@'localhost'; FLUSH PRIVILEGES;"
```

## 第三步：填 .env

编辑 ~/savawork/server/.env，至少改这几项：MYSQL_PASSWORD 填第二步的密码，JWT_SECRET_KEY 和 ENCRYPTION_KEY 换成随机长字符串。可用下面命令生成随机串：

```bash
openssl rand -hex 32
```

## 第四步：重启并验证

停掉旧进程后重新启动，再另开终端验证：

```bash
cd ~/savawork/server && uv run uvicorn app.main:app --host 127.0.0.1 --port 8000
curl http://127.0.0.1:8000/health
```

返回 status ok 且 mysql、redis 均 ok 即完成。

## 主机名不匹配时（localhost 与 127.0.0.1）

报错显示客户端被识别为 'savawork'@'localhost' 时，说明只建了 127.0.0.1 账号。本地先行：本文件更新后提交 Git，服务器拉取再执行下面补建（密码与原账号一致，换成自己的）：

```bash
sudo mysql -e "CREATE USER IF NOT EXISTS 'savawork'@'localhost' IDENTIFIED BY '换成你的强密码'; GRANT ALL PRIVILEGES ON savawork.* TO 'savawork'@'localhost'; FLUSH PRIVILEGES;"
```

以后建账号时 127.0.0.1 与 localhost 两个主机名都建，避免连接方式不同导致不匹配。
