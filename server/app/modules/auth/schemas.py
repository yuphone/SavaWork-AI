"""账号域出入参模型（auth）。

请求与响应结构按契约 docs/api/paths/auth.yaml 定义，字段小驼峰、
ID 字符串、时间 ISO 8601 带时区。库表蛇形字段在业务层映射到本模型，
不直接暴露数据库字段名。
"""

# re：邮箱格式校验正则
import re

# pydantic 基础模型、字段定义与字段校验器
from pydantic import BaseModel, ConfigDict, Field, field_validator

# 邮箱格式正则：本地部分、域名、顶级域的基本形态，服务端再以验证码确认归属
EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _validate_email(
    # 待校验的邮箱字符串
    value: str,
) -> str:
    """校验并归一化邮箱。

    入参：value 客户端传入的邮箱。
    返回值：去空格并转小写的邮箱，统一存储与比对口径。
    异常：格式不正确抛 ValueError，由全局校验处理转 400 details。
    """
    # 去首尾空格并转小写，邮箱大小写不敏感
    normalized = value.strip().lower()
    # 格式不合正则直接拒绝
    if not EMAIL_PATTERN.match(normalized):
        raise ValueError("邮箱格式不正确")
    # 返回归一化邮箱
    return normalized


class _CamelModel(BaseModel):
    """小驼峰出入参基类：字段名即契约小驼峰名，按字段名填充。"""

    # 允许按字段名构造，序列化默认用字段名（小驼峰）
    model_config = ConfigDict(populate_by_name=True)


class SetupStatusOut(_CamelModel):
    """初始化状态出参，对应 GET /setup/status。"""

    # 是否已创建第一个管理员，false 表示系统刚部署尚无人可用
    initialized: bool


class SetupAdminIn(_CamelModel):
    """初始化创建第一个管理员入参，对应 POST /setup/admin。"""

    # 一次性初始化令牌，部署时由服务端生成并打印在启动日志或配置注入
    setupToken: str = Field(min_length=1)
    # 管理员登录邮箱，同时作为账号标识
    email: str
    # 管理员密码，至少 8 位
    password: str = Field(min_length=8)
    # 管理员显示姓名，1 到 50 字
    name: str = Field(min_length=1, max_length=50)
    # 设备名称，用于常用设备列表展示，未上报可省略，与登录一致
    deviceName: str | None = None

    @field_validator("email")
    @classmethod
    def check_email(
        cls,
        # 待校验邮箱
        value: str,
    ) -> str:
        """校验邮箱字段格式并归一化，入参 value，出参归一化邮箱。"""
        # 复用统一邮箱校验
        return _validate_email(value)


class SendCodeIn(_CamelModel):
    """发送邮箱验证码入参，对应 POST /auth/verification-codes。"""

    # 接收验证码的邮箱
    email: str
    # 验证码用途：register 注册 / reset_password 忘记密码重置
    purpose: str = Field(pattern="^(register|reset_password)$")

    @field_validator("email")
    @classmethod
    def check_email(
        cls,
        # 待校验邮箱
        value: str,
    ) -> str:
        """校验邮箱字段格式并归一化，入参 value，出参归一化邮箱。"""
        # 复用统一邮箱校验
        return _validate_email(value)


class SendCodeOut(_CamelModel):
    """发送验证码出参，前端据此做有效期与重发倒计时。"""

    # 验证码有效期秒数，契约 600 秒
    expiresIn: int
    # 距下次可重发的秒数，契约 60 秒
    resendAfter: int


class RegisterIn(_CamelModel):
    """员工自注册入参，对应 POST /auth/register。"""

    # 注册邮箱，同时作为登录账号
    email: str
    # 邮箱收到的 6 位验证码
    code: str = Field(min_length=6, max_length=6)
    # 登录密码，至少 8 位
    password: str = Field(min_length=8)
    # 显示姓名，1 到 50 字
    name: str = Field(min_length=1, max_length=50)
    # 设备名称，用于常用设备列表展示，未上报可省略，与登录一致
    deviceName: str | None = None

    @field_validator("email")
    @classmethod
    def check_email(
        cls,
        # 待校验邮箱
        value: str,
    ) -> str:
        """校验邮箱字段格式并归一化，入参 value，出参归一化邮箱。"""
        # 复用统一邮箱校验
        return _validate_email(value)


