-- =====================================================================
-- 随应AI SavaWork MySQL 初始化建库建表脚本 001_init.sql
-- 版本：v1，2026-12-25
-- 数据库：MySQL 8.0，字符集 utf8mb4，排序规则 utf8mb4_unicode_ci
-- 原则：MySQL 为唯一事实来源；Milvus/Neo4j/Redis 为可重建派生索引
-- 约定：ID 字符串不透明主键；全部逻辑删除 deleted_at；来源端标记；
--       时间 UTC 存储 datetime(3)；库表蛇形命名，接口层小驼峰映射
-- 执行：本地写好提交 Git，服务器 git pull 后执行，不在服务器改文件
-- 可重复执行：CREATE TABLE IF NOT EXISTS，不删已有数据
-- =====================================================================

-- savawork 主库，唯一事实来源（MySQL 建库语句不支持 COMMENT，说明写注释）
CREATE DATABASE IF NOT EXISTS savawork
  CHARACTER SET utf8mb4
  COLLATE utf8mb4_unicode_ci;

USE savawork;

SET NAMES utf8mb4;


-- ---------------------------------------------------------------------
-- 账号与文件域
-- ---------------------------------------------------------------------

-- 表：users，用户表：管理员与员工账号，注销为停用保留对话审计
CREATE TABLE IF NOT EXISTS users (
  id varchar(36) NOT NULL COMMENT '主键，不透明字符串ID',
  email varchar(255) NOT NULL COMMENT '登录邮箱，唯一',
  password_hash varchar(255) NOT NULL COMMENT '密码加盐哈希，不存明文',
  display_name varchar(100) NULL COMMENT '显示名',
  avatar_file_id varchar(36) NULL COMMENT '头像文件ID，关联files.id',
  role varchar(16) NOT NULL DEFAULT 'employee' COMMENT '固定身份：admin管理员/employee员工',
  status varchar(16) NOT NULL DEFAULT 'active' COMMENT '账号状态：active正常/disabled停用',
  must_change_password tinyint NOT NULL DEFAULT 0 COMMENT '首次登录须改密：1是0否',
  registered_platform varchar(16) NULL COMMENT '注册来源端：desktop/web/mobile',
  last_login_at datetime(3) NULL COMMENT '最近登录时间UTC',
  disabled_at datetime(3) NULL COMMENT '停用时间UTC',
  created_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) COMMENT '创建时间，UTC存储',
  updated_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3) COMMENT '更新时间，UTC存储',
  deleted_at datetime(3) NULL COMMENT '逻辑删除时间，NULL未删除，非空已删除不可见不可检索',
  created_platform varchar(16) NOT NULL DEFAULT 'desktop' COMMENT '创建来源端：desktop/web/mobile',
  updated_platform varchar(16) NULL COMMENT '最后更新来源端：desktop/web/mobile',
  PRIMARY KEY (id),
  UNIQUE KEY uk_users_email (email),
  KEY idx_users_status (status, deleted_at),
  KEY idx_users_role (role, deleted_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='用户表：管理员与员工账号，注销为停用保留对话审计';

-- 表：verification_codes，邮箱验证码表：注册与重置密码，6位10分钟60秒重发
CREATE TABLE IF NOT EXISTS verification_codes (
  id varchar(36) NOT NULL COMMENT '主键，不透明字符串ID',
  email varchar(255) NOT NULL COMMENT '接收邮箱',
  code_hash varchar(255) NOT NULL COMMENT '验证码哈希，不存明文',
  purpose varchar(32) NOT NULL DEFAULT 'register' COMMENT '用途：register注册/reset_password重置',
  expires_at datetime(3) NULL COMMENT '过期时间UTC',
  used_at datetime(3) NULL COMMENT '使用时间UTC',
  attempt_count int NOT NULL DEFAULT 0 COMMENT '校验尝试次数',
  created_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) COMMENT '创建时间，UTC存储',
  updated_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3) COMMENT '更新时间，UTC存储',
  deleted_at datetime(3) NULL COMMENT '逻辑删除时间，NULL未删除，非空已删除不可见不可检索',
  created_platform varchar(16) NOT NULL DEFAULT 'desktop' COMMENT '创建来源端：desktop/web/mobile',
  updated_platform varchar(16) NULL COMMENT '最后更新来源端：desktop/web/mobile',
  PRIMARY KEY (id),
  KEY idx_vc_email_purpose (email, purpose, created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='邮箱验证码表：注册与重置密码，6位10分钟60秒重发';

-- 表：refresh_tokens，刷新令牌表：30天轮换，退出改密停用立即失效，只存哈希
CREATE TABLE IF NOT EXISTS refresh_tokens (
  id varchar(36) NOT NULL COMMENT '主键，不透明字符串ID',
  user_id varchar(36) NOT NULL COMMENT '用户ID，关联users.id',
  token_hash varchar(255) NOT NULL COMMENT '刷新令牌哈希',
  device_id varchar(36) NULL COMMENT '设备ID，关联user_devices.id',
  expires_at datetime(3) NULL COMMENT '过期时间UTC',
  revoked_at datetime(3) NULL COMMENT '撤销时间UTC',
  replaced_by_id varchar(36) NULL COMMENT '轮换后新令牌ID，关联本表id',
  created_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) COMMENT '创建时间，UTC存储',
  updated_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3) COMMENT '更新时间，UTC存储',
  deleted_at datetime(3) NULL COMMENT '逻辑删除时间，NULL未删除，非空已删除不可见不可检索',
  created_platform varchar(16) NOT NULL DEFAULT 'desktop' COMMENT '创建来源端：desktop/web/mobile',
  updated_platform varchar(16) NULL COMMENT '最后更新来源端：desktop/web/mobile',
  PRIMARY KEY (id),
  UNIQUE KEY uk_rt_hash (token_hash),
  KEY idx_rt_user (user_id, revoked_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='刷新令牌表：30天轮换，退出改密停用立即失效，只存哈希';

-- 表：user_devices，登录设备表：常用设备与远程下线
CREATE TABLE IF NOT EXISTS user_devices (
  id varchar(36) NOT NULL COMMENT '主键，不透明字符串ID',
  user_id varchar(36) NOT NULL COMMENT '用户ID，关联users.id',
  device_name varchar(200) NULL COMMENT '设备名称',
  platform varchar(16) NULL COMMENT '来源端：desktop/web/mobile',
  ip_address varchar(64) NULL COMMENT '最近登录IP',
  last_active_at datetime(3) NULL COMMENT '最近活跃时间UTC',
  revoked_at datetime(3) NULL COMMENT '远程下线时间UTC',
  created_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) COMMENT '创建时间，UTC存储',
  updated_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3) COMMENT '更新时间，UTC存储',
  deleted_at datetime(3) NULL COMMENT '逻辑删除时间，NULL未删除，非空已删除不可见不可检索',
  created_platform varchar(16) NOT NULL DEFAULT 'desktop' COMMENT '创建来源端：desktop/web/mobile',
  updated_platform varchar(16) NULL COMMENT '最后更新来源端：desktop/web/mobile',
  PRIMARY KEY (id),
  KEY idx_ud_user (user_id, deleted_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='登录设备表：常用设备与远程下线';

-- 表：files，文件表：原文件附件头像导出统一元数据，内容在文件存储
CREATE TABLE IF NOT EXISTS files (
  id varchar(36) NOT NULL COMMENT '主键，不透明字符串ID',
  storage_type varchar(16) NOT NULL DEFAULT 'local' COMMENT '存储类型：local本地/s3对象存储',
  storage_key varchar(500) NOT NULL COMMENT '存储键或相对路径，文件名用编号防冲突',
  original_name varchar(500) NULL COMMENT '原始文件名',
  mime_type varchar(200) NULL COMMENT '文件MIME类型',
  size_bytes bigint NOT NULL DEFAULT 0 COMMENT '文件大小字节',
  sha256 varchar(64) NULL COMMENT '文件内容哈希，去重与完整性校验',
  category varchar(32) NULL COMMENT '类别：document资料/attachment附件/avatar头像/export导出/element解析原件',
  owner_user_id varchar(36) NOT NULL COMMENT '上传者用户ID，关联users.id',
  quarantined tinyint NOT NULL DEFAULT 0 COMMENT '隔离标记：1可执行等隔离不执行0正常',
  created_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) COMMENT '创建时间，UTC存储',
  updated_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3) COMMENT '更新时间，UTC存储',
  deleted_at datetime(3) NULL COMMENT '逻辑删除时间，NULL未删除，非空已删除不可见不可检索',
  created_platform varchar(16) NOT NULL DEFAULT 'desktop' COMMENT '创建来源端：desktop/web/mobile',
  updated_platform varchar(16) NULL COMMENT '最后更新来源端：desktop/web/mobile',
  PRIMARY KEY (id),
  KEY idx_files_owner (owner_user_id, category, deleted_at),
  KEY idx_files_sha (sha256)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='文件表：原文件附件头像导出统一元数据，内容在文件存储';


