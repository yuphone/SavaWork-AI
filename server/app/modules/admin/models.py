"""管理统计域数据层（admin）。

本域无自有表，不重复映射其他域表模型，统计与查询直接
复用既有表（口径与模型域复用 EnterpriseSettings 一致）：
- usage_records 用量记录，聊天域 UsageRecord；
- low_score_reviews 低分复盘，聊天域 LowScoreReview；
- conversations/messages 会话消息，聊天域 Conversation/Message；
- audit_logs 审计日志，账号域 AuditLog；
- users/enterprise_settings 员工与低分阈值，账号域
  User/EnterpriseSettings；
- models 模型配置，模型域 ModelConfig（按模型拆分取名称）。
表结构由 001_init.sql 建表、005_chat.sql 补低分状态与
用量估算列，本域增量 011_admin_stats.sql 只补统计查询
索引不加列。引用入口在 service，本文件只留说明防误建
重复映射导致 SQLAlchemy 表冲突。
"""
