# 执行模型/设置域增量 SQL

前提：本地已提交 Git 并推送，服务器已 git pull。增量文件是 docs/sql/004_models.sql，给 enterprise_settings 加 company_name（企业名称）与 allow_personal_model（个人模型开关，默认开）两列，并对齐 models、personal_memories、user_settings、enterprise_settings 相关注释，不动已有数据，可重复执行。

## 第一步：服务器拉最新代码

```bash
cd ~/savawork && git pull
ls docs/sql/004_models.sql
```

能看到文件再往下。

## 第二步：执行增量 SQL

```bash
cd ~/savawork && mysql -u savawork -p savawork < docs/sql/004_models.sql
```

输入数据库密码，无报错输出即成功。

## 第三步：验证

```bash
mysql -u savawork -p savawork -e "SHOW FULL COLUMNS FROM enterprise_settings; SHOW FULL COLUMNS FROM models LIKE 'provider'; SHOW FULL COLUMNS FROM personal_memories LIKE 'content';"
```

enterprise_settings 应有 company_name 与 allow_personal_model 两列，后者默认值为 1；models.provider 注释应含只支持 OpenAI 兼容协议；personal_memories.content 注释应含记忆整段文本。

验证通过后告诉 Muse，开始写模型/设置域服务端代码。另注意：服务端启动前须在服务器 .env 配置 ENCRYPTION_KEY 加密主密钥，未配置启动即失败，生成与备份方法见后续部署文档。
