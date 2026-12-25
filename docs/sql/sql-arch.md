# 随应AI SavaWork MySQL 架构

MySQL 8.0 是唯一事实来源：账号、会话、消息、权限、审批、审计、配置、资料元数据与切片原文都在 MySQL。Milvus 向量、Neo4j 图谱、Redis 缓存队列均为派生，可由 MySQL 加原文件重建。字符集 utf8mb4，排序规则 utf8mb4_unicode_ci。

## 通用约定

- 主键：`id varchar(36)` 不透明字符串，服务端生成，接口层原样返回。
- 命名：库表蛇形命名（`created_at`、`owner_user_id`），接口层小驼峰（`createdAt`、`ownerUserId`），服务端做映射，不把库表名暴露给前端。
- 逻辑删除：全表 `deleted_at`，NULL 未删除；删除只打标记不物理删除，删除后用户与 AI 不可见不可检索，对话与审计保留追溯。唯一键与逻辑删除冲突时由业务层先查未删除记录再写入。
- 来源端：`created_platform`、`updated_platform` 记录 desktop/web/mobile，来自请求头 X-Client-Platform，供按端统计与审计。
- 时间：`datetime(3)` UTC 存储，接口返回 ISO 8601 带时区，界面按本地时区显示。
- 注释：每表每字段 COMMENT 中文说明，SQL 文件头与分段中文注释。
- 物理外键取舍：不建物理外键，只建逻辑关系加索引。理由是逻辑删除、跨域模块边界、派生索引重建与分库扩展都与物理外键冲突；引用完整性由业务层校验，关系在本文件写明，字段 COMMENT 标注关联表。

## 分域表清单

### 账号与文件域
| 表 | 用途 |
| --- | --- |
| users | 管理员与员工账号，固定身份，注销为停用 |
| verification_codes | 注册与重置密码验证码，只存哈希 |
| refresh_tokens | 刷新令牌哈希，30 天轮换可撤销 |
| user_devices | 登录设备与远程下线 |
| files | 原文件、附件、头像、导出、解析原件的统一元数据，内容在文件存储 |

### 权限审批域
| 表 | 用途 |
| --- | --- |
| roles | 管理员自建部门角色 |
| role_members | 用户与角色多对多 |
| access_requests | 权限申请与审批，批准选有效期 |
| access_grants | 生效中的个人授权，可撤销到期 |

### 知识库域
| 表 | 用途 |
| --- | --- |
| document_categories | 资料分类 |
| document_families | 版本族，同一制度多版本归一族定最新有效版 |
| documents | 资料主记录，可见范围四档，处理状态 |
| document_versions | 资料文件版本，旧版保留 |
| document_visibility_roles | 指定角色可见 |
| document_visibility_users | 指定人可见 |
| document_elements | 解析元素：正文、表格、图片原子，摘要检索原件引用 |
| document_chunks | 切片事实来源，权限与版本标签冗余落表 |
| ingestion_tasks | 解析、摘要、向量化、建图异步任务状态 |

### 聊天任务域
| 表 | 用途 |
| --- | --- |
| conversations | 会话，聊天与任务 kind 区分 |
| messages | 提问与回答，评分、token、缓存命中 |
| message_sources | 回答出处逐条引用 |
| chat_attachments | 提问附件 |
| conversation_shares | 分享快照，internal/public 两档 |
| semantic_cache | 语义缓存，历史事实可用，时效问题禁用 |

### 插件域
| 表 | 用途 |
| --- | --- |
| plugins | 市场插件与个人 MCP 插件，密钥加密 |
| user_plugins | 用户添加与启停状态 |

### 自动化域
| 表 | 用途 |
| --- | --- |
| automations | 定时任务，人话频率，创建者权限执行 |
| automation_runs | 执行记录，关联生成会话 |

### 模型设置域
| 表 | 用途 |
| --- | --- |
| models | 企业与个人模型，Key 加密，地址可配置 |
| personal_memories | 个人长期记忆，与知识库分开 |
| user_settings | 个人设置一人一行 |
| enterprise_settings | 企业设置单行：自注册、公开分享、个人插件开关、低分阈值 |

### 管理统计域
| 表 | 用途 |
| --- | --- |
| usage_records | 每次模型调用 token 与成本，成本控制 |
| low_score_reviews | 低分复盘标记，回流测评集 |
| audit_logs | 敏感操作审计，含来源端 |

### 通知域
| 表 | 用途 |
| --- | --- |
| notifications | 通知保存、未读、已读全端同步 |

