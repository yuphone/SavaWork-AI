# 暂时停掉服务器上的测试服务

目的：腾出内存给随应AI服务端。只是暂时停掉，不删除、不卸载，随时能恢复。

## 第一步：先看清每个端口跑的是什么（只查不改）

SSH 连上服务器，复制执行下面整条，把输出发回：

```bash
sudo ss -tlnp; echo ---内存占用前15---; ps aux --sort=-%mem | head -16; echo ---系统服务---; systemctl list-units --type=service --state=running --no-pager; echo ---pm2---; pm2 list 2>/dev/null || echo 没装pm2
```

重点看 80、8080、8081、8082、8083、8181、9800 这几个端口对应的进程名和启动命令。
22 是 SSH、3306 是本机 MySQL，这两个先不动。

## 第二步：确认后再停（等看过第一步结果再执行）

根据第一步结果，对要停的测试服务逐个执行，二选一：

系统服务方式（systemctl 管理的）：

```bash
sudo systemctl stop 服务名
```

pm2 方式（Node 测试服务常见）：

```bash
pm2 stop 进程名
```

注意：

- 只用 `stop`，不要用 `disable`（那是禁止开机启动），更不要删除文件。
- 停完执行 `free -h` 看内存释放了多少，截图发回确认。

## 恢复方法（以后要恢复时）

```bash
sudo systemctl start 服务名
# 或
pm2 start 进程名
```

## 本次执行（2026-12-25 已确认）

第一步结果：8080 为人事系统测试环境 `yanhu-hr@test`（约 219MB），8181 为正式环境 `yanhu-hr@prod`（约 236MB）；80/8081/8082/8083 为 nginx 转发，9800 为 monitor-server 监控，3306 为 MySQL。本次只停两个人事系统，nginx、监控、MySQL 不动。

停掉两个人事系统（暂时停，不删除）：

```bash
sudo systemctl stop yanhu-hr@prod yanhu-hr@test
```

停完验证（状态应为 inactive，内存应明显释放，8080/8181 不再监听）：

```bash
systemctl is-active yanhu-hr@prod yanhu-hr@test; free -h; ss -tln | grep -E '8080|8181' || echo 两个端口已释放
```

恢复时执行：

```bash
sudo systemctl start yanhu-hr@prod yanhu-hr@test
```
