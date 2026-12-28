# 插件域部署与验证说明

用途：插件后端（MCP 连接器与 Skills 技能）上线执行顺序：本地提交 Git 后服务器拉取，执行 013 增量、装锁定依赖、配 OAuth 回调基址、重启服务，再按清单验证真实 MCP 上架连通、周报技能与 Excel 沙箱技能。所有变更本地先行，不直接在服务器改文件。

## 一、执行前检查

1. 确认本地已提交并推送：`server/` 插件域与聊天工具编排、`docs/api/paths/plugins.yaml`、`docs/api/paths/chat.yaml`、`docs/api/openapi.yaml`、`docs/sql/013_plugins.sql`、本文与根 README 导航。
2. 服务器备份数据库，确认当前库为 savawork，001 至 012 已执行。
3. 确认服务端 `.env` 已有 `ENCRYPTION_KEY`（插件密钥与 OAuth 令牌 Fernet 加密用，与模型 Key 同一主密钥），未配置服务拒绝启动。

## 二、依赖锁版（openpyxl 与 matplotlib）

技能沙箱批量 Excel 与图表新增两个精确锁定依赖，已写进 `server/pyproject.toml`：`openpyxl==3.1.5`、`matplotlib==3.10.8`。`server/uv.lock` 必须同步更新并提交，否则服务器 `uv sync --locked` 会因锁文件不一致失败。

本地 Mac 在 `server/` 目录执行（腾讯云镜像加速，默认实测快于清华源；慢或缺包时换清华源 `https://pypi.tuna.tsinghua.edu.cn/simple`）：

```bash
# 更新锁文件，只解析新增依赖版本不升级存量
UV_INDEX_URL=https://mirrors.cloud.tencent.com/pypi/simple uv lock
# 把 pyproject.toml 与 uv.lock 一起提交
git add pyproject.toml uv.lock
```

服务器拉取后安装（腾讯云镜像，锁定安装不自动升级；慢或缺包时换清华源 `https://pypi.tuna.tsinghua.edu.cn/simple`）：

```bash
cd ~/savawork/server
# 按锁文件一次装齐，腾讯云镜像加速
UV_INDEX_URL=https://mirrors.cloud.tencent.com/pypi/simple uv sync --locked
```

不要在服务器用 `uv add` 补装依赖；缺包先回本地改 `pyproject.toml` 与锁文件再同步。

## 三、执行 013 增量 SQL

```bash
cd ~/savawork
# 先备份，账号密码用服务器 .env 里的 savawork 专用账号
mysqldump -u savawork -p --no-tablespaces savawork > backup-before-013.sql
# 执行插件增量，可重复执行
mysql -u savawork -p savawork < docs/sql/013_plugins.sql
```

核对输出：`plugin_new_columns` 为 12、`user_plugin_new_columns` 为 3、四张新表齐全、内置技能两行（周报生成、Excel 批量处理与图表）上架中。重跑 013 不重复建列、不复活管理员已删除的内置技能。

## 四、配置项（server/.env）

以下均有默认值，只需按企业环境调整；改后重启服务生效。

```bash
# OAuth 回调公开基址，回调地址为 {基址}/api/v1/plugins/oauth/callback
# 未配置时回落 SHARE_BASE_URL，两者都空则 OAuth 发起明确报错
PLUGIN_PUBLIC_BASE_URL=https://你的域名
# MCP 连通超时：连接 5 秒、总时长 30 秒
PLUGIN_MCP_CONNECT_TIMEOUT_SECONDS=5
PLUGIN_MCP_TOTAL_TIMEOUT_SECONDS=30
# MCP 响应大小上限 1MB、工具清单上限 100 个
PLUGIN_MCP_MAX_RESPONSE_BYTES=1048576
PLUGIN_MCP_MAX_TOOLS=100
# 聊天工具编排最大轮次、高风险确认有效分钟、OAuth state 有效分钟
PLUGIN_TOOL_MAX_ROUNDS=5
PLUGIN_CONFIRMATION_EXPIRE_MINUTES=10
PLUGIN_OAUTH_STATE_EXPIRE_MINUTES=10
# 技能包大小上限 KB、语义触发阈值
PLUGIN_SKILL_MAX_PACKAGE_KB=512
PLUGIN_SKILL_SEMANTIC_THRESHOLD=0.45
# 沙箱限时秒、内存 MB、CPU 秒、输出与产物上限
PLUGIN_SANDBOX_TIMEOUT_SECONDS=30
PLUGIN_SANDBOX_MEMORY_MB=512
PLUGIN_SANDBOX_CPU_SECONDS=20
PLUGIN_SANDBOX_MAX_OUTPUT_KB=256
PLUGIN_SANDBOX_MAX_ARTIFACT_MB=20
PLUGIN_SANDBOX_MAX_ARTIFACTS=10
# 沙箱是否强制网络命名空间隔离：true 时 unshare 不可用拒绝执行
PLUGIN_SANDBOX_REQUIRE_NETNS=false
```

