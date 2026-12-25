# 验证权限/申请/审批域接口

前提：增量 SQL `docs/sql/002_permissions.sql` 已在服务器执行（target_name 两列已验证），本地代码已提交 Git、服务器已 git pull。先重启服务端，再逐条验证。测试账号至少三个：管理员、普通员工甲、普通员工乙。令牌不要发到聊天，只说成功或把错误返回发回来。

地址下面以本机 `http://127.0.0.1:8000` 为例，客户端联调用 `http://118.25.113.146:8000`。每请求带来源端头 `X-Client-Platform: desktop`，登录后带 `Authorization: Bearer <accessToken>`。先按账号域文档登录管理员，把 accessToken 记为 ADMIN，员工甲、乙同理记为 USER_A、USER_B。

## 第一步：重启服务端

```bash
cd ~/savawork/server && uv run uvicorn app.main:app --host 0.0.0.0 --port 8000
```

启动无报错、健康检查 `curl http://127.0.0.1:8000/health` 三项 ok 再往下。

## 角色（管理员）

新建角色，记下返回的 id 为 ROLE_ID，memberCount 应为 0：

```bash
curl -X POST http://127.0.0.1:8000/api/v1/roles -H "Authorization: Bearer ADMIN" -H "X-Client-Platform: desktop" -H "Content-Type: application/json" -d '{"name":"销售部","description":"销售部门"}'
```

- [ ] 同名再新建返回 409；名称全空格返回 400
- [ ] 员工令牌调 `GET /api/v1/roles` 返回 403；不带令牌返回 401
- [ ] 角色列表出现销售部：`curl http://127.0.0.1:8000/api/v1/roles -H "Authorization: Bearer ADMIN" -H "X-Client-Platform: desktop"`

改名与成员整体替换（USER_A_ID、USER_B_ID 从员工列表拿）：

```bash
curl -X PATCH http://127.0.0.1:8000/api/v1/roles/ROLE_ID -H "Authorization: Bearer ADMIN" -H "X-Client-Platform: desktop" -H "Content-Type: application/json" -d '{"name":"销售一部"}'
curl -X PUT http://127.0.0.1:8000/api/v1/roles/ROLE_ID/members -H "Authorization: Bearer ADMIN" -H "X-Client-Platform: desktop" -H "Content-Type: application/json" -d '{"userIds":["USER_A_ID","USER_B_ID"]}'
```

- [ ] 改成已有角色名 409；改不存在的角色 404
- [ ] 加入甲乙后 memberCount 为 2；再提交只含甲，乙被移出；空数组 `{"userIds":[]}` 清空
- [ ] 提交不存在的 userId 整单 400，details 指出问题 ID 且成员不变；提交已停用员工同样 400
- [ ] 移出后再加回成功（复活旧行不报错）

删除角色：

```bash
curl -X DELETE http://127.0.0.1:8000/api/v1/roles/ROLE_ID -H "Authorization: Bearer ADMIN" -H "X-Client-Platform: desktop" -i
```

- [ ] 有成员也允许删，返回 204，列表里该角色消失；删不存在的角色 404
- [ ] 删除后同名新建成功（只对未删除判重）

## 员工管理（管理员）

建号，记下返回 id，员工用初始密码登录应能进且 mustChangePassword 为 true：

```bash
curl -X POST http://127.0.0.1:8000/api/v1/admin/users -H "Authorization: Bearer ADMIN" -H "X-Client-Platform: desktop" -H "Content-Type: application/json" -d '{"email":"staff@company.com","name":"新员工","password":"初始密码至少8位","role":"employee","roleIds":["ROLE_ID"]}'
```

- [ ] 邮箱重复建号 409；roleIds 含无效角色整单 400
- [ ] 新员工登录返回 user.mustChangePassword=true；改密码后重新登录为 false；个人信息 `GET /api/v1/me` 也带该字段

员工列表筛选分页：

```bash
curl "http://127.0.0.1:8000/api/v1/admin/users?status=active&roleId=ROLE_ID&keyword=staff&page=1&pageSize=10" -H "Authorization: Bearer ADMIN" -H "X-Client-Platform: desktop"
```

- [ ] status、roleId、keyword 筛选与分页 total/page/pageSize 正确；已注销账号不在列表里；停用账号以 disabled 显示

修改员工（把别人设为管理员就在这里传 role=admin）：

```bash
curl -X PATCH http://127.0.0.1:8000/api/v1/admin/users/USER_ID -H "Authorization: Bearer ADMIN" -H "X-Client-Platform: desktop" -H "Content-Type: application/json" -d '{"name":"新姓名","role":"admin","roleIds":["ROLE_ID"]}'
```

- [ ] 改姓名、系统身份、部门角色成功，roleIds 整体替换
- [ ] 唯一管理员把自己降为 employee 返回 409；先把别人设为管理员后降级成功（系统可多管理员）

停用与恢复：