class LoginIn(_CamelModel):
    """邮箱密码登录入参，对应 POST /auth/login。"""

    # 登录邮箱
    email: str
    # 登录密码
    password: str
    # 设备名称，用于常用设备列表展示，未上报可省略
    deviceName: str | None = None

    @field_validator("email")
    @classmethod
    def check_email(
        cls,
        # 待校验邮箱
        value: str,
    ) -> str:
        """校验邮箱字段格式并归一化，入参 value，出参归一化邮箱。"""
        # 复用统一邮箱校验
        return _validate_email(value)


class RefreshIn(_CamelModel):
    """刷新令牌入参，对应 POST /auth/refresh。"""

    # 当前持有的 refresh token，桌面端由主进程保管
    refreshToken: str = Field(min_length=1)


class LogoutIn(_CamelModel):
    """退出登录入参，对应 POST /auth/logout。"""

    # 当前设备的 refresh token，退出后立即失效
    refreshToken: str = Field(min_length=1)


class ResetPasswordIn(_CamelModel):
    """忘记密码重置入参，对应 POST /auth/reset-password。"""

    # 账号邮箱
    email: str
    # 邮箱收到的 6 位验证码，用途 reset_password
    code: str = Field(min_length=6, max_length=6)
    # 新密码，至少 8 位
    newPassword: str = Field(min_length=8)

    @field_validator("email")
    @classmethod
    def check_email(
        cls,
        # 待校验邮箱
        value: str,
    ) -> str:
        """校验邮箱字段格式并归一化，入参 value，出参归一化邮箱。"""
        # 复用统一邮箱校验
        return _validate_email(value)


class UpdateMeIn(_CamelModel):
    """修改个人信息入参，对应 PATCH /me，目前可改显示姓名。"""

    # 新的显示姓名，1 到 50 字，未传表示不改
    name: str | None = Field(default=None, min_length=1, max_length=50)


class DeleteMeIn(_CamelModel):
    """注销账号入参，对应 DELETE /me，须输当前密码确认。"""

    # 当前密码，确认是本人操作
    password: str = Field(min_length=1)


class ChangePasswordIn(_CamelModel):
    """修改密码入参，对应 PUT /me/password。"""

    # 当前密码
    currentPassword: str = Field(min_length=1)
    # 新密码，至少 8 位
    newPassword: str = Field(min_length=8)


class UserOut(_CamelModel):
    """登录用户出参，对应契约 User，决定界面可见范围。"""

    # 用户唯一标识，服务端生成，前端只作引用
    id: str
    # 登录邮箱，同时作为账号标识展示
    email: str
    # 显示姓名，用于界面称呼与消息归属展示
    name: str
    # 账号角色：admin 管理员 / employee 普通员工
    role: str
    # 注册来源端：desktop / web / mobile，未记录时省略
    registeredPlatform: str | None = None
    # 头像地址，未设置时省略，界面显示默认头像
    avatarUrl: str | None = None
    # 是否须强制改密：管理员建号后首次登录为 true，客户端弹出强制改密页，
    # 改完才进主界面；自注册与已改密用户为 false。登录、刷新、个人信息都带
    mustChangePassword: bool = False


class AuthSessionOut(_CamelModel):
    """登录会话出参，对应契约 AuthSession，双令牌机制。"""

    # 短期访问令牌，请求时放 Authorization 头，只存内存不落盘
    accessToken: str
    # 刷新令牌，每次使用轮换、旧令牌作废
    refreshToken: str
    # accessToken 有效期秒数，前端据此提前刷新，契约 1800
    expiresIn: int
    # 当前登录用户
    user: UserOut


class DeviceOut(_CamelModel):
    """登录设备出参，对应契约 Device，常用设备列表条目。"""

    # 设备标识，移除设备时以此定位
    id: str
    # 设备名称，登录时客户端上报，未上报时省略
    name: str | None = None
    # 来源端：desktop / web / mobile
    platform: str
    # 最近活跃时间，ISO 8601 带时区字符串
    lastActiveAt: str
    # 是否为当前请求所在的设备，界面标注当前设备
    current: bool


class DeviceListOut(_CamelModel):
    """常用设备列表出参，对应 GET /me/devices。"""

    # 设备条目列表，按最近活跃倒序
    items: list[DeviceOut]