共 36 张表。

## 表间逻辑关系

```mermaid
erDiagram
    users ||--o{ refresh_tokens : "令牌"
    users ||--o{ user_devices : "设备"
    users ||--o{ files : "上传"
    users ||--o{ role_members : "成员"
    roles ||--o{ role_members : "角色"
    users ||--o{ access_requests : "申请"
    access_requests ||--o{ access_grants : "批准生成"
    users ||--o{ access_grants : "被授权"
    document_families ||--o{ documents : "版本族"
    documents ||--o{ document_versions : "文件版本"
    documents ||--o{ document_elements : "解析元素"
    documents ||--o{ document_chunks : "切片"
    documents ||--o{ ingestion_tasks : "入库任务"
    users ||--o{ conversations : "会话"
    conversations ||--o{ messages : "消息"
    messages ||--o{ message_sources : "出处"
    documents ||--o{ message_sources : "引用资料"
    conversations ||--o{ chat_attachments : "附件"
    conversations ||--o{ conversation_shares : "分享"
    users ||--o{ user_plugins : "添加插件"
    plugins ||--o{ user_plugins : "被添加"
    users ||--o{ automations : "定时任务"
    automations ||--o{ automation_runs : "执行记录"
    automation_runs ||--o| conversations : "生成任务会话"
    users ||--o{ personal_memories : "个人记忆"
    users ||--o| user_settings : "个人设置"
    users ||--o{ usage_records : "用量"
    messages ||--o| low_score_reviews : "低分复盘"
    users ||--o{ notifications : "通知"
```

关系清单要点：资料可见范围由 documents.visibility 加 document_visibility_roles/users 两表表达；个人授权 access_grants 叠加在可见范围之上；回答出处 message_sources 同时指 messages 与 documents/chunks/elements，支撑引用校验与原件回查。

## 索引设计原则

- 主键 id，业务唯一键只给真正唯一字段：users.email、refresh_tokens.token_hash、conversation_shares.share_token_hash、role_members 与可见范围两表的组合唯一、user_plugins 组合唯一、user_settings.user_id、low_score_reviews.message_id。
- 列表查询走复合索引：所属人加状态加时间，如 conversations(owner_user_id, kind, last_message_at)、notifications(user_id, read_at, created_at)、usage_records(user_id, created_at)。
- 权限过滤索引：document_chunks(visibility, is_current_version, deleted_at)，召回前先按权限与版本过滤。
- 不给低区分度单字段乱建索引，JSON 字段不建索引，权限数组过滤在召回层用标签表达式完成。

## 版本族与权限标签落表

- 版本族：document_families 归族，documents.family_id 归属，is_current_version 标记当前有效版，effective_at 生效、deprecated_at 废止；默认检索只查当前有效版，问历史才放开旧版，不靠文件名猜版本。
- 权限标签：documents.visibility 四档，roles/users 档明细在两张可见表；切片 document_chunks 冗余 visibility、visible_role_ids、visible_user_ids、family_id、is_current_version、生效废止时间，同步进 Milvus 元数据，召回前置过滤，无权切片不召回、不进上下文、不进缓存与图谱。
- 资料改范围或版本切换时，事务内更新 documents 与其全部 chunks 标签，再异步同步 Milvus 与 Neo4j，语义缓存按 document_versions_hash 失效。

## 与 Milvus、Neo4j、Redis 的派生同步

- Milvus：document_chunks 向量加权限版本元数据，milvus_id 回指，embedding_model 记录版本，换模型全量重建灰度切换；逻辑删除同步墓碑，段合并后台回收，不整库重写。
- Neo4j：实体与关系由 documents、document_elements、document_chunks 抽取构建，只做关系扩展，事实回文档核对；删除与改权限同步删图节点关系。
- Redis：验证码与令牌状态热数据、限流、入库与自动化任务队列、语义缓存热层；MySQL 中 ingestion_tasks、automation_runs、semantic_cache 为状态事实，Redis 丢失可由 MySQL 恢复排队。
- 同步顺序：先落 MySQL，再进 Redis 队列异步同步派生索引，任务状态落 ingestion_tasks，失败重试有上限并通知；派生索引损坏时由 MySQL 加原文件全量重建，仅作灾备演练。

## 变更规则

本地先写文档与 SQL、提交 Git，服务器 git pull 后执行，绝不直接在服务器改文件。已执行文件不修改，后续变更用增量文件 002_xxx.sql 依次编号。Redis、Milvus、Neo4j 的结构与配置变更同样本地先行、Git 同步。
