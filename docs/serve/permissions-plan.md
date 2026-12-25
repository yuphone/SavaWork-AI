# 权限/申请/审批域实现说明

先文档后代码：本文档评审确认后再动代码。契约与建表已先行，本文档写清怎么实现、哪里对不上要先补、前端怎么接、怎么测。

依据文件：

- 接口契约：`docs/api/paths/permissions.yaml`（14 个路径、17 个接口）
- 建表 SQL：`docs/sql/001_init.sql` 第 133 行 `roles`、第 147 行 `role_members`、第 162 行 `access_requests`、第 184 行 `access_grants`，及第 27 行 `users`、第 731 行 `audit_logs`、第 757 行 `notifications`
- 服务端骨架：`server/app/modules/permissions/` 四文件目前为空占位，路由已在 `server/app/main.py` 挂到 `/api/v1`
- 账号域已实现代码：`server/app/modules/auth/`（router 接口层、service 业务层、models 数据层、schemas 出入参），本域照同一分层写
- 前端现状：`client/desktop/src/renderer/features/admin/AdminPage.vue`（管人、权限审批子页面）、`features/applications/ApplicationsPage.vue`（我的申请），目前全部是演示数据

## 一、目标与范围

本域解决四件事：

1. 部门角色：管理员自建角色（如销售部、财务部），把员工放进角色。以后知识库资料可见范围选的就是这些角色，本域先把角色和成员关系做实。
2. 员工管理：管理员看员工列表、建号、改姓名/系统身份/部门角色、停用（离职）、恢复。
3. 权限申请与审批：员工申请查看无权对象（资料/数据库/其他），管理员批准（选有效期）或驳回（填理由）。
4. 个人授权：批准产生的授权可查、可撤销、到期自动失效。

不在本域范围：资料本身的可见范围设置与检索过滤（知识库域）、问答时无权内容不进上下文（聊天域）、通知的推送流与角标（通知域，本域只写通知记录，见业务规则第 12 条）、审计日志查询页面（管理统计域，本域只写审计）。

系统身份与部门角色是两回事，不要混：

- 系统身份固定两种，`admin` 管理员 / `employee` 员工，存在 `users.role`，决定能不能进管理功能。
- 部门角色管理员自建，一个员工可属多个部门角色，存在 `roles` + `role_members`，决定能看哪些资料。

## 二、接口清单

全部挂 `/api/v1`，成功直接返回数据，出错统一 Error（code/message/requestId/details），字段小驼峰，ID 字符串，时间 ISO 8601 带时区。列表页码分页：page 从 1 开始，pageSize 可选 10/20/30/50/100 默认 10，响应 items/total/page/pageSize。

| 方法 | 路径 | 权限 | 说明 | 成功响应 |
| --- | --- | --- | --- | --- |
| GET | /roles | 管理员 | 角色列表，含成员人数 | 200 {items: Role[]} |
| POST | /roles | 管理员 | 新建角色，名称企业内唯一 | 201 Role；重名 409 |
| PATCH | /roles/{roleId} | 管理员 | 改角色名/说明 | 200 Role；不存在 404 |
| DELETE | /roles/{roleId} | 管理员 | 逻辑删除角色 | 204；不存在 404 |
| PUT | /roles/{roleId}/members | 管理员 | 整体替换角色成员（userIds 可为空数组清空） | 200 Role |
| GET | /admin/users | 管理员 | 员工列表，支持 status、roleId 筛选与 keyword 姓名邮箱搜索，分页 | 200 分页 AdminUser |
| POST | /admin/users | 管理员 | 管理员建号，初始密码首次登录强制改密 | 201 AdminUser；邮箱已注册 409 |
| PATCH | /admin/users/{userId} | 管理员 | 改姓名、系统身份、部门角色（roleIds 整体替换） | 200 AdminUser；降级唯一管理员 409 |
| POST | /admin/users/{userId}/disable | 管理员 | 停用员工，立即不能登录、全部令牌失效 | 200 AdminUser；停用唯一管理员 409 |
| POST | /admin/users/{userId}/enable | 管理员 | 恢复员工账号 | 200 AdminUser |
| POST | /access-requests | 登录员工 | 提交权限申请 | 201 AccessRequest；已有相同对象待审批申请 409 |
| GET | /access-requests/mine | 登录员工 | 我的申请，可按 status 筛选，分页 | 200 分页 AccessRequest |
| GET | /admin/access-requests | 管理员 | 申请列表，status 缺省 pending，分页 | 200 分页 AccessRequest |
| POST | /admin/access-requests/{requestId}/approve | 管理员 | 批准，validDays 可选 7/30/90，不传长期 | 200 AccessRequest；已处理 409 |
| POST | /admin/access-requests/{requestId}/reject | 管理员 | 驳回，reason 必填 | 200 AccessRequest；已处理 409 |
| GET | /admin/grants | 管理员 | 个人授权列表，可按 status（active/expired/revoked）筛选，分页 | 200 分页 Grant |
| DELETE | /admin/grants/{grantId} | 管理员 | 撤销个人授权，立即生效 | 204；不存在 404 |

