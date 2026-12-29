-- 增量 SQL 037：分享表补 owner_user_id
ALTER TABLE conversation_shares ADD COLUMN owner_user_id varchar(36) NULL COMMENT '分享创建人用户ID' AFTER conversation_id;
SELECT COLUMN_NAME,COLUMN_TYPE FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='conversation_shares' AND COLUMN_NAME='owner_user_id';