OAuth 外部服务后台须把回调地址登记为 `{PLUGIN_PUBLIC_BASE_URL}/api/v1/plugins/oauth/callback`，与发起授权时一致。

## 五、重启与健康检查

```bash
cd ~/savawork/server
# 按既有启动方式重启主服务，示例为 uv 运行
uv run uvicorn app.main:app --host 0.0.0.0 --port 8000
```

打开健康检查接口确认 status、mysql、redis 正常；插件市场列表能打开、内置两技能可见。

## 六、沙箱隔离检查（服务器实测）

技能脚本默认无网络：优先 `unshare -rn` 网络命名空间，无权限时回落 socket 封堵并在运行记录标记 `network_isolated=0` 如实披露。服务器先检查：

```bash
# 检查网络命名空间是否可用，成功无输出或打印 ok
unshare -rn sh -c 'echo ok'
```

若不可用且企业要求强隔离，把 `PLUGIN_SANDBOX_REQUIRE_NETNS=true` 后重启，此时无命名空间技能脚本拒绝执行而不是降级冒充。沙箱与主服务同解释器同虚拟环境，靠子进程、资源限制、临时目录与网络封堵隔离，不是容器级隔离。

## 七、验证清单（逐项实测）

1. 市场与我的：管理员全量列表含下架项；员工市场只见上架项；列表带 `allowPersonalPlugins`；添加、启停、移除生效，`enabledByMe` 为有效可用口径。
2. 真实 MCP 上架：管理员用企业真实 MCP 地址（企业微信通知或只读数据库等由企业提供环境）先点连通测试，工具清单与风险等级正确；上架后员工添加，聊天提问能调用只读工具并明示来源；高风险工具弹窗确认后才执行，拒绝不执行，重复确认被拦。未提供真实环境前不冒充已连外部服务。
3. 个人 MCP：员工添加内网与公网 https 各一，云元数据地址与敏感端口被拒；密钥不回显；管理员清单只见域名、单独停用通知添加人；全局关闭个人插件后已有立即停用并通知，重开恢复。
4. OAuth：个人 OAuth MCP 发起授权、外部页面授权后回调成功、状态轮询变 authorized、工具可调用；令牌过期自动刷新；断开后不可调用。市场 OAuth 插件每人各自授权。
5. 周报技能：添加内置周报生成，聊天说写周报按模板成文，数字不编造，未确认不发送。
6. Excel 技能：上传 xlsx 附件，聊天要求批量变换数值列并生成图表，确认后沙箱执行，产物工作簿、图表图片可下载，数字与脚本输出一致。
7. 个人技能：表单创建与 zip 上传各一，仅本人可用；上传 js 明确拒绝；管理员发布市场技能新版后员工自动升级显示新版本。
8. 自动化：定时任务指令含高风险工具时无人值守不执行，任务失败并通知本人确认。
9. 审计：工具调用记录可查，参数脱敏，密钥不出现。

## 八、故障对照

| 现象 | 先查什么 |
|---|---|
| 013 报 ERROR 1064 近 `mcp` | 2026-12-28 踩坑：动态 DDL 字符串内 DEFAULT/COMMENT 单引号未转义，已改双单引号 `''mcp''` 并全文件 15 处同修；拉最新代码后重跑 013，幂等不重复建列 |
| uv sync 锁文件不一致 | 本地 `uv lock` 后 pyproject 与 uv.lock 一起提交再拉取 |
| OAuth 发起报未配置公开地址 | 配 `PLUGIN_PUBLIC_BASE_URL` 或 `SHARE_BASE_URL` 并重启 |
| OAuth 回调失败 | 外部服务登记回调地址与基址拼路径是否一致、state 是否过期或重复使用 |
| MCP 连通失败 | 地址协议与端口、内网连通、鉴权 Key 或 OAuth 是否已授权、服务是否支持远程 HTTP/SSE |
| 工具全是高风险 | 外部服务未提供 readOnlyHint 标注属正常，管理员可在上架插件里逐工具覆盖风险 |
| 技能脚本无网络命名空间 | 服务器 `unshare -rn` 检查结果；需要强隔离开启 `PLUGIN_SANDBOX_REQUIRE_NETNS` |
| 聊天说没有可用插件 | 插件是否已添加启用、是否被下架或管理员停用、全局开关、OAuth 是否已授权，提示文案会写明原因 |

## 九、未验项说明

真实 MCP 外部环境、真实 OAuth 外部服务、服务器 MySQL 执行 013、服务器 unshare 可用性、前端真机联调均须在部署环境实测后才算通过；本地单元与集成测试通过不代替上述验证。