鉴权口径：未登录或令牌无效 401；已登录但不是管理员调管理员接口 403。复用账号域 `get_current_user` 依赖（校验 access 令牌、用户停用或注销即 401），本域再加一层管理员校验依赖。

主要出参结构（契约 schema）：

- Role：id、name、description、memberCount、createdAt
- AdminUser：id、email、name、role（admin/employee）、status（active/disabled）、roleIds、registeredPlatform、lastActiveAt（从未登录省略）、createdAt
- AccessRequest：id、applicant{id,name}、targetType（document/database/other）、documentId、targetName、reason、status（pending/approved/rejected）、validDays、expiresAt、rejectReason、reviewedBy、reviewedAt、createdAt、platform
- Grant：id、user{id,name}、targetType、documentId、targetName、status（active/expired/revoked）、grantedAt、expiresAt

## 三、业务规则逐条

### 角色

1. 角色名称企业内唯一，只在未删除角色里判重；重名新建或改名返回 409。名称去首尾空格后判空，空名 400。库表 `roles.name` 只有普通索引，唯一性在业务层校验。
2. 删除角色是逻辑删除（打 deleted_at），不物理删。有成员也允许删：成员关系一并逻辑删除，成员立即失去该角色带来的资料可见权限；以后引用该角色的资料范围记录保留但不再匹配任何人。前端删除前弹确认框并提示当前成员人数。
3. 设置成员是整体替换：提交的 userIds 为准，新增的加入、没提交的移出、空数组清空。userIds 里有不存在、已注销或已停用的员工，整单 400 并在 details 里指出哪个 ID 有问题，不做一半。重复 ID 去重。
4. 成员关系移出后又加回：`role_members` 唯一键是 (role_id, user_id) 不含 deleted_at，旧行逻辑删除后重新插入会撞唯一键。实现上加回时复活旧行（清 deleted_at、更新来源端与时间），不新插一行。
5. memberCount 只数未删除成员关系，且成员账号未注销；停用员工计入成员数，成员列表分类展示停用状态（已拍板，见第九节第 5 条）。

### 员工管理