-- ---------------------------------------------------------------------
-- 权限审批域
-- ---------------------------------------------------------------------

-- 表：roles，部门角色表：管理员自建角色
CREATE TABLE IF NOT EXISTS roles (
  id varchar(36) NOT NULL COMMENT '主键，不透明字符串ID',
  name varchar(100) NOT NULL COMMENT '角色名',
  description varchar(500) NULL COMMENT '角色说明',
  created_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) COMMENT '创建时间，UTC存储',
  updated_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3) COMMENT '更新时间，UTC存储',
  deleted_at datetime(3) NULL COMMENT '逻辑删除时间，NULL未删除，非空已删除不可见不可检索',
  created_platform varchar(16) NOT NULL DEFAULT 'desktop' COMMENT '创建来源端：desktop/web/mobile',
  updated_platform varchar(16) NULL COMMENT '最后更新来源端：desktop/web/mobile',
  PRIMARY KEY (id),
  KEY idx_roles_name (name, deleted_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='部门角色表：管理员自建角色';

-- 表：role_members，角色成员表：用户与角色多对多
CREATE TABLE IF NOT EXISTS role_members (
  id varchar(36) NOT NULL COMMENT '主键，不透明字符串ID',
  role_id varchar(36) NOT NULL COMMENT '角色ID，关联roles.id',
  user_id varchar(36) NOT NULL COMMENT '用户ID，关联users.id',
  created_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) COMMENT '创建时间，UTC存储',
  updated_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3) COMMENT '更新时间，UTC存储',
  deleted_at datetime(3) NULL COMMENT '逻辑删除时间，NULL未删除，非空已删除不可见不可检索',
  created_platform varchar(16) NOT NULL DEFAULT 'desktop' COMMENT '创建来源端：desktop/web/mobile',
  updated_platform varchar(16) NULL COMMENT '最后更新来源端：desktop/web/mobile',
  PRIMARY KEY (id),
  UNIQUE KEY uk_rm (role_id, user_id),
  KEY idx_rm_user (user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='角色成员表：用户与角色多对多';

-- 表：access_requests，权限申请表：员工申请资料或范围权限
CREATE TABLE IF NOT EXISTS access_requests (
  id varchar(36) NOT NULL COMMENT '主键，不透明字符串ID',
  applicant_user_id varchar(36) NOT NULL COMMENT '申请人ID，关联users.id',
  target_type varchar(32) NOT NULL COMMENT '申请目标类型：document资料/scope范围',
  target_id varchar(36) NULL COMMENT '目标ID，资料时关联documents.id',
  reason text NULL COMMENT '申请理由',
  status varchar(16) NOT NULL DEFAULT 'pending' COMMENT '状态：pending待审/approved批准/rejected驳回',
  reviewer_user_id varchar(36) NULL COMMENT '审批人ID，关联users.id',
  review_comment text NULL COMMENT '审批意见，驳回必填',
  grant_days int NOT NULL DEFAULT 0 COMMENT '批准有效天数：7/30/90，NULL长期',
  reviewed_at datetime(3) NULL COMMENT '审批时间UTC',
  created_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) COMMENT '创建时间，UTC存储',
  updated_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3) COMMENT '更新时间，UTC存储',
  deleted_at datetime(3) NULL COMMENT '逻辑删除时间，NULL未删除，非空已删除不可见不可检索',
  created_platform varchar(16) NOT NULL DEFAULT 'desktop' COMMENT '创建来源端：desktop/web/mobile',
  updated_platform varchar(16) NULL COMMENT '最后更新来源端：desktop/web/mobile',
  PRIMARY KEY (id),
  KEY idx_ar_status (status, created_at),
  KEY idx_ar_applicant (applicant_user_id, status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='权限申请表：员工申请资料或范围权限';

-- 表：access_grants，个人授权表：批准后生效授权，可撤销到期失效
CREATE TABLE IF NOT EXISTS access_grants (
  id varchar(36) NOT NULL COMMENT '主键，不透明字符串ID',
  user_id varchar(36) NOT NULL COMMENT '被授权用户ID，关联users.id',
  target_type varchar(32) NOT NULL COMMENT '授权目标类型：document资料/scope范围',
  target_id varchar(36) NULL COMMENT '目标ID，资料时关联documents.id',
  request_id varchar(36) NULL COMMENT '来源申请ID，关联access_requests.id',
  expires_at datetime(3) NULL COMMENT '到期时间UTC，NULL长期',
  revoked_at datetime(3) NULL COMMENT '撤销时间UTC',
  revoked_by_user_id varchar(36) NULL COMMENT '撤销人ID，关联users.id',
  created_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) COMMENT '创建时间，UTC存储',
  updated_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3) COMMENT '更新时间，UTC存储',
  deleted_at datetime(3) NULL COMMENT '逻辑删除时间，NULL未删除，非空已删除不可见不可检索',
  created_platform varchar(16) NOT NULL DEFAULT 'desktop' COMMENT '创建来源端：desktop/web/mobile',
  updated_platform varchar(16) NULL COMMENT '最后更新来源端：desktop/web/mobile',
  PRIMARY KEY (id),
  KEY idx_ag_user (user_id, expires_at, revoked_at),
  KEY idx_ag_target (target_type, target_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='个人授权表：批准后生效授权，可撤销到期失效';


-- ---------------------------------------------------------------------
-- 知识库域
-- ---------------------------------------------------------------------

-- 表：document_categories，资料分类表
CREATE TABLE IF NOT EXISTS document_categories (
  id varchar(36) NOT NULL COMMENT '主键，不透明字符串ID',
  name varchar(100) NOT NULL COMMENT '分类名',
  sort_order int NOT NULL DEFAULT 0 COMMENT '排序值',
  created_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) COMMENT '创建时间，UTC存储',
  updated_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3) COMMENT '更新时间，UTC存储',
  deleted_at datetime(3) NULL COMMENT '逻辑删除时间，NULL未删除，非空已删除不可见不可检索',
  created_platform varchar(16) NOT NULL DEFAULT 'desktop' COMMENT '创建来源端：desktop/web/mobile',
  updated_platform varchar(16) NULL COMMENT '最后更新来源端：desktop/web/mobile',
  PRIMARY KEY (id),
  KEY idx_dc_sort (sort_order, deleted_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='资料分类表';

-- 表：document_families，资料版本族表：同一制度多版本归一族，定最新有效版
CREATE TABLE IF NOT EXISTS document_families (
  id varchar(36) NOT NULL COMMENT '主键，不透明字符串ID',
  name varchar(300) NOT NULL COMMENT '版本族名称，如员工请假制度',
  current_document_id varchar(36) NULL COMMENT '当前生效版资料ID，关联documents.id',
  created_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) COMMENT '创建时间，UTC存储',
  updated_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3) COMMENT '更新时间，UTC存储',
  deleted_at datetime(3) NULL COMMENT '逻辑删除时间，NULL未删除，非空已删除不可见不可检索',
  created_platform varchar(16) NOT NULL DEFAULT 'desktop' COMMENT '创建来源端：desktop/web/mobile',
  updated_platform varchar(16) NULL COMMENT '最后更新来源端：desktop/web/mobile',
  PRIMARY KEY (id),
  KEY idx_df_name (name, deleted_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='资料版本族表：同一制度多版本归一族，定最新有效版';

-- 表：documents，资料表：知识库文档主记录，MySQL唯一事实来源
CREATE TABLE IF NOT EXISTS documents (
  id varchar(36) NOT NULL COMMENT '主键，不透明字符串ID',
  title varchar(500) NOT NULL COMMENT '资料标题',
  category_id varchar(36) NULL COMMENT '分类ID，关联document_categories.id',
  family_id varchar(36) NULL COMMENT '版本族ID，关联document_families.id',
  version_label varchar(100) NULL COMMENT '版本号或版本标识',
  effective_at datetime(3) NULL COMMENT '生效时间UTC',
  deprecated_at datetime(3) NULL COMMENT '废止时间UTC，非空默认不检索',
  is_current_version tinyint NOT NULL DEFAULT 0 COMMENT '是否当前有效版：1是0否',
  visibility varchar(16) NOT NULL DEFAULT 'company' COMMENT '可见范围：company全公司/roles指定角色/users指定人/admin_only仅管理员',
  status varchar(16) NOT NULL DEFAULT 'processing' COMMENT '处理状态：processing处理中/ready可检索/failed失败',
  process_error text NULL COMMENT '处理失败原因',
  uploader_user_id varchar(36) NOT NULL COMMENT '上传者ID，关联users.id',
  current_version_id varchar(36) NULL COMMENT '当前文件版本ID，关联document_versions.id',
  content_hash varchar(64) NULL COMMENT '内容哈希，去重',
  summary varchar(2000) NULL COMMENT '文档级摘要，长文档全局问题用',
  created_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) COMMENT '创建时间，UTC存储',
  updated_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3) COMMENT '更新时间，UTC存储',
  deleted_at datetime(3) NULL COMMENT '逻辑删除时间，NULL未删除，非空已删除不可见不可检索',
  created_platform varchar(16) NOT NULL DEFAULT 'desktop' COMMENT '创建来源端：desktop/web/mobile',
  updated_platform varchar(16) NULL COMMENT '最后更新来源端：desktop/web/mobile',
  PRIMARY KEY (id),
  KEY idx_doc_vis (visibility, status, deleted_at),
  KEY idx_doc_family (family_id, is_current_version),
  KEY idx_doc_category (category_id, deleted_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='资料表：知识库文档主记录，MySQL唯一事实来源';

-- 表：document_versions，资料文件版本表：更新版本旧版保留供审计与历史问答
CREATE TABLE IF NOT EXISTS document_versions (
  id varchar(36) NOT NULL COMMENT '主键，不透明字符串ID',
  document_id varchar(36) NOT NULL COMMENT '资料ID，关联documents.id',
  file_id varchar(36) NOT NULL COMMENT '原文件ID，关联files.id',
  version_no int NOT NULL DEFAULT 1 COMMENT '版本号递增',
  status varchar(16) NOT NULL DEFAULT 'processing' COMMENT '处理状态：processing/ready/failed',
  process_error text NULL COMMENT '处理失败原因',
  processed_at datetime(3) NULL COMMENT '处理完成时间UTC',
  created_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) COMMENT '创建时间，UTC存储',
  updated_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3) COMMENT '更新时间，UTC存储',
  deleted_at datetime(3) NULL COMMENT '逻辑删除时间，NULL未删除，非空已删除不可见不可检索',
  created_platform varchar(16) NOT NULL DEFAULT 'desktop' COMMENT '创建来源端：desktop/web/mobile',
  updated_platform varchar(16) NULL COMMENT '最后更新来源端：desktop/web/mobile',
  PRIMARY KEY (id),
  KEY idx_dv_doc (document_id, version_no)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='资料文件版本表：更新版本旧版保留供审计与历史问答';

