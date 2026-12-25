"""应用配置模块。

用 pydantic-settings 从环境变量与 .env 文件读取配置，
所有连接信息与密钥都走配置，不写死在代码里。
"""

# functools.lru_cache：配置单例缓存，避免重复解析环境变量
from functools import lru_cache

# pydantic-settings 基础配置类与配置字典类型
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """服务端全局配置类。

    字段与 .env.example 一一对应，环境变量名即字段大写形式。
    """

    # pydantic 配置：从 .env 读取、忽略未声明变量、字段名不区分大小写
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", case_sensitive=False)

    # 应用名，用于日志与接口文档标题
    app_name: str = "SavaWork"
    # 运行环境：development 开发 / production 生产
    app_env: str = "development"
    # 监听地址，默认只听本机，由反向代理对外
    app_host: str = "127.0.0.1"
    # 监听端口
    app_port: int = 8000

    # MySQL 主机地址，唯一事实来源库
    mysql_host: str = "127.0.0.1"
    # MySQL 端口
    mysql_port: int = 3306
    # MySQL 数据库名
    mysql_database: str = "savawork"
    # MySQL 账号
    mysql_user: str = "savawork"
    # MySQL 密码，只从环境变量读，不入库
    mysql_password: str = ""

    # Redis 主机地址，缓存、队列、验证码与令牌状态
    redis_host: str = "127.0.0.1"
    # Redis 端口
    redis_port: int = 6379
    # Redis 密码，无密码为空字符串
    redis_password: str = ""
    # Redis 逻辑库编号
    redis_db: int = 0

    # 双令牌签名密钥，部署时注入随机长字符串
    jwt_secret_key: str = ""
    # access 令牌有效分钟数，契约 30 分钟
    access_token_expire_minutes: int = 30
    # refresh 令牌有效天数，契约 30 天轮换顺延
    refresh_token_expire_days: int = 30
    # 密钥加密主密钥，Fernet 加密模型 Key 与插件密钥；32 字节
    # urlsafe base64，生成方法见 .env.example；未配置或格式非法
    # 时 main 入口启动校验失败拒绝启动，不静默存明文
    encryption_key: str = ""
    # 一次性初始化令牌，部署时配置；为空则进程生成并打印日志，初始化后失效
    setup_token: str = ""

    # 文件存储类型：local 本地目录 / s3 对象存储，配置切换
    file_storage_type: str = "local"
    # 本地文件存储根目录
    file_storage_local_dir: str = "./data/files"
    # S3 兼容存储接入地址，local 时为空
    s3_endpoint: str = ""
    # S3 存储桶名
    s3_bucket: str = ""
    # S3 访问密钥标识
    s3_access_key: str = ""
    # S3 访问密钥，只从环境变量读
    s3_secret_key: str = ""
    # 资料单文件上传大小上限，单位 MB，契约默认 200MB，正式部署可按磁盘与带宽调
    document_max_upload_mb: int = 200
    # 可执行文件扩展名清单，逗号分隔不带点；命中的资料隔离存放不执行不解析，
    # 格式不限不设允许白名单，本清单只决定隔离；魔数识别在知识库业务层
    executable_extensions: str = (
        "exe,dll,com,scr,msi,bat,cmd,sh,bash,zsh,ps1,vbs,wsf,jse,"
        "jar,war,class,apk,ipa,dmg,pkg,deb,rpm,appimage,bin,run,elf,so,dylib,sys,drv,ocx,cpl"
    )

    # Milvus 向量库主机，后续检索阶段启用
    milvus_host: str = "127.0.0.1"
    # Milvus 端口
    milvus_port: int = 19530
    # Neo4j 图数据库连接地址，后续检索阶段启用
    neo4j_uri: str = "bolt://127.0.0.1:7687"
    # Neo4j 账号
    neo4j_user: str = "neo4j"
    # Neo4j 密码，只从环境变量读
    neo4j_password: str = ""

    # SMTP 服务器地址，验证码邮件发送；为空表示未配置邮件，发送走占位日志
    smtp_host: str = ""
    # SMTP 端口：465 带 SSL、25 不带 SSL
    smtp_port: int = 465
    # SMTP 登录账号，一般为完整邮箱地址
    smtp_username: str = ""
    # SMTP 登录密码或授权码，只从环境变量读，不入库
    smtp_password: str = ""
    # 发件人地址，为空时用 SMTP 登录账号
    smtp_from: str = ""
    # 是否使用 SSL：true 走 SMTP_SSL；端口 465 时即使未开也自动 SSL
    smtp_use_ssl: bool = False

    @property
    def mysql_async_url(self) -> str:
        """拼 SQLAlchemy 异步 MySQL 连接串。

        返回值：mysql+aiomysql://账号:密码@主机:端口/库名 形式的连接串。
        """
        # 连接串各段来自配置字段，驱动固定 aiomysql
        return (
            f"mysql+aiomysql://{self.mysql_user}:{self.mysql_password}"
            f"@{self.mysql_host}:{self.mysql_port}/{self.mysql_database}"
        )


@lru_cache
def get_settings() -> Settings:
    """获取全局配置单例。

    返回值：Settings 配置对象，全进程共用一份，lru_cache 保证只解析一次。
    """
    # 首次调用时从环境变量与 .env 构建配置
    return Settings()