6. 管理员建号：邮箱唯一（含已注销账号占用的邮箱，撞了 409，与自注册口径一致）；初始密码加盐哈希存 `users.password_hash`，`must_change_password` 置 1；系统身份缺省 employee，可直接建管理员；roleIds 逐个校验角色存在且未删除，无效整单 400。`registered_platform` 记管理员操作的来源端（契约 AdminUser 该字段必填，不能为空）。
7. 首次登录强制改密（已拍板选 A）：契约 `docs/api/paths/auth.yaml` 的 User 出参加 mustChangePassword，登录/刷新/个人信息都带；前端登录后若为 true 弹出强制改密页，改完才进主界面；服务端业务接口暂不拦截。库表字段和账号域改密清标记已就绪。
8. 修改员工：姓名、系统身份、部门角色都可改，roleIds 传了就整体替换、不传不动。把唯一管理员降为员工 409。邮箱不许改（契约没有这个字段）。把别人设为管理员就在这里：管理页管人子页面改员工身份为管理员，接口 PATCH /admin/users/{userId} 传 role=admin（契约 `docs/api/paths/permissions.yaml` 第 264 行）。系统可存在多个管理员。
9. 停用员工：`users.status` 置 disabled、记 disabled_at，全部 refresh 令牌吊销、全部设备下线，正在用的 access 令牌下一次请求即 401（账号域鉴权已校验 status）。对话、申请、授权、审计全部保留。唯一管理员禁止停用或降级自己（409），必须先把别人设为管理员（见规则 8 位置）；多管理员时可停用降级自己（已拍板，见第九节第 4 条）。
10. 恢复员工：status 置 active、清 disabled_at，员工用原密码重新登录。部门角色和个人授权停用期间原样保留、恢复后继续有效（已拍板，见第九节第 3 条）。
11. 员工列表不含已注销账号（deleted_at 非空）；停用账号在列表里以 disabled 状态显示，可按 status 筛选。keyword 对姓名和邮箱模糊匹配。lastActiveAt 取 `users.last_login_at`，从未登录省略该字段。

### 申请、审批、授权

12. 提交申请：targetType、targetName、reason 必填，documentId 在申请资料且已知时填。同一员工对同一对象已有 pending 申请时重复提交 409（同一对象按 targetType + documentId 判，documentId 为空时按 targetType + targetName 判）。管理员也能提交申请（不禁止）。
13. 批准：只能批准 pending 申请，已批准/已驳回的再批 409。validDays 只接受 7、30、90，不传为长期；到期时间 = 批准时刻 + 天数（UTC）。批准在同一事务里：申请置 approved 并记审批人、审批时间、有效天数；新建一条 `access_grants` 个人授权；写审计；给申请人写一条通知记录（notifications 表，type=access_approved）。提交申请时给全部在职管理员各写一条通知记录（type=access_request），驳回给申请人写 access_rejected，撤销授权给被授权人写 grant_revoked。通知记录本域就写，实时推送和角标等通知域做，记录先攒着不丢。
14. 驳回：reason 必填，空理由 400；只能驳回 pending，已处理 409。驳回理由存 `access_requests.review_comment`，申请人在「我的申请」里看得到。
15. 授权状态不落库算：revoked_at 非空为 revoked；expires_at 非空且已过为 expired；其余 active。列表按 status 筛选时按这个口径拼条件。到期不需要定时任务改状态，查询和以后知识库判权时按时间算即可；「授权到期通知」要定时扫描，留到通知域或自动化域一起做。
16. 撤销授权：记 revoked_at、revoked_by_user_id，记录逻辑删除保留审计，立即生效，204 返回。已撤销或已过期的授权再撤销返回 409 并说明已失效（已拍板，见第九节第 6 条）。
17. 并发审批：两个管理员同时批同一申请，以状态条件更新为准（UPDATE ... WHERE status='pending'），后到者影响行数为 0 返回 409，不会批出两条授权。

### 通用

18. 逻辑删除：本域所有删除只打 deleted_at，数据不物理删除；删除后列表、详情、判权都看不到。撤销授权、停用员工同理保留记录。
19. 来源端：每请求带 X-Client-Platform（desktop/web/mobile），写入各表 created_platform/updated_platform、申请的 platform 出参、审计的 platform。缺失或非法回落 desktop，与账号域一致。
20. 审计：本域每个写操作写一条 `audit_logs`，含操作人、来源端、IP、目标。动作名统一前缀：permissions.role_create、role_update、role_delete、role_members_set、user_create、user_update、user_disable、user_enable、request_create、request_approve、request_reject、grant_revoke。detail 里记关键变更（如成员增减名单、有效天数、驳回理由），不记密码等敏感明文。审计与业务变更同一事务提交，不出现改了没留痕。
21. ID 前缀：申请 req_、授权 grt_ 加 32 位十六进制正好 36 位；角色不能用 role_（加 32 位超 varchar(36)），用 rol_ 前缀。