-- 表：document_visibility_roles，资料可见角色表：visibility=roles时生效
CREATE TABLE IF NOT EXISTS document_visibility_roles (
  id varchar(36) NOT NULL COMMENT '主键，不透明字符串ID',
  document_id varchar(36) NOT NULL COMMENT '资料ID，关联documents.id',
  role_id varchar(36) NOT NULL COMMENT '角色ID，关联roles.id',
  created_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) COMMENT '创建时间，UTC存储',
  updated_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3) COMMENT '更新时间，UTC存储',
  deleted_at datetime(3) NULL COMMENT '逻辑删除时间，NULL未删除，非空已删除不可见不可检索',
  created_platform varchar(16) NOT NULL DEFAULT 'desktop' COMMENT '创建来源端：desktop/web/mobile',
  updated_platform varchar(16) NULL COMMENT '最后更新来源端：desktop/web/mobile',
  PRIMARY KEY (id),
  UNIQUE KEY uk_dvr (document_id, role_id),
  KEY idx_dvr_role (role_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='资料可见角色表：visibility=roles时生效';

-- 表：document_visibility_users，资料可见人员表：visibility=users时生效
CREATE TABLE IF NOT EXISTS document_visibility_users (
  id varchar(36) NOT NULL COMMENT '主键，不透明字符串ID',
  document_id varchar(36) NOT NULL COMMENT '资料ID，关联documents.id',
  user_id varchar(36) NOT NULL COMMENT '用户ID，关联users.id',
  created_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) COMMENT '创建时间，UTC存储',
  updated_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3) COMMENT '更新时间，UTC存储',
  deleted_at datetime(3) NULL COMMENT '逻辑删除时间，NULL未删除，非空已删除不可见不可检索',
  created_platform varchar(16) NOT NULL DEFAULT 'desktop' COMMENT '创建来源端：desktop/web/mobile',
  updated_platform varchar(16) NULL COMMENT '最后更新来源端：desktop/web/mobile',
  PRIMARY KEY (id),
  UNIQUE KEY uk_dvu (document_id, user_id),
  KEY idx_dvu_user (user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='资料可见人员表：visibility=users时生效';

-- 表：document_elements，解析元素表：正文段落表格图片原子元素，摘要检索原件引用
CREATE TABLE IF NOT EXISTS document_elements (
  id varchar(36) NOT NULL COMMENT '主键，不透明字符串ID',
  document_id varchar(36) NOT NULL COMMENT '资料ID，关联documents.id',
  document_version_id varchar(36) NOT NULL COMMENT '资料版本ID，关联document_versions.id',
  element_type varchar(16) NOT NULL COMMENT '元素类型：text正文/table表格/image图片/heading标题',
  parent_element_id varchar(36) NULL COMMENT '父元素ID，关联本表id，保图文对应',
  page_no int NOT NULL DEFAULT 0 COMMENT '页码',
  sort_order int NOT NULL DEFAULT 0 COMMENT '元素顺序',
  section_path varchar(1000) NULL COMMENT '章节路径',
  content longtext NULL COMMENT '元素原文，表格为HTML正文为文本',
  summary text NULL COMMENT '元素摘要，供检索不作回答依据',
  file_id varchar(36) NULL COMMENT '原件文件ID，图片表格原件关联files.id',
  bbox json NULL COMMENT '版面坐标JSON',
  chunk_id varchar(36) NULL COMMENT '所属切片ID，关联document_chunks.id',
  created_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) COMMENT '创建时间，UTC存储',
  updated_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3) COMMENT '更新时间，UTC存储',
  deleted_at datetime(3) NULL COMMENT '逻辑删除时间，NULL未删除，非空已删除不可见不可检索',
  created_platform varchar(16) NOT NULL DEFAULT 'desktop' COMMENT '创建来源端：desktop/web/mobile',
  updated_platform varchar(16) NULL COMMENT '最后更新来源端：desktop/web/mobile',
  PRIMARY KEY (id),
  KEY idx_de_doc (document_id, sort_order),
  KEY idx_de_version (document_version_id, element_type)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='解析元素表：正文段落表格图片原子元素，摘要检索原件引用';

