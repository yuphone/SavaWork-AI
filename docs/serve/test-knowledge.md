# 验证知识库/资料域接口

前提：增量 SQL `docs/sql/003_knowledge.sql` 已在服务器执行（documents 与 document_versions 的 status 注释含 pending_parse），本地代码已提交 Git、服务器已 git pull。先重启服务端，再逐条验证。测试账号至少三个：管理员、普通员工甲、普通员工乙；甲在某个部门角色里（如销售部门），乙不在。令牌不要发到聊天，只说成功或把错误返回发回来。

地址下面以本机 `http://127.0.0.1:8000` 为例，客户端联调用 `http://118.25.113.146:8000`。每请求带来源端头 `X-Client-Platform: desktop`，登录后带 `Authorization: Bearer <accessToken>`。

**占位符说明（重要）**：下面命令里的 `ADMIN`、`USER_A`、`USER_B` 不是真令牌，要换成各自登录后拿到的真实 accessToken；`ROLE_ID`、`USER_A_ID`、`USER_B_ID`、`DOC_ID` 要换成接口返回的真实 ID（角色 rol_ 开头、员工 usr_ 开头、资料 doc_ 开头，从角色列表、员工列表、上传返回里拿）。直接照抄占位符会返回 401 未登录或 404 不存在，那不是接口坏了。

先在服务器准备两个测试文件：

```bash
cd ~/savawork && echo "报销制度测试内容" > /tmp/报销制度.txt && echo "销售手册测试内容" > /tmp/销售手册.txt
```

## 第一步：重启服务端

```bash
cd ~/savawork/server && uv run uvicorn app.main:app --host 0.0.0.0 --port 8000
```

启动无报错、健康检查 `curl http://127.0.0.1:8000/health` 三项 ok 再往下。

## 上传与列表（管理员）

上传全公司资料，记下返回的 id 为 DOC_ID，status 应为 pending_parse、version 为 1、chunkCount 为 0：

```bash
curl -X POST http://127.0.0.1:8000/api/v1/documents -H "Authorization: Bearer ADMIN" -H "X-Client-Platform: desktop" -F "file=@/tmp/报销制度.txt" -F 'visibility={"type":"company"}' -F "category=制度"
```

- [ ] 不带 visibility 上传返回 400「上传必须选择可见范围」
- [ ] visibility 传 `{"type":"roles","roleIds":[]}` 空名单返回 400
- [ ] visibility 传不存在的角色 ID 返回 400，details 指出问题 ID
- [ ] 同一文件再上传一次成功，两条独立记录（重复允许）
- [ ] 员工令牌调列表/上传/删除返回 403；不带令牌返回 401

列表与分类：

```bash
curl "http://127.0.0.1:8000/api/v1/documents?page=1&pageSize=10" -H "Authorization: Bearer ADMIN" -H "X-Client-Platform: desktop"
curl http://127.0.0.1:8000/api/v1/documents/categories -H "Authorization: Bearer ADMIN" -H "X-Client-Platform: desktop"
```

- [ ] 列表出现刚上传的资料，total 正确；分类列表含「制度」
- [ ] `?status=pending_parse&category=制度&visibilityType=company&keyword=报销` 组合筛选命中
- [ ] pageSize 换 20/30/50/100 都正常

## 可执行文件隔离与大小上限

```bash
cp /bin/ls /tmp/evil.pdf
curl -X POST http://127.0.0.1:8000/api/v1/documents -H "Authorization: Bearer ADMIN" -H "X-Client-Platform: desktop" -F "file=@/tmp/evil.pdf" -F 'visibility={"type":"company"}'
```

- [ ] 改后缀的可执行文件上传成功（格式不限），但查库 `files.quarantined=1`、该资料无 ingestion_tasks 排队任务
- [ ] 对隔离资料调重新处理返回 409「隔离文件不进入解析队列」
- [ ] 陌生格式文件（如 .xyz）可上传，status 为 pending_parse
- [ ] 超过 200MB 的文件返回 400（开发机带宽小，此条可跳过或调小 DOCUMENT_MAX_UPLOAD_MB 后测）

## 四档判权矩阵（详情与下载）