## 四、契约与库表对不上的地方（动代码前先补）

核对发现三处不一致，按本地先行规则，先写增量 SQL 文档、提交 Git、服务器执行，再写代码：

1. 申请/授权缺对象名称列：契约入参出参都有 targetName，`access_requests`、`access_grants` 没有 target_name 列；且两表 target_type 注释写的是 document/scope，契约枚举是 document/database/other。补增量 SQL `docs/sql/002_permissions.sql`：两表各加 `target_name varchar(200)` 带 COMMENT，修正 target_type 注释与契约一致。targetName 以提交时快照为准存下来，资料以后改名不影响申请记录展示。
2. `access_requests.grant_days` 是 NOT NULL DEFAULT 0，注释却写「NULL 长期」，自相矛盾。口径定为：0 表示长期、7/30/90 表示天数，增量 SQL 里把注释改对，不改列类型。
3. 首次改密标记没出口：已拍板选 A，契约 auth.yaml User 出参加 mustChangePassword（见业务规则第 7 条与第九节第 1 条），契约小改已落，代码阶段前后端接入。

除此之外表结构够用：users 已有 role、status、must_change_password、registered_platform、last_login_at、disabled_at；roles/role_members 字段齐；audit_logs、notifications 表已建好，本域直接写。

## 五、表关系

```
users（账号，账号域建模）
 ├─ role 字段：系统身份 admin/employee
 ├─< role_members >─ roles（部门角色，多对多）
 ├─< access_requests（applicant_user_id 申请人，reviewer_user_id 审批人）
 ├─< access_grants（user_id 被授权人，request_id 来源申请）
 ├─< audit_logs（actor_user_id 操作人）
 └─< notifications（user_id 接收人）

access_requests ──批准──> access_grants（一对一，request_id 回指）
access_requests / access_grants ──target_id──> documents（知识库域，target_type=document 时）
roles ──被引用──> document_visibility_roles（知识库域资料可见范围）
```

不建物理外键，逻辑关系靠 ID 字段，删除一律逻辑删除，与建表约定一致。判权口径（知识库域以后用，本域先定）：员工能看某资料，当且仅当资料可见范围为全公司、或员工所属任一部门角色在范围内、或员工本人被指定、或员工持有该资料未过期未撤销的个人授权；管理员看全部。无权内容不进 AI 上下文在聊天域落实。

## 六、服务端文件规划

照账号域四文件分层，全部在 `server/app/modules/permissions/`，详细中文注释同步写：

| 文件 | 内容 |
| --- | --- |
| models.py | Role、RoleMember、AccessRequest、AccessGrant 四个表模型，字段逐个中文注释。User、AuditLog、Notification 模型已在账号域 models.py 定义，本域 import 复用，不重复映射同一张表 |
| schemas.py | RoleOut、AdminUserOut、AccessRequestOut、GrantOut 及各入参模型，小驼峰、校验长度与枚举与契约一致 |
| service.py | 全部业务规则：角色增删改与成员替换、员工建号改停恢复、申请提交与防重、批准驳回与授权生成、撤销、审计与通知记录写入。抛 ApiError 走统一 Error |
| router.py | 17 个接口挂载、管理员校验依赖、来源端与 IP 取值、分页参数，接口层只做参数与响应转换 |

复用账号域现成能力（经其业务层接口，不跨域直查表之外的东西）：

