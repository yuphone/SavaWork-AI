# 验证模型/设置域接口

前提：增量 SQL `docs/sql/004_models.sql` 已在服务器执行（enterprise_settings 有 company_name、allow_personal_model 两列），本地代码已提交 Git、服务器已 git pull，且已按 `docs/serve/config-encryption-key.md` 配好 ENCRYPTION_KEY 再重启服务端。测试账号至少两个：管理员、普通员工甲。令牌与真实 API Key 不要发到聊天，只说成功或把错误返回发回来（错误返回里不应出现 Key，如出现立即停下反馈）。

地址下面以本机 `http://127.0.0.1:8000` 为例，客户端联调用 `http://118.25.113.146:8000`。每请求带来源端头 `X-Client-Platform: desktop`，登录后带 `Authorization: Bearer <accessToken>`。

**占位符说明（重要）**：下面命令里的 `ADMIN`、`USER_A` 不是真令牌，要换成各自登录后拿到的真实 accessToken；`MODEL_ID`、`PERSONAL_MODEL_ID` 要换成接口返回的真实模型 ID（mdl_ 开头，从添加返回或模型列表里拿）；`你的模型地址`、`你的模型名`、`你的APIKey` 换成真实模型服务信息。直接照抄占位符会返回 401 未登录或 404 不存在，那不是接口坏了。

## 第一步：重启服务端

先确认 ENCRYPTION_KEY 已配（见 config-encryption-key.md），再启动：

```bash
cd ~/savawork/server && uv run uvicorn app.main:app --host 0.0.0.0 --port 8000
curl http://127.0.0.1:8000/health
```

- [ ] 未配 ENCRYPTION_KEY 时启动失败且日志写清缺 ENCRYPTION_KEY；配好后启动正常、健康检查三项 ok

## 企业模型（管理员）

添加第一个企业模型，记下返回的 id 为 MODEL_ID，isDefault 应为 true（首个自动默认），出参不带 Key：

```bash
curl -X POST http://127.0.0.1:8000/api/v1/admin/models -H "Authorization: Bearer ADMIN" -H "X-Client-Platform: desktop" -H "Content-Type: application/json" -d '{"name":"企业模型一","modelName":"你的模型名","baseUrl":"你的模型地址","apiKey":"你的APIKey","supportsDeepThinking":false}'
curl http://127.0.0.1:8000/api/v1/admin/models -H "Authorization: Bearer ADMIN" -H "X-Client-Platform: desktop"
curl http://127.0.0.1:8000/api/v1/models -H "Authorization: Bearer USER_A" -H "X-Client-Platform: desktop"
```

- [ ] 同名再添加返回 409；员工令牌添加企业模型 403；不带令牌 401
- [ ] 管理员列表带 baseUrl；员工列表企业模型不带 baseUrl；两边出参都没有 Key 明文与密文
- [ ] 查库 `models.api_key_encrypted` 为带 v1: 前缀的密文，不是明文；无 Key 模型该列为空
- [ ] 再添加第二个模型，设默认后旧默认自动取消，员工列表默认排第一
- [ ] 停用默认模型后自动顺延下一个启用模型为默认；停用模型设默认 409
- [ ] 删默认模型 409 提示先指定新默认；先设新默认再删旧的成功 204，列表消失
- [ ] 修改模型 Key 不传不改、传新 Key 更换、传空字符串清除；无 Key 本地模型可添加
- [ ] 停用企业模型后员工列表消失，管理员列表仍可见并可重新启用

```bash
curl -X PUT http://127.0.0.1:8000/api/v1/admin/models/MODEL_ID/default -H "Authorization: Bearer ADMIN" -H "X-Client-Platform: desktop"
curl -X PATCH http://127.0.0.1:8000/api/v1/admin/models/MODEL_ID -H "Authorization: Bearer ADMIN" -H "X-Client-Platform: desktop" -H "Content-Type: application/json" -d '{"enabled":false}'
curl -X DELETE http://127.0.0.1:8000/api/v1/admin/models/MODEL_ID -H "Authorization: Bearer ADMIN" -H "X-Client-Platform: desktop"
```

