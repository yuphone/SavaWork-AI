# 验证账号域接口

前提：服务器已 git pull 最新代码，MySQL、Redis 正常，.env 已填。先重启服务端，再逐个验证。

## 第一步：重启服务端

```bash
cd ~/savawork/server && uv run uvicorn app.main:app --host 127.0.0.1 --port 8000
```

保持终端开着，另开终端执行下面验证。启动日志会打印一次性初始化令牌（SETUP_TOKEN 未配置时），记下它，第三步要用。

## 第二步：查初始化状态

```bash
curl http://127.0.0.1:8000/api/v1/setup/status
```

未初始化应返回未初始化状态。

## 第三步：创建首个管理员

把令牌、邮箱、密码、姓名换成自己的：

```bash
curl -X POST http://127.0.0.1:8000/api/v1/setup/admin -H "Content-Type: application/json" -H "X-Client-Platform: desktop" -d '{"setupToken":"第一步日志里的令牌","email":"admin@company.com","password":"换成你的密码","name":"管理员"}'
```

字段名以契约 auth.yaml 为准，如返回校验错误把返回发回来对字段。

## 第四步：登录

```bash
curl -X POST http://127.0.0.1:8000/api/v1/auth/login -H "Content-Type: application/json" -H "X-Client-Platform: desktop" -d '{"email":"admin@company.com","password":"你的密码","deviceName":"开发机"}'
```

返回 access 与 refresh 令牌即成功。令牌不要发到聊天，只说成功或把错误返回发回来。

## 第五步：带令牌查个人信息

```bash
curl http://127.0.0.1:8000/api/v1/me -H "Authorization: Bearer 第四步的access令牌" -H "X-Client-Platform: desktop"
```

返回管理员信息即账号域主流程通。