- 鉴权：auth 的 `get_current_user` 依赖与 `authenticate`，本域加管理员校验（role != admin 返回 403）。
- 密码哈希：`app/core/security.py` 的哈希与校验函数，建号时用。
- 停用吊销令牌：账号域已有吊销 refresh 令牌与设备下线逻辑（注销流程里），抽成 auth service 对外函数供本域停用员工调用，不在本域复制一份。
- 分页：`app/core/pagination.py` 的 PageResult、normalize_page_size、page_offset。
- 审计写入：账号域 `_audit` 是私有函数，本域实现自己的审计写入（或抽到 core 共用，动代码时定，倾向抽 core 避免两份）。

`main.py` 路由已挂好，不用改。无新增依赖，不用装包。

## 七、前端对接页面与改动点

接口调用走现有 `lib/api/client.ts` 的 apiFetch（自动带 access 令牌与来源端），新增权限域 API 封装与类型，页面从演示 store 切到真实接口。管理入口本来就只对管理员可见，不用改。

### 管理页 AdminPage.vue（管人、权限审批两个子页面）

现状是演示数据：角色是字符串数组、员工只有一个角色字符串、申请状态是中文文案拼接。改动点：

1. 管人-角色管理：角色列表接 GET /roles（名称、说明、成员人数）；新建接 POST /roles；改名接 PATCH（演示版改名要同步三处字符串，真实版只改角色名，成员与资料范围按 ID 引用不受影响）；删除接 DELETE，确认框提示成员人数，有成员也允许删（演示版是拦截，改掉）；新增「设置成员」入口，员工多选后 PUT /roles/{roleId}/members 整体替换（演示版没有这个操作，成员靠员工调岗单选）。
2. 管人-员工管理：列表接 GET /admin/users（分页、keyword 搜索、状态与角色筛选）；演示版员工单角色下拉调岗，改为多选部门角色 + 系统身份切换，接 PATCH /admin/users/{userId}；新增「创建员工」表单（邮箱、姓名、初始密码、系统身份、部门角色），接 POST /admin/users（演示版没有建号入口）；离职/恢复接 disable/enable，确认框复用现有应用内确认弹窗；唯一管理员降级/停用被 409 时把服务端 message 提示出来。
3. 权限审批：列表接 GET /admin/access-requests（状态筛选、分页；演示版按姓名搜索，契约没有姓名筛选参数，搜索框去掉或只做本页过滤，倾向去掉）；批准弹框有效期选项改为契约的 7 天/30 天/90 天/长期（演示版是 1 天/3 天/7 天/1 个月/3 个月/半年/1 年，对不齐契约，全部换掉）；驳回弹框理由必填接 reject；状态展示改用结构化字段（status + validDays/expiresAt/rejectReason）组装文案，不再解析中文状态串。
4. 个人授权：演示版撤销是改申请状态，没有独立授权列表。新增授权列表区块接 GET /admin/grants（状态筛选、分页），撤销接 DELETE /admin/grants/{grantId}。
5. 本域接完后，演示 store 里 roles、staff、applies 三块数据不再被这两个子页面使用；资料库、低分、审计、员工对话子页面仍是演示数据，等各自域接入时再清，不在本域顺手删。

### 我的申请页 ApplicationsPage.vue

现状按写死姓名「张伟」过滤演示数据。改动点：接 GET /access-requests/mine（服务端按登录人过滤），分页参数透传，状态文案用结构化字段组装（待审批/已批准至某日/已批准长期/已驳回加理由），颜色口径不变。不加主动提交申请表单（已拍板，见第九节第 2 条）：申请只能从聊天碰到无权资料时发起，本页只看进度，避免文档名称暴露给无权员工；问答时无权一键申请等聊天域。

### 通用

- 中英文文案同步补齐新增键，复用现有按钮样式（primary/ghostBtn）与确认弹窗组件，不自创样式。
- 接口报错统一把服务端 Error 的 message 提示给用户，409 冲突（重名、防重、唯一管理员、重复审批）文案以服务端为准。