## 连通测试

```bash
curl -X POST http://127.0.0.1:8000/api/v1/admin/models/test -H "Authorization: Bearer ADMIN" -H "X-Client-Platform: desktop" -H "Content-Type: application/json" -d '{"name":"测试","modelName":"你的模型名","baseUrl":"你的模型地址","apiKey":"你的APIKey"}'
```

- [ ] 正确地址、Key、模型名返回 ok=true 与 latencyMs；测试不落库，列表不新增
- [ ] 错 Key、错地址、错模型名、超时分别返回 ok=false 与归类人话原因，不透传服务商原始响应、不回显 Key
- [ ] 管理员测内网地址可通（私有化部署）；员工个人模型测内网或 http 地址被拒

## 个人模型（员工甲）

```bash
curl -X POST http://127.0.0.1:8000/api/v1/me/models -H "Authorization: Bearer USER_A" -H "X-Client-Platform: desktop" -H "Content-Type: application/json" -d '{"name":"我的模型","modelName":"你的模型名","baseUrl":"https://你的公网模型地址","apiKey":"你的APIKey"}'
```

记下返回 id 为 PERSONAL_MODEL_ID。

- [ ] 添加后只有本人列表可见，管理员与他人列表没有；改删他人的 404
- [ ] 填内网地址或 http 地址被拒，公网 https 通过；同名再添加 409
- [ ] 修改名称、地址、Key（不传不改、空串清除）成功；删除成功 204
- [ ] 企业开关 allowPersonalModels 关闭后新增返回 403、已有个人模型不再下发；重新打开恢复

## 个人记忆文本框

```bash
curl http://127.0.0.1:8000/api/v1/me/memory -H "Authorization: Bearer USER_A" -H "X-Client-Platform: desktop"
curl -X PUT http://127.0.0.1:8000/api/v1/me/memory -H "Authorization: Bearer USER_A" -H "X-Client-Platform: desktop" -H "Content-Type: application/json" -d '{"content":"第一行记忆\n第二行记忆"}'
```

- [ ] 无记录 GET 返回空字符串；PUT 保存后 GET 读回一致；空字符串清空
- [ ] memoryEnabled 关闭时保存非空返回 409 提示先开启，清空仍允许；关闭不删已有内容

## 个人设置与企业设置

```bash
curl http://127.0.0.1:8000/api/v1/me/settings -H "Authorization: Bearer USER_A" -H "X-Client-Platform: desktop"
curl -X PUT http://127.0.0.1:8000/api/v1/me/settings -H "Authorization: Bearer USER_A" -H "X-Client-Platform: desktop" -H "Content-Type: application/json" -d '{"defaultModelId":"MODEL_ID"}'
curl http://127.0.0.1:8000/api/v1/admin/settings -H "Authorization: Bearer ADMIN" -H "X-Client-Platform: desktop"
curl -X PUT http://127.0.0.1:8000/api/v1/admin/settings -H "Authorization: Bearer ADMIN" -H "X-Client-Platform: desktop" -H "Content-Type: application/json" -d '{"companyName":"测试企业","allowSelfRegister":false}'
```

- [ ] 个人设置默认值正确；只传一个字段其余不变；defaultModelId 传他人模型 400、传空字符串清除回落企业默认
- [ ] 企业设置默认值正确；关自注册后注册接口立即拒绝、管理员建号不受影响；改回打开恢复
- [ ] 审计查库：模型增删改、设默认、企业设置变更各一条 models. 前缀记录，含来源端与 IP，detail 无 Key

## 客户端页面逐条点

- [ ] 设置页模型列表与聊天输入框模型下拉同一份数据，添加/编辑/删除后下拉同步，Key 留空不改
- [ ] 测试连通按钮成功与失败提示人话，失败不保存也能改完再测
- [ ] 管理页企业模型全量含停用，设默认、停用、删除默认被拦提示服务端 message
- [ ] 管理页企业设置保存后员工自注册行为随之变化，个人模型开关关闭后设置页隐藏添加入口
- [ ] 个人记忆文本框编辑保存、清空、memoryEnabled 开关保存后刷新仍在，关闭时保存非空被提示
- [ ] 个人设置默认模型与通知开关保存后刷新仍在
- [ ] 中英文切换后模型、记忆、设置文案无塌陷，按钮样式与既有页面一致，切语言列表不空

