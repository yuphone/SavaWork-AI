# 服务端接口契约

随应AI（SavaWork）服务端接口的 OpenAPI 契约。桌面端、网页端、手机端与服务端实现共用同一份契约：先定契约，再各自开发，前端类型由契约生成，不手写对齐。

## 文件组织

按九个业务域拆文件，入口文件只放通用约定：

| 文件 | 内容 |
| --- | --- |
| `openapi.yaml` | 入口：版本、路径前缀、九域标签、登录令牌方式 |
| `paths/auth.yaml` | 账号 |
| `paths/chat.yaml` | 聊天/任务 |
| `paths/knowledge.yaml` | 知识库/资料 |
| `paths/permissions.yaml` | 权限/申请/审批 |
| `paths/admin.yaml` | 管理统计 |
| `paths/plugins.yaml` | 插件 |
| `paths/automation.yaml` | 自动化 |
| `paths/models.yaml` | 模型/设置 |
| `paths/notifications.yaml` | 通知/流式 |

## 通用约定

- 常规业务：REST + JSON，路径前缀 `/api/v1`。
- 流式回答与实时通知：SSE。
- 登录态：令牌放请求头（Bearer），不用 Cookie 会话；双令牌机制，短期 access token 加轮换 refresh token。
- 响应格式：成功直接返回数据本身，以 HTTP 状态码表示成败，不外包一层；出错统一返回 `code`（错误码）、`message`（提示）、`requestId`（请求编号，排查问题时报这个编号），字段校验错误另带 `details` 逐字段说明。

- 分页：管理、资料、申请等列表用页码分页（`page` 从 1 开始，`pageSize` 默认 10、可选 10/20/30/50/100，响应含 `items`、`total`、`page`、`pageSize`）；聊天消息历史用游标分页（`cursor` 加 `limit`，响应含 `items`、`nextCursor`、`hasMore`），上滚加载不漏条不重复。

- 命名与格式：字段用小驼峰（如 `updatedAt`）；ID 一律为字符串，前端只作引用、不解析格式；时间用 ISO 8601 带时区格式（如 `2026-12-25T01:10:08+08:00`），服务端以 UTC 存储与返回，界面按本地时区显示。

- 来源端标记：每个请求必须带请求头 `X-Client-Platform`（`desktop` 桌面端 / `web` 网页端 / `mobile` 手机端），服务端把来源端记到每条操作记录上（如注册来源、登录设备、审计日志），方便按端统计。
- 逻辑删除：所有删除都是逻辑删除，只打删除标记，数据不物理删除；删除后用户与 AI 都不可见、不可检索，对话与审计记录保留供管理员追溯。
- 聊天第一版：发送、重新生成、修改问题带 `clientRequestId` 幂等键；两步 SSE 七种事件带递增 `eventId`；历史只返回当前分支；分享、导出与动态推荐问题接口标 `x-implementation-phase: later`，第一版前端隐藏分享和导出入口，推荐问题用固定文案。
- 公司指定模型：`companyDesignated` 只有管理员可把企业模型标记为可处理公司内部资料；在线企业模型默认 `false`，个人模型恒为 `false`。当前模型不是公司指定模型时，聊天区常驻提示“涉及公司内部资料时，使用公司指定模型”。

## 阅读方法

每个接口按固定顺序写：地址行（空两格、斜杠开头）→ 请求方式（get 查询、post 提交、patch 修改、delete 删除）→ `summary` 中文名 → `description` 详细说明 → `requestBody` 要交的数据（`required` 为必填清单，`properties` 下逐字段有中文注释）→ `responses` 返回什么（200 成功、201 创建成功、204 成功无内容，其余为出错情况并附中文说明）。`$ref` 表示引用文件后面统一定义的结构，不重复展开。井号开头是注释。

## 当前状态

九个业务域已全部定完：按各域文件统计共 92 个路径、114 个接口；入口文件与各域路径一一对应。聊天/任务域 15 个路径、20 个接口，其中分享、导出、动态推荐问题 6 个接口为后续启用，第一版实现 14 个接口，含本人查看上下文摘要正文。后续改动先改契约，再改前后端实现。

## 生成前端类型

生成前先把拆分文件打包为单文件，再生成 TypeScript 类型：

```bash
npx @redocly/cli bundle openapi.yaml -o openapi.bundle.yaml
npx openapi-typescript openapi.bundle.yaml -o schema.d.ts
```