## 八、联调测试清单

服务端先行：增量 SQL 执行后重启，curl 或客户端逐条验；前端接完后界面逐条点。测试账号至少三个：管理员、普通员工甲、普通员工乙。

角色：

- [ ] 管理员新建角色成功，列表出现且 memberCount 为 0；重名新建 409；员工账号调角色接口 403；未登录 401
- [ ] 改名成功；改成已有角色名 409；改不存在的角色 404
- [ ] 设置成员：加入甲乙后 memberCount 为 2；再提交只含甲，乙被移出；空数组清空；提交不存在的 userId 整单 400 且成员不变；移出后再加回成功（复活旧行不报错）
- [ ] 删除有成员的角色成功，成员列表里该角色消失；删不存在的角色 404；删除后同名新建成功（只对未删除判重）

员工管理：

- [ ] 管理员建号成功，员工用初始密码能登录；邮箱重复建号 409；建号时带部门角色，员工列表 roleIds 正确
- [ ] 首次登录强制改密流程（按待拍板问题 1 的方案验）
- [ ] 改员工姓名、系统身份、部门角色成功；把唯一管理员降为员工 409；有第二个管理员后降级成功
- [ ] 停用员工后该员工立即不能登录、已登录设备下一次请求 401；恢复后能重新登录
- [ ] 停用唯一管理员 409；员工列表按 status、roleId、keyword 筛选与分页正确；已注销账号不在列表里

申请审批授权：

- [ ] 员工提交申请成功，「我的申请」能看到 pending；同对象重复提交 409；理由为空 400
- [ ] 管理员待审批列表能看到该申请；批准选 30 天，申请变 approved 带 expiresAt，授权列表出现 active 授权；批准不选天数为长期
- [ ] 已批准申请再批准/驳回 409；驳回不填理由 400，填理由后申请人在我的申请里看到理由
- [ ] 撤销授权后状态变 revoked；把一条授权 expires_at 改到过去（测试库手动改）后列表显示 expired、按 expired 筛选能查到
- [ ] 员工只能看到自己的申请，看不到别人的；员工调管理员审批接口 403

通用：

- [ ] 每个写操作在 audit_logs 有记录，含操作人、来源端、IP；桌面端操作 platform 为 desktop
- [ ] 提交申请、批准、驳回、撤销后 notifications 表有对应记录，接收人正确
- [ ] 删除角色、撤销授权后数据库记录仍在（deleted_at/revoked_at 有值），界面看不到
- [ ] 前端中英文切换后管人、审批、我的申请三处文案无塌陷，按钮样式与既有页面一致

## 九、拍板结果（2026-12-25 逐条定）

1. 首次登录强制改密选 A：契约 auth.yaml 的 User 出参加 mustChangePassword 字段，登录/刷新/个人信息都带；前端登录后若为 true 弹出强制改密页，改完才进主界面；服务端业务接口暂不拦截。
2. 「我的申请」页不加主动提交申请表单：申请只能从聊天碰到无权资料时发起，页面只看进度，防止文档名称暴露给无权员工。
3. 员工停用后恢复，部门角色和个人授权原样保留。
4. 唯一管理员禁止停用或降级自己，必须先把别人设为管理员；多管理员时可停用降级自己；系统可存在多个管理员。把别人设为管理员的位置：管理页管人子页面改员工身份为管理员，接口 PATCH /admin/users/{userId} 传 role=admin（契约 `docs/api/paths/permissions.yaml` 第 264 行）。
5. 角色成员数计入停用员工，成员列表分类展示停用状态。
6. 已撤销或已过期授权再撤销返回 409，提示授权已失效。

拍板后顺序：增量 SQL `docs/sql/002_permissions.sql` 与契约小改已落本地并同步，提交 Git 后服务器执行增量 SQL，再写服务端代码联调，最后接前端三处页面逐条测。
