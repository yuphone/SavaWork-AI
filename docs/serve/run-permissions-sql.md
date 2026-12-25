# 执行权限域增量 SQL

前提：本地已提交 Git 并推送，服务器已 git pull。增量文件是 docs/sql/002_permissions.sql，只加两列改注释，不动数据，可重复执行。

## 第一步：服务器拉最新代码

```bash
cd ~/savawork && git pull
ls docs/sql/002_permissions.sql
```

能看到文件再往下。

## 第二步：执行增量 SQL

```bash
cd ~/savawork && mysql -u savawork -p savawork < docs/sql/002_permissions.sql
```

输入数据库密码，无报错输出即成功。

## 第三步：验证

```bash
mysql -u savawork -p savawork -e "SHOW FULL COLUMNS FROM access_requests LIKE 'target_name'; SHOW FULL COLUMNS FROM access_grants LIKE 'target_name';"
```

两张表都应显示 target_name 列，注释为申请目标名称/授权目标名称。

验证通过后告诉 Muse，开始写权限域服务端代码。