-- 表：document_chunks，切片表：向量与BM25索引的事实来源，权限版本标签落此表
CREATE TABLE IF NOT EXISTS document_chunks (
  id varchar(36) NOT NULL COMMENT '主键，不透明字符串ID',
  document_id varchar(36) NOT NULL COMMENT '资料ID，关联documents.id',
  document_version_id varchar(36) NOT NULL COMMENT '资料版本ID，关联document_versions.id',
  content longtext NULL COMMENT '切片文本，图片表格切片为摘要加标题',
  section_path varchar(1000) NULL COMMENT '章节路径',
  element_ids json NULL COMMENT '包含元素ID数组JSON，图片表格原子不切碎',
  visibility varchar(16) NOT NULL COMMENT '权限标签冗余：company/roles/users/admin_only，召回前置过滤',
  visible_role_ids json NULL COMMENT '可见角色ID数组JSON，权限过滤用',
  visible_user_ids json NULL COMMENT '可见用户ID数组JSON，权限过滤用',
  family_id varchar(36) NULL COMMENT '版本族ID冗余，关联document_families.id',
  is_current_version tinyint NOT NULL DEFAULT 0 COMMENT '是否当前有效版冗余：1是0否',
  effective_at datetime(3) NULL COMMENT '生效时间冗余UTC',
  deprecated_at datetime(3) NULL COMMENT '废止时间冗余UTC',
  embedding_model varchar(200) NULL COMMENT '嵌入模型标识，换模型重建索引',
  token_count int NOT NULL DEFAULT 0 COMMENT '切片token数',
  milvus_id varchar(100) NULL COMMENT 'Milvus向量主键，派生索引回指',
  indexed tinyint NOT NULL DEFAULT 0 COMMENT '是否已入向量索引：1是0否',
  created_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) COMMENT '创建时间，UTC存储',
  updated_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3) COMMENT '更新时间，UTC存储',
  deleted_at datetime(3) NULL COMMENT '逻辑删除时间，NULL未删除，非空已删除不可见不可检索',
  created_platform varchar(16) NOT NULL DEFAULT 'desktop' COMMENT '创建来源端：desktop/web/mobile',
  updated_platform varchar(16) NULL COMMENT '最后更新来源端：desktop/web/mobile',
  PRIMARY KEY (id),
  KEY idx_chunk_doc (document_id, deleted_at),
  KEY idx_chunk_perm (visibility, is_current_version, deleted_at),
  KEY idx_chunk_family (family_id, is_current_version)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='切片表：向量与BM25索引的事实来源，权限版本标签落此表';

-- 表：ingestion_tasks，入库任务表：解析摘要向量化图谱异步任务状态
CREATE TABLE IF NOT EXISTS ingestion_tasks (
  id varchar(36) NOT NULL COMMENT '主键，不透明字符串ID',
  document_id varchar(36) NOT NULL COMMENT '资料ID，关联documents.id',
  document_version_id varchar(36) NULL COMMENT '资料版本ID，关联document_versions.id',
  task_type varchar(32) NOT NULL COMMENT '任务类型：parse解析/summarize摘要/embed向量化/graph建图/reprocess重新处理',
  status varchar(16) NOT NULL DEFAULT 'queued' COMMENT '状态：queued排队/running执行/succeeded成功/failed失败',
  retry_count int NOT NULL DEFAULT 0 COMMENT '重试次数',
  error_message text NULL COMMENT '失败原因',
  started_at datetime(3) NULL COMMENT '开始时间UTC',
  finished_at datetime(3) NULL COMMENT '完成时间UTC',
  created_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) COMMENT '创建时间，UTC存储',
  updated_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3) COMMENT '更新时间，UTC存储',
  deleted_at datetime(3) NULL COMMENT '逻辑删除时间，NULL未删除，非空已删除不可见不可检索',
  created_platform varchar(16) NOT NULL DEFAULT 'desktop' COMMENT '创建来源端：desktop/web/mobile',
  updated_platform varchar(16) NULL COMMENT '最后更新来源端：desktop/web/mobile',
  PRIMARY KEY (id),
  KEY idx_it_status (status, created_at),
  KEY idx_it_doc (document_id, task_type)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='入库任务表：解析摘要向量化图谱异步任务状态';