```bash
curl -X POST http://127.0.0.1:8000/api/v1/admin/users/USER_ID/disable -H "Authorization: Bearer ADMIN" -H "X-Client-Platform: desktop"
curl -X POST http://127.0.0.1:8000/api/v1/admin/users/USER_ID/enable -H "Authorization: Bearer ADMIN" -H "X-Client-Platform: desktop"
```

- [ ] 停用后该员工立即不能登录、已登录设备下一次请求 401；恢复后原密码能重新登录，部门角色与个人授权原样保留
- [ ] 停用唯一管理员（自己）409；有第二个管理员后可停用自己
- [ ] 角色 memberCount 计入停用员工

## 申请、审批、授权

员工甲提交申请，记下返回 id 为 REQ_ID，状态 pending：

```bash
curl -X POST http://127.0.0.1:8000/api/v1/access-requests -H "Authorization: Bearer USER_A" -H "X-Client-Platform: desktop" -H "Content-Type: application/json" -d '{"targetType":"document","targetName":"销售价格表.xlsx","reason":"给客户报价需要"}'
```

- [ ] 同对象重复提交 409；理由为空或全空格 400
- [ ] 我的申请能看到 pending，员工乙看不到甲的申请：`curl "http://127.0.0.1:8000/api/v1/access-requests/mine?page=1&pageSize=10" -H "Authorization: Bearer USER_A" -H "X-Client-Platform: desktop"`
- [ ] 管理员待审批列表能看到该申请（status 缺省 pending）：`curl "http://127.0.0.1:8000/api/v1/admin/access-requests" -H "Authorization: Bearer ADMIN" -H "X-Client-Platform: desktop"`
- [ ] 员工调管理员审批接口 403

批准选 30 天（不传请求体或 validDays 为空为长期）：

```bash
curl -X POST http://127.0.0.1:8000/api/v1/admin/access-requests/REQ_ID/approve -H "Authorization: Bearer ADMIN" -H "X-Client-Platform: desktop" -H "Content-Type: application/json" -d '{"validDays":30}'
```

- [ ] 申请变 approved 带 validDays=30 与 expiresAt（批准时刻加 30 天）；validDays 传 15 返回 400
- [ ] 授权列表出现 active 授权：`curl "http://127.0.0.1:8000/api/v1/admin/grants?status=active" -H "Authorization: Bearer ADMIN" -H "X-Client-Platform: desktop"`
- [ ] 已批准申请再批准或驳回 409

驳回须填理由，申请人在我的申请里看到 rejectReason：

```bash
curl -X POST http://127.0.0.1:8000/api/v1/admin/access-requests/REQ_ID/reject -H "Authorization: Bearer ADMIN" -H "X-Client-Platform: desktop" -H "Content-Type: application/json" -d '{"reason":"该资料仅财务可见"}'
```

- [ ] 驳回不填理由 400；填理由后状态 rejected

撤销授权，记下授权列表里的 id 为 GRANT_ID：

```bash
curl -X DELETE http://127.0.0.1:8000/api/v1/admin/grants/GRANT_ID -H "Authorization: Bearer ADMIN" -H "X-Client-Platform: desktop" -i
```

- [ ] 返回 204，授权列表该条状态变 revoked，按 status=revoked 能查到
- [ ] 再撤销同一授权 409；撤销不存在的授权 404
- [ ] 把一条授权 expires_at 改到过去（测试库手动改）后列表显示 expired、按 expired 筛选能查到，再撤销它 409

## 通用核对（查库）

```bash
mysql -u savawork -p savawork -e "SELECT action, platform, target_type FROM audit_logs WHERE action LIKE 'permissions.%' ORDER BY created_at DESC LIMIT 20;"
mysql -u savawork -p savawork -e "SELECT type, title FROM notifications ORDER BY created_at DESC LIMIT 20;"
```

- [ ] 每个写操作在 audit_logs 有记录，含操作人、来源端 desktop、IP；动作名 permissions. 前缀
- [ ] 提交申请给管理员、批准/驳回给申请人、撤销给被授权人，notifications 有对应记录且接收人正确
- [ ] 删除角色、撤销授权后数据库记录仍在（deleted_at/revoked_at 有值），界面看不到已删角色

## 客户端页面测试清单（前端接完后逐条点）

- [ ] 管理页管人：角色列表/新建/改名/删除确认框提示成员人数/设置成员多选整体替换，成员列表停用员工单独标停用
- [ ] 管理页管人：员工列表分页搜索筛选、创建员工表单、多选部门角色、系统身份切换（设管理员在此处）、离职/恢复确认框、唯一管理员 409 提示服务端 message
- [ ] 管理页权限审批：待审批列表状态筛选分页、批准有效期 7/30/90 天/长期、驳回理由必填、授权列表状态筛选与撤销
- [ ] 我的申请页：只看自己进度与结果文案，无主动提交表单
- [ ] 管理员建号员工首次登录弹强制改密，改完进主界面
- [ ] 中英文切换后管人、审批、我的申请文案无塌陷，按钮样式与既有页面一致