分别上传 roles 档（选甲所在角色 ROLE_ID）、users 档（选甲 USER_A_ID）、admin_only 档资料，记下各自 DOC_ID：

```bash
curl -X POST http://127.0.0.1:8000/api/v1/documents -H "Authorization: Bearer ADMIN" -H "X-Client-Platform: desktop" -F "file=@/tmp/销售手册.txt" -F 'visibility={"type":"roles","roleIds":["ROLE_ID"]}'
curl http://127.0.0.1:8000/api/v1/documents/DOC_ID -H "Authorization: Bearer USER_A" -H "X-Client-Platform: desktop"
curl http://127.0.0.1:8000/api/v1/documents/DOC_ID/download -H "Authorization: Bearer USER_B" -H "X-Client-Platform: desktop" -o /tmp/down.txt
```

- [ ] 全公司资料：甲乙详情 200、下载内容正确
- [ ] roles 档：角色内甲 200，角色外乙详情与下载 404（不暴露存在）
- [ ] users 档：名单内甲 200，名单外乙 404
- [ ] admin_only 档：甲乙 404，管理员 200

## 个人授权叠加

- [ ] 乙对 admin_only 资料提交申请、管理员批准后，乙详情与下载变 200
- [ ] 管理员撤销该授权后，乙立即变回 404
- [ ] 资料删除后批准其待审批申请返回 409「资料已删除，不能批准该申请」

## 改信息、改范围、分类清空

```bash
curl -X PATCH http://127.0.0.1:8000/api/v1/documents/DOC_ID -H "Authorization: Bearer ADMIN" -H "X-Client-Platform: desktop" -H "Content-Type: application/json" -d '{"visibility":{"type":"admin_only"}}'
curl -X PATCH http://127.0.0.1:8000/api/v1/documents/DOC_ID -H "Authorization: Bearer ADMIN" -H "X-Client-Platform: desktop" -H "Content-Type: application/json" -d '{"category":""}'
```

- [ ] 全公司改仅管理员后，员工详情立即变 404（改范围立即生效）
- [ ] 改名成功；名称全空格返回 400
- [ ] category 传空字符串清空、不传不动；改分类后按新分类筛选命中
- [ ] roles 名单增减后判权随之变化；角色被删后该角色员工失去可见

## 更新版本、重新处理、删除

```bash
echo "新版内容" > /tmp/新版制度.md
curl -X PUT http://127.0.0.1:8000/api/v1/documents/DOC_ID/content -H "Authorization: Bearer ADMIN" -H "X-Client-Platform: desktop" -F "file=@/tmp/新版制度.md"
curl -X POST http://127.0.0.1:8000/api/v1/documents/DOC_ID/reprocess -H "Authorization: Bearer ADMIN" -H "X-Client-Platform: desktop"
curl -X DELETE http://127.0.0.1:8000/api/v1/documents/DOC_ID -H "Authorization: Bearer ADMIN" -H "X-Client-Platform: desktop" -i
```

- [ ] 更新版本后 version 加一、名称随新文件变、类型可换、下载下到新文件；查库旧版本行保留
- [ ] 更新不存在的资料返回 404
- [ ] 待解析且已排队的资料重复重新处理返回 409
- [ ] 删除返回 204；删除后列表不出现、详情下载 404、重复删除 404；查库 deleted_at 已打、文件本体仍在存储目录

## 审计与来源端（查库）

- [ ] audit_logs 里上传、改范围、更新版本、删除、下载、拒绝上传各有一条，action 以 knowledge. 开头，含来源端与 IP；隔离文件上传审计 detail 标注 quarantined
- [ ] 分别带 desktop/web/mobile 三种 X-Client-Platform 头上传，返回 platform 与审计一致

## 客户端页面测试清单（前端接完后逐条点）

- [ ] 管理页资料库：列表分页筛选搜索、上传多文件逐个显示成功/失败、必选范围拦截、四档范围与角色/员工多选、分类输入
- [ ] 编辑资料改名改分类改范围、更新版本选文件、重新处理、删除确认框、下载保存文件内容正确
- [ ] 员工账号看不到管理入口
- [ ] 切英文列表不空、文案无塌陷，按钮样式与既有页面一致；加载失败有持久错误条可重新加载