-- ---------------------------------------------------------------------
-- 聊天任务域
-- ---------------------------------------------------------------------

-- 表：conversations，会话表：聊天与任务同一实体kind区分
CREATE TABLE IF NOT EXISTS conversations (
  id varchar(36) NOT NULL COMMENT '主键，不透明字符串ID',
  owner_user_id varchar(36) NOT NULL COMMENT '所属用户ID，关联users.id',
  kind varchar(16) NOT NULL DEFAULT 'chat' COMMENT '类型：chat聊天/task任务',
  title varchar(500) NULL COMMENT '会话标题',
  model_id varchar(36) NULL COMMENT '使用模型ID，关联models.id',
  last_message_at datetime(3) NULL COMMENT '最近消息时间UTC',
  automation_id varchar(36) NULL COMMENT '自动化来源ID，关联automations.id',
  created_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) COMMENT '创建时间，UTC存储',
  updated_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3) COMMENT '更新时间，UTC存储',
  deleted_at datetime(3) NULL COMMENT '逻辑删除时间，NULL未删除，非空已删除不可见不可检索',
  created_platform varchar(16) NOT NULL DEFAULT 'desktop' COMMENT '创建来源端：desktop/web/mobile',
  updated_platform varchar(16) NULL COMMENT '最后更新来源端：desktop/web/mobile',
  PRIMARY KEY (id),
  KEY idx_conv_owner (owner_user_id, kind, last_message_at),
  KEY idx_conv_deleted (owner_user_id, deleted_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='会话表：聊天与任务同一实体kind区分';

-- 表：messages，消息表：用户提问与AI回答，评分与出处
CREATE TABLE IF NOT EXISTS messages (
  id varchar(36) NOT NULL COMMENT '主键，不透明字符串ID',
  conversation_id varchar(36) NOT NULL COMMENT '会话ID，关联conversations.id',
  role varchar(16) NOT NULL COMMENT '角色：user用户/assistant助手/system系统',
  content longtext NULL COMMENT '消息内容',
  status varchar(16) NOT NULL DEFAULT 'completed' COMMENT '状态：pending生成中/completed完成/stopped停止/failed失败',
  parent_message_id varchar(36) NULL COMMENT '父消息ID，重新生成改问关联本表id',
  score int NOT NULL DEFAULT 0 COMMENT '用户评分0到10，NULL未评分',
  model_id varchar(36) NULL COMMENT '生成模型ID，关联models.id',
  input_tokens int NOT NULL DEFAULT 0 COMMENT '输入token数',
  output_tokens int NOT NULL DEFAULT 0 COMMENT '输出token数',
  cache_hit tinyint NOT NULL DEFAULT 0 COMMENT '语义缓存命中：1是0否',
  error_message text NULL COMMENT '失败原因',
  created_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) COMMENT '创建时间，UTC存储',
  updated_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3) COMMENT '更新时间，UTC存储',
  deleted_at datetime(3) NULL COMMENT '逻辑删除时间，NULL未删除，非空已删除不可见不可检索',
  created_platform varchar(16) NOT NULL DEFAULT 'desktop' COMMENT '创建来源端：desktop/web/mobile',
  updated_platform varchar(16) NULL COMMENT '最后更新来源端：desktop/web/mobile',
  PRIMARY KEY (id),
  KEY idx_msg_conv (conversation_id, created_at),
  KEY idx_msg_score (score, created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='消息表：用户提问与AI回答，评分与出处';

-- 表：message_sources，回答出处表：逐条引用来源，引用校验依据
CREATE TABLE IF NOT EXISTS message_sources (
  id varchar(36) NOT NULL COMMENT '主键，不透明字符串ID',
  message_id varchar(36) NOT NULL COMMENT '回答消息ID，关联messages.id',
  document_id varchar(36) NULL COMMENT '来源资料ID，关联documents.id',
  chunk_id varchar(36) NULL COMMENT '来源切片ID，关联document_chunks.id',
  element_id varchar(36) NULL COMMENT '来源元素ID，关联document_elements.id',
  title varchar(500) NULL COMMENT '出处标题快照',
  page_no int NOT NULL DEFAULT 0 COMMENT '页码',
  snippet text NULL COMMENT '引用片段快照',
  sort_order int NOT NULL DEFAULT 0 COMMENT '出处顺序',
  created_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) COMMENT '创建时间，UTC存储',
  updated_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3) COMMENT '更新时间，UTC存储',
  deleted_at datetime(3) NULL COMMENT '逻辑删除时间，NULL未删除，非空已删除不可见不可检索',
  created_platform varchar(16) NOT NULL DEFAULT 'desktop' COMMENT '创建来源端：desktop/web/mobile',
  updated_platform varchar(16) NULL COMMENT '最后更新来源端：desktop/web/mobile',
  PRIMARY KEY (id),
  KEY idx_ms_msg (message_id, sort_order),
  KEY idx_ms_doc (document_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='回答出处表：逐条引用来源，引用校验依据';

-- 表：chat_attachments，聊天附件表：提问附件与消息关联
CREATE TABLE IF NOT EXISTS chat_attachments (
  id varchar(36) NOT NULL COMMENT '主键，不透明字符串ID',
  conversation_id varchar(36) NOT NULL COMMENT '会话ID，关联conversations.id',
  message_id varchar(36) NULL COMMENT '消息ID，关联messages.id',
  file_id varchar(36) NOT NULL COMMENT '文件ID，关联files.id',
  uploader_user_id varchar(36) NOT NULL COMMENT '上传者ID，关联users.id',
  created_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) COMMENT '创建时间，UTC存储',
  updated_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3) COMMENT '更新时间，UTC存储',
  deleted_at datetime(3) NULL COMMENT '逻辑删除时间，NULL未删除，非空已删除不可见不可检索',
  created_platform varchar(16) NOT NULL DEFAULT 'desktop' COMMENT '创建来源端：desktop/web/mobile',
  updated_platform varchar(16) NULL COMMENT '最后更新来源端：desktop/web/mobile',
  PRIMARY KEY (id),
  KEY idx_ca_conv (conversation_id, deleted_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='聊天附件表：提问附件与消息关联';

-- 表：conversation_shares，对话分享表：快照分享两档可见范围可撤销过期
CREATE TABLE IF NOT EXISTS conversation_shares (
  id varchar(36) NOT NULL COMMENT '主键，不透明字符串ID',
  conversation_id varchar(36) NOT NULL COMMENT '会话ID，关联conversations.id',
  creator_user_id varchar(36) NOT NULL COMMENT '创建者ID，关联users.id',
  share_token_hash varchar(255) NOT NULL COMMENT '分享令牌哈希',
  visibility varchar(16) NOT NULL DEFAULT 'internal' COMMENT '可见范围：internal企业内部/public公开链接',
  snapshot longtext NULL COMMENT '分享快照JSON文本，创建时冻结',
  expires_at datetime(3) NULL COMMENT '过期时间UTC，NULL长期',
  revoked_at datetime(3) NULL COMMENT '撤销时间UTC',
  created_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) COMMENT '创建时间，UTC存储',
  updated_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3) COMMENT '更新时间，UTC存储',
  deleted_at datetime(3) NULL COMMENT '逻辑删除时间，NULL未删除，非空已删除不可见不可检索',
  created_platform varchar(16) NOT NULL DEFAULT 'desktop' COMMENT '创建来源端：desktop/web/mobile',
  updated_platform varchar(16) NULL COMMENT '最后更新来源端：desktop/web/mobile',
  PRIMARY KEY (id),
  UNIQUE KEY uk_share_token (share_token_hash),
  KEY idx_share_conv (conversation_id, revoked_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='对话分享表：快照分享两档可见范围可撤销过期';

-- 表：semantic_cache，语义缓存表：历史事实问题缓存，时效问题禁用，带权限版本失效
CREATE TABLE IF NOT EXISTS semantic_cache (
  id varchar(36) NOT NULL COMMENT '主键，不透明字符串ID',
  question_text varchar(2000) NOT NULL COMMENT '问题原文',
  question_embedding_model varchar(200) NULL COMMENT '问题嵌入模型',
  permission_scope_hash varchar(64) NOT NULL COMMENT '权限范围哈希，不同权限不串答',
  answer longtext NULL COMMENT '缓存回答',
  sources json NULL COMMENT '出处快照JSON',
  document_versions_hash varchar(64) NULL COMMENT '依据文档版本哈希，文档更新失效',
  expires_at datetime(3) NULL COMMENT '过期时间UTC',
  hit_count bigint NOT NULL DEFAULT 0 COMMENT '命中次数',
  last_hit_at datetime(3) NULL COMMENT '最近命中时间UTC',
  created_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) COMMENT '创建时间，UTC存储',
  updated_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3) COMMENT '更新时间，UTC存储',
  deleted_at datetime(3) NULL COMMENT '逻辑删除时间，NULL未删除，非空已删除不可见不可检索',
  created_platform varchar(16) NOT NULL DEFAULT 'desktop' COMMENT '创建来源端：desktop/web/mobile',
  updated_platform varchar(16) NULL COMMENT '最后更新来源端：desktop/web/mobile',
  PRIMARY KEY (id),
  KEY idx_sc_perm (permission_scope_hash, expires_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='语义缓存表：历史事实问题缓存，时效问题禁用，带权限版本失效';


-- ---------------------------------------------------------------------
-- 插件域
-- ---------------------------------------------------------------------

-- 表：plugins，插件表：管理员上架市场插件与员工个人MCP插件
CREATE TABLE IF NOT EXISTS plugins (
  id varchar(36) NOT NULL COMMENT '主键，不透明字符串ID',
  name varchar(200) NOT NULL COMMENT '插件名',
  description varchar(1000) NULL COMMENT '插件说明',
  kind varchar(16) NOT NULL COMMENT '类型：market市场/personal个人',
  owner_user_id varchar(36) NULL COMMENT '个人插件所有者ID，关联users.id',
  mcp_url varchar(1000) NULL COMMENT 'MCP服务地址',
  transport varchar(32) NULL COMMENT '传输方式：http/sse/stdio',
  config_encrypted text NULL COMMENT '插件配置与密钥加密文本，不回显',
  recommended tinyint NOT NULL DEFAULT 0 COMMENT '市场推荐：1是0否',
  enabled tinyint NOT NULL DEFAULT 1 COMMENT '全局启用：1启用0停用',
  disabled_by_user_id varchar(36) NULL COMMENT '管理员停用人ID，关联users.id',
  disabled_at datetime(3) NULL COMMENT '停用时间UTC',
  last_test_status varchar(16) NULL DEFAULT 'untested' COMMENT '连通测试状态：ok/failed/untested',
  last_test_at datetime(3) NULL COMMENT '最近测试时间UTC',
  created_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) COMMENT '创建时间，UTC存储',
  updated_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3) COMMENT '更新时间，UTC存储',
  deleted_at datetime(3) NULL COMMENT '逻辑删除时间，NULL未删除，非空已删除不可见不可检索',
  created_platform varchar(16) NOT NULL DEFAULT 'desktop' COMMENT '创建来源端：desktop/web/mobile',
  updated_platform varchar(16) NULL COMMENT '最后更新来源端：desktop/web/mobile',
  PRIMARY KEY (id),
  KEY idx_plugin_kind (kind, enabled, deleted_at),
  KEY idx_plugin_owner (owner_user_id, deleted_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='插件表：管理员上架市场插件与员工个人MCP插件';

-- 表：user_plugins，用户已添加插件表：添加与启停状态
CREATE TABLE IF NOT EXISTS user_plugins (
  id varchar(36) NOT NULL COMMENT '主键，不透明字符串ID',
  user_id varchar(36) NOT NULL COMMENT '用户ID，关联users.id',
  plugin_id varchar(36) NOT NULL COMMENT '插件ID，关联plugins.id',
  enabled tinyint NOT NULL DEFAULT 1 COMMENT '本人启用：1启用0停用',
  created_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) COMMENT '创建时间，UTC存储',
  updated_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3) COMMENT '更新时间，UTC存储',
  deleted_at datetime(3) NULL COMMENT '逻辑删除时间，NULL未删除，非空已删除不可见不可检索',
  created_platform varchar(16) NOT NULL DEFAULT 'desktop' COMMENT '创建来源端：desktop/web/mobile',
  updated_platform varchar(16) NULL COMMENT '最后更新来源端：desktop/web/mobile',
  PRIMARY KEY (id),
  UNIQUE KEY uk_up (user_id, plugin_id),
  KEY idx_up_user (user_id, enabled)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='用户已添加插件表：添加与启停状态';