## 复测清单（个人模型加固、公开设置、偏好同步）

### 个人模型内网与 http 拒绝（不分管理员与员工）

管理员与员工甲各测一遍：用各自令牌调个人模型接口，下面地址逐个填，都应返回 400 且模型列表无新增；企业模型管理员填内网仍可保存（口径不变）。

```bash
curl -X POST http://127.0.0.1:8000/api/v1/me/models -H "Authorization: Bearer USER_A" -H "X-Client-Platform: desktop" -H "Content-Type: application/json" -d '{"name":"复测","modelName":"你的模型名","baseUrl":"http://192.168.1.1/v1"}'
curl -X POST http://127.0.0.1:8000/api/v1/me/models -H "Authorization: Bearer USER_A" -H "X-Client-Platform: desktop" -H "Content-Type: application/json" -d '{"name":"复测","modelName":"你的模型名","baseUrl":"https://192.168.1.1/v1"}'
curl -X POST http://127.0.0.1:8000/api/v1/me/models -H "Authorization: Bearer USER_A" -H "X-Client-Platform: desktop" -H "Content-Type: application/json" -d '{"name":"复测","modelName":"你的模型名","baseUrl":"https://localhost/v1"}'
curl -X POST http://127.0.0.1:8000/api/v1/me/models -H "Authorization: Bearer USER_A" -H "X-Client-Platform: desktop" -H "Content-Type: application/json" -d '{"name":"复测","modelName":"你的模型名","baseUrl":"https://foo.local/v1"}'
curl -X POST http://127.0.0.1:8000/api/v1/me/models -H "Authorization: Bearer USER_A" -H "X-Client-Platform: desktop" -H "Content-Type: application/json" -d '{"name":"复测","modelName":"你的模型名","baseUrl":"https://10.0.0.1/v1"}'
```

- [ ] 上面五种地址新建个人模型均 400，提示个人模型只许公网 https；管理员令牌调 /me/models 同样被拒
- [ ] 修改已有个人模型地址为内网或 http（PATCH /me/models/PERSONAL_MODEL_ID）同样 400，原地址不变
- [ ] 个人模型连通测试（POST /me/models/test）填内网或 http 同样 400，不发请求
- [ ] 公网 https 个人模型仍可正常添加；管理员企业模型填内网地址仍可保存与测试

### 关自注册后登录页隐藏注册入口

```bash
curl http://127.0.0.1:8000/api/v1/public/settings -H "X-Client-Platform: desktop"
curl -X PUT http://127.0.0.1:8000/api/v1/admin/settings -H "Authorization: Bearer ADMIN" -H "X-Client-Platform: desktop" -H "Content-Type: application/json" -d '{"allowSelfRegister":false}'
curl http://127.0.0.1:8000/api/v1/public/settings -H "X-Client-Platform: desktop"
```

- [ ] 不带令牌 GET /public/settings 成功，只返回 companyName 与 allowSelfRegister 两字段，无其他企业设置
- [ ] 关自注册后 allowSelfRegister 为 false，登录页隐藏注册入口、企业名称正常展示；注册接口仍拒绝，管理员建号不受影响
- [ ] 改回 allowSelfRegister=true 后登录页注册入口恢复

### 个人偏好默认模型同步聊天

- [ ] 个人设置里选定默认模型保存后，新开聊天会话输入框模型下拉默认选中该模型
- [ ] 改选另一个默认模型或清除偏好（传空字符串）后，聊天下拉随之切换或回落企业默认
- [ ] 刷新页面或重启客户端后偏好仍在，聊天下拉选中与个人设置一致

### 待测标注

- [ ] 【待测·暂无环境】企业私有部署模型只读徽标：设置页企业模型只读展示与来源徽标（不可编辑、不可删除）暂无私有部署环境无法测，后续有环境再测，本轮不算通过也不算失败
