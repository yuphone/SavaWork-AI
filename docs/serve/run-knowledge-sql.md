# 执行知识库域增量 SQL

前提：本地已提交 Git 并推送，服务器已 git pull。增量文件是 docs/sql/003_knowledge.sql，只改 documents 与 document_versions 两处 status 列注释（加 pending_parse 待解析），不动数据，可重复执行。

## 第一步：服务器拉最新代码

```bash
cd ~/savawork && git pull
ls docs/sql/003_knowledge.sql
```

能看到文件再往下。

## 第二步：执行增量 SQL

```bash
cd ~/savawork && mysql -u savawork -p savawork < docs/sql/003_knowledge.sql
```

输入数据库密码，无报错输出即成功。

## 第三步：验证

```bash
mysql -u savawork -p savawork -e "SHOW FULL COLUMNS FROM documents LIKE 'status'; SHOW FULL COLUMNS FROM document_versions LIKE 'status';"
```

两张表的 status 列注释都应含 pending_parse待解析。

验证通过后告诉 Muse，开始写知识库域服务端代码。