-- ---------------------------------------------------------------------
-- 自动化域
-- ---------------------------------------------------------------------

-- 表：automations，自动化定时任务表：人话频率，以创建者权限执行
CREATE TABLE IF NOT EXISTS automations (
  id varchar(36) NOT NULL COMMENT '主键，不透明字符串ID',
  owner_user_id varchar(36) NOT NULL COMMENT '创建者ID，关联users.id',
  name varchar(200) NOT NULL COMMENT '任务名',
  prompt text NULL COMMENT '执行提示词',
  frequency varchar(16) NOT NULL COMMENT '频率：daily每天/weekday工作日/weekly每周/monthly每月',
  run_time varchar(8) NOT NULL COMMENT '执行时刻HH:mm',
  weekday int NOT NULL DEFAULT 0 COMMENT '每周几1到7，weekly用',
  month_day int NOT NULL DEFAULT 0 COMMENT '每月几号，monthly用',
  enabled tinyint NOT NULL DEFAULT 1 COMMENT '启用：1启用0暂停',
  next_run_at datetime(3) NULL COMMENT '下次执行时间UTC',
  last_run_at datetime(3) NULL COMMENT '最近执行时间UTC',
  created_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) COMMENT '创建时间，UTC存储',
  updated_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3) COMMENT '更新时间，UTC存储',
  deleted_at datetime(3) NULL COMMENT '逻辑删除时间，NULL未删除，非空已删除不可见不可检索',
  created_platform varchar(16) NOT NULL DEFAULT 'desktop' COMMENT '创建来源端：desktop/web/mobile',
  updated_platform varchar(16) NULL COMMENT '最后更新来源端：desktop/web/mobile',
  PRIMARY KEY (id),
  KEY idx_auto_owner (owner_user_id, deleted_at),
  KEY idx_auto_due (enabled, next_run_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='自动化定时任务表：人话频率，以创建者权限执行';

-- 表：automation_runs，自动化执行记录表：每次执行生成任务会话并通知
CREATE TABLE IF NOT EXISTS automation_runs (
  id varchar(36) NOT NULL COMMENT '主键，不透明字符串ID',
  automation_id varchar(36) NOT NULL COMMENT '自动化任务ID，关联automations.id',
  conversation_id varchar(36) NULL COMMENT '生成会话ID，关联conversations.id',
  trigger_type varchar(16) NOT NULL DEFAULT 'schedule' COMMENT '触发：schedule定时/manual立即执行',
  status varchar(16) NOT NULL DEFAULT 'running' COMMENT '状态：running执行/succeeded成功/failed失败',
  error_message text NULL COMMENT '失败原因',
  started_at datetime(3) NULL COMMENT '开始时间UTC',
  finished_at datetime(3) NULL COMMENT '完成时间UTC',
  created_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) COMMENT '创建时间，UTC存储',
  updated_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3) COMMENT '更新时间，UTC存储',
  deleted_at datetime(3) NULL COMMENT '逻辑删除时间，NULL未删除，非空已删除不可见不可检索',
  created_platform varchar(16) NOT NULL DEFAULT 'desktop' COMMENT '创建来源端：desktop/web/mobile',
  updated_platform varchar(16) NULL COMMENT '最后更新来源端：desktop/web/mobile',
  PRIMARY KEY (id),
  KEY idx_run_auto (automation_id, created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='自动化执行记录表：每次执行生成任务会话并通知';


-- ---------------------------------------------------------------------
-- 模型设置域
-- ---------------------------------------------------------------------

-- 表：models，模型配置表：企业模型与个人模型，Key加密不回显
CREATE TABLE IF NOT EXISTS models (
  id varchar(36) NOT NULL COMMENT '主键，不透明字符串ID',
  name varchar(200) NOT NULL COMMENT '模型显示名',
  provider varchar(100) NULL COMMENT '供应商标识',
  model_name varchar(200) NOT NULL COMMENT '模型标识名',
  base_url varchar(1000) NULL COMMENT '模型服务地址，可配置切换私有化部署',
  api_key_encrypted text NULL COMMENT 'API Key加密文本，不回显',
  scope varchar(16) NOT NULL DEFAULT 'company' COMMENT '范围：company企业/personal个人',
  owner_user_id varchar(36) NULL COMMENT '个人模型所有者ID，关联users.id',
  is_default tinyint NOT NULL DEFAULT 0 COMMENT '企业默认：1是0否',
  enabled tinyint NOT NULL DEFAULT 1 COMMENT '启用：1启用0停用',
  params json NULL COMMENT '模型参数JSON，如温度上下文长度',
  last_test_status varchar(16) NULL DEFAULT 'untested' COMMENT '连通测试状态：ok/failed/untested',
  last_test_at datetime(3) NULL COMMENT '最近测试时间UTC',
  created_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) COMMENT '创建时间，UTC存储',
  updated_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3) COMMENT '更新时间，UTC存储',
  deleted_at datetime(3) NULL COMMENT '逻辑删除时间，NULL未删除，非空已删除不可见不可检索',
  created_platform varchar(16) NOT NULL DEFAULT 'desktop' COMMENT '创建来源端：desktop/web/mobile',
  updated_platform varchar(16) NULL COMMENT '最后更新来源端：desktop/web/mobile',
  PRIMARY KEY (id),
  KEY idx_model_scope (scope, enabled, deleted_at),
  KEY idx_model_owner (owner_user_id, deleted_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='模型配置表：企业模型与个人模型，Key加密不回显';

-- 表：personal_memories，个人记忆表：长期记忆，与企业知识库分开，可查看删除
CREATE TABLE IF NOT EXISTS personal_memories (
  id varchar(36) NOT NULL COMMENT '主键，不透明字符串ID',
  user_id varchar(36) NOT NULL COMMENT '用户ID，关联users.id',
  content text NULL COMMENT '记忆内容',
  source varchar(16) NOT NULL DEFAULT 'manual' COMMENT '来源：manual手动/auto自动',
  created_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) COMMENT '创建时间，UTC存储',
  updated_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3) COMMENT '更新时间，UTC存储',
  deleted_at datetime(3) NULL COMMENT '逻辑删除时间，NULL未删除，非空已删除不可见不可检索',
  created_platform varchar(16) NOT NULL DEFAULT 'desktop' COMMENT '创建来源端：desktop/web/mobile',
  updated_platform varchar(16) NULL COMMENT '最后更新来源端：desktop/web/mobile',
  PRIMARY KEY (id),
  KEY idx_pm_user (user_id, deleted_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='个人记忆表：长期记忆，与企业知识库分开，可查看删除';

-- 表：user_settings，个人设置表：一人一行
CREATE TABLE IF NOT EXISTS user_settings (
  id varchar(36) NOT NULL COMMENT '主键，不透明字符串ID',
  user_id varchar(36) NOT NULL COMMENT '用户ID，关联users.id',
  language varchar(16) NULL COMMENT '界面语言',
  default_model_id varchar(36) NULL COMMENT '默认模型ID，关联models.id',
  preferences json NULL COMMENT '其他个人偏好JSON',
  created_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) COMMENT '创建时间，UTC存储',
  updated_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3) COMMENT '更新时间，UTC存储',
  deleted_at datetime(3) NULL COMMENT '逻辑删除时间，NULL未删除，非空已删除不可见不可检索',
  created_platform varchar(16) NOT NULL DEFAULT 'desktop' COMMENT '创建来源端：desktop/web/mobile',
  updated_platform varchar(16) NULL COMMENT '最后更新来源端：desktop/web/mobile',
  PRIMARY KEY (id),
  UNIQUE KEY uk_us_user (user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='个人设置表：一人一行';

-- 表：enterprise_settings，企业设置表：单企业一行，开关与阈值
CREATE TABLE IF NOT EXISTS enterprise_settings (
  id varchar(36) NOT NULL COMMENT '主键，不透明字符串ID',
  allow_self_register tinyint NOT NULL DEFAULT 1 COMMENT '允许自注册：1开0关',
  allow_public_share tinyint NOT NULL DEFAULT 1 COMMENT '允许公开分享：1开0关',
  allow_personal_plugin tinyint NOT NULL DEFAULT 1 COMMENT '允许个人插件：1开0关',
  low_score_threshold int NOT NULL DEFAULT 6 COMMENT '低分阈值默认6分以下',
  extra json NULL COMMENT '其他企业设置JSON',
  created_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) COMMENT '创建时间，UTC存储',
  updated_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3) COMMENT '更新时间，UTC存储',
  deleted_at datetime(3) NULL COMMENT '逻辑删除时间，NULL未删除，非空已删除不可见不可检索',
  created_platform varchar(16) NOT NULL DEFAULT 'desktop' COMMENT '创建来源端：desktop/web/mobile',
  updated_platform varchar(16) NULL COMMENT '最后更新来源端：desktop/web/mobile',
  PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='企业设置表：单企业一行，开关与阈值';


