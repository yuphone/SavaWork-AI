# 配置加密主密钥 ENCRYPTION_KEY

前提：增量 SQL `docs/sql/004_models.sql` 已在服务器执行，模型/设置域代码已提交 Git、服务器已 git pull。**先配主密钥，再重启服务端**：主密钥未配置或格式非法时服务端启动直接失败（日志写清缺 ENCRYPTION_KEY），这是故意的安全口径，不带病运行、不静默存明文。

主密钥用来加密模型 API Key（企业与个人）后存数据库。真实密钥只填服务器 `.env`，不进 Git、不入库、不写文档、不发聊天。

## 第一步：检查当前配置

```bash
grep -E '^ENCRYPTION_KEY=' ~/savawork/server/.env || echo "未配置 ENCRYPTION_KEY"
```

没有这一行或等号后面为空，说明还没配，服务端起不来。

## 第二步：生成主密钥

在服务器上执行（用项目已锁定的 cryptography 生成 Fernet 密钥，32 字节 urlsafe base64）：

```bash
cd ~/savawork/server && uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

输出一串以 `=` 结尾的字符，这就是主密钥。**不要把输出发到聊天或贴进任何文档。**

## 第三步：填 .env

编辑 `~/savawork/server/.env`，补一行（等号后面换成上一步生成的那串）：

```bash
ENCRYPTION_KEY=上一步生成的密钥
```

.env 里已有这一行就只改等号后面的值，不要重复加两行。

## 第四步：重启服务端并验证

```bash
cd ~/savawork/server && uv run uvicorn app.main:app --host 0.0.0.0 --port 8000
curl http://127.0.0.1:8000/health
```

启动无报错、健康检查三项 ok，说明主密钥配置正确。启动报 ENCRYPTION_KEY 相关错误，就是没配或格式不对，回到第二步重新生成、第三步核对有没有多复制空格或换行。

## 备份与丢失后果（重要）

- 主密钥必须备份，且与数据库备份**分开存放**：数据库备份里只有 Key 密文，没有主密钥解不开；两者凑齐才等于明文。
- 主密钥丢失：已存的全部模型 Key 不可恢复，只能重新生成主密钥、逐个模型重填 Key。没有找回办法。
- 主密钥泄露：等于全部模型 Key 泄露，须换主密钥并逐个更换模型 Key。
- 不要为了省事把主密钥写进代码、文档、聊天或 Git；.env 不进 Git，模板 `.env.example` 里只有占位说明。