-- ---------------------------------------------------------------------
-- 管理统计域
-- ---------------------------------------------------------------------

-- 表：usage_records，用量记录表：每次模型调用记token，成本控制与统计
CREATE TABLE IF NOT EXISTS usage_records (
  id varchar(36) NOT NULL COMMENT '主键，不透明字符串ID',
  user_id varchar(36) NOT NULL COMMENT '用户ID，关联users.id',
  model_id varchar(36) NULL COMMENT '模型ID，关联models.id',
  conversation_id varchar(36) NULL COMMENT '会话ID，关联conversations.id',
  message_id varchar(36) NULL COMMENT '消息ID，关联messages.id',
  platform varchar(16) NULL COMMENT '来源端：desktop/web/mobile',
  input_tokens int NOT NULL DEFAULT 0 COMMENT '输入token数',
  output_tokens int NOT NULL DEFAULT 0 COMMENT '输出token数',
  cost_amount decimal(18,6) NOT NULL DEFAULT 0 COMMENT '估算成本金额',
  cache_hit tinyint NOT NULL DEFAULT 0 COMMENT '语义缓存命中：1是0否',
  call_type varchar(32) NULL COMMENT '调用类型：chat聊天/embed向量化/summarize摘要/rerank重排序',
  created_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) COMMENT '创建时间，UTC存储',
  updated_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3) COMMENT '更新时间，UTC存储',
  deleted_at datetime(3) NULL COMMENT '逻辑删除时间，NULL未删除，非空已删除不可见不可检索',
  created_platform varchar(16) NOT NULL DEFAULT 'desktop' COMMENT '创建来源端：desktop/web/mobile',
  updated_platform varchar(16) NULL COMMENT '最后更新来源端：desktop/web/mobile',
  PRIMARY KEY (id),
  KEY idx_usage_user_time (user_id, created_at),
  KEY idx_usage_model_time (model_id, created_at),
  KEY idx_usage_platform (platform, created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='用量记录表：每次模型调用记token，成本控制与统计';

-- 表：low_score_reviews，低分复盘表：低分回答标记已复盘，回流测评集
CREATE TABLE IF NOT EXISTS low_score_reviews (
  id varchar(36) NOT NULL COMMENT '主键，不透明字符串ID',
  message_id varchar(36) NOT NULL COMMENT '低分回答消息ID，关联messages.id',
  reviewer_user_id varchar(36) NULL COMMENT '复盘人ID，关联users.id',
  review_note text NULL COMMENT '复盘备注',
  reviewed_at datetime(3) NULL COMMENT '复盘时间UTC',
  created_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) COMMENT '创建时间，UTC存储',
  updated_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3) COMMENT '更新时间，UTC存储',
  deleted_at datetime(3) NULL COMMENT '逻辑删除时间，NULL未删除，非空已删除不可见不可检索',
  created_platform varchar(16) NOT NULL DEFAULT 'desktop' COMMENT '创建来源端：desktop/web/mobile',
  updated_platform varchar(16) NULL COMMENT '最后更新来源端：desktop/web/mobile',
  PRIMARY KEY (id),
  UNIQUE KEY uk_lsr_msg (message_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='低分复盘表：低分回答标记已复盘，回流测评集';

-- 表：audit_logs，审计日志表：敏感操作全记录，含来源端，管理员查看对话也记
CREATE TABLE IF NOT EXISTS audit_logs (
  id varchar(36) NOT NULL COMMENT '主键，不透明字符串ID',
  actor_user_id varchar(36) NULL COMMENT '操作人ID，关联users.id',
  action varchar(100) NOT NULL COMMENT '操作类型',
  target_type varchar(64) NULL COMMENT '目标类型',
  target_id varchar(36) NULL COMMENT '目标ID',
  platform varchar(16) NULL COMMENT '来源端：desktop/web/mobile',
  ip_address varchar(64) NULL COMMENT '操作IP',
  detail json NULL COMMENT '操作详情JSON，不记密钥明文',
  created_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) COMMENT '创建时间，UTC存储',
  updated_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3) COMMENT '更新时间，UTC存储',
  deleted_at datetime(3) NULL COMMENT '逻辑删除时间，NULL未删除，非空已删除不可见不可检索',
  created_platform varchar(16) NOT NULL DEFAULT 'desktop' COMMENT '创建来源端：desktop/web/mobile',
  updated_platform varchar(16) NULL COMMENT '最后更新来源端：desktop/web/mobile',
  PRIMARY KEY (id),
  KEY idx_audit_actor (actor_user_id, created_at),
  KEY idx_audit_action (action, created_at),
  KEY idx_audit_target (target_type, target_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='审计日志表：敏感操作全记录，含来源端，管理员查看对话也记';


-- ---------------------------------------------------------------------
-- 通知域
-- ---------------------------------------------------------------------

-- 表：notifications，通知表：服务端保存加SSE推送，未读角标，已读全端同步
CREATE TABLE IF NOT EXISTS notifications (
  id varchar(36) NOT NULL COMMENT '主键，不透明字符串ID',
  user_id varchar(36) NOT NULL COMMENT '接收用户ID，关联users.id',
  type varchar(32) NOT NULL COMMENT '类型：access_request申请/access_approved批准/access_rejected驳回/grant_expired授权到期/grant_revoked授权撤销/automation_done自动化完成/automation_failed自动化失败/task_done任务完成/plugin_disabled插件停用/system系统',
  title varchar(300) NOT NULL COMMENT '通知标题',
  content text NULL COMMENT '通知内容',
  related_type varchar(64) NULL COMMENT '关联对象类型',
  related_id varchar(36) NULL COMMENT '关联对象ID',
  read_at datetime(3) NULL COMMENT '已读时间UTC，NULL未读',
  created_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) COMMENT '创建时间，UTC存储',
  updated_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3) COMMENT '更新时间，UTC存储',
  deleted_at datetime(3) NULL COMMENT '逻辑删除时间，NULL未删除，非空已删除不可见不可检索',
  created_platform varchar(16) NOT NULL DEFAULT 'desktop' COMMENT '创建来源端：desktop/web/mobile',
  updated_platform varchar(16) NULL COMMENT '最后更新来源端：desktop/web/mobile',
  PRIMARY KEY (id),
  KEY idx_noti_user (user_id, read_at, created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='通知表：服务端保存加SSE推送，未读角标，已读全端同步';
