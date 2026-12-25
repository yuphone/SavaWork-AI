"""权限申请审批域出入参模型（permissions）。

请求与响应结构按契约 docs/api/paths/permissions.yaml 定义，字段小驼峰、
ID 字符串、时间 ISO 8601 带时区。库表蛇形字段在业务层映射到本模型，
不直接暴露数据库字段名。校验长度与枚举与契约一致。
"""

# pydantic 基础模型、字段定义与字段校验器
from pydantic import BaseModel, ConfigDict, Field, field_validator

# 邮箱校验复用账号域统一口径（去空格转小写、格式正则）
from app.modules.auth.schemas import _validate_email


class _CamelModel(BaseModel):
    """小驼峰出入参基类：字段名即契约小驼峰名，按字段名填充。"""

    # 允许按字段名构造，序列化默认用字段名（小驼峰）
    model_config = ConfigDict(populate_by_name=True)


class RoleOut(_CamelModel):
    """部门角色出参，对应契约 Role。"""

    # 角色唯一标识，资料可见范围以此引用
    id: str
    # 角色名称，如销售部
    name: str
    # 角色说明，未填写时省略
    description: str | None = None
    # 当前成员人数，含停用员工、不含已注销
    memberCount: int
    # 创建时间，ISO 8601 带时区字符串
    createdAt: str


class RoleListOut(_CamelModel):
    """角色列表出参，对应 GET /roles，不分页全量返回。"""

    # 角色条目列表
    items: list[RoleOut]


class CreateRoleIn(_CamelModel):
    """新建角色入参，对应 POST /roles。"""

    # 角色名称，如销售部、财务部，企业内唯一，1 到 50 字
    name: str = Field(min_length=1, max_length=50)
    # 角色说明，可选，最多 200 字
    description: str | None = Field(default=None, max_length=200)


class UpdateRoleIn(_CamelModel):
    """修改角色入参，对应 PATCH /roles/{roleId}，未传字段不改。"""

    # 角色名称，未传不改，传了 1 到 50 字
    name: str | None = Field(default=None, min_length=1, max_length=50)
    # 角色说明，未传不改，传空字符串可清空，最多 200 字
    description: str | None = Field(default=None, max_length=200)


class SetRoleMembersIn(_CamelModel):
    """设置角色成员入参，对应 PUT /roles/{roleId}/members，整体替换。"""

    # 成员员工标识列表，可为空数组表示清空成员
    userIds: list[str]


class AdminUserOut(_CamelModel):
    """管理员视角员工出参，对应契约 AdminUser。"""

    # 员工唯一标识
    id: str
    # 邮箱，登录账号
    email: str
    # 姓名
    name: str
    # 系统身份：admin 管理员 / employee 员工
    role: str
    # 账号状态：active 正常 / disabled 已停用
    status: str
    # 所属部门角色标识列表
    roleIds: list[str]
    # 注册来源端：desktop / web / mobile
    registeredPlatform: str
    # 最近活跃时间，从未登录时省略，ISO 8601 带时区字符串
    lastActiveAt: str | None = None
    # 账号创建时间，ISO 8601 带时区字符串
    createdAt: str


class CreateAdminUserIn(_CamelModel):
    """管理员创建员工入参，对应 POST /admin/users。"""

    # 员工邮箱，登录账号，企业内唯一
    email: str
    # 员工姓名，1 到 50 字
    name: str = Field(min_length=1, max_length=50)
    # 初始密码，8 到 64 字，首次登录强制修改
    password: str = Field(min_length=8, max_length=64)
    # 系统身份：admin 管理员 / employee 员工，缺省 employee
    role: str = Field(default="employee", pattern="^(admin|employee)$")
    # 部门角色标识列表，可选
    roleIds: list[str] | None = None

    @field_validator("email")
    @classmethod
    def check_email(
        cls,
        # 待校验邮箱
        value: str,
    ) -> str:
        """校验邮箱字段格式并归一化，入参 value，出参归一化邮箱。"""
        # 复用账号域统一邮箱校验
        return _validate_email(value)


class UpdateAdminUserIn(_CamelModel):
    """修改员工入参，对应 PATCH /admin/users/{userId}，未传字段不改。

    把别人设为管理员就在这里传 role=admin；roleIds 传了整体替换。
    """

    # 员工姓名，未传不改，传了 1 到 50 字
    name: str | None = Field(default=None, min_length=1, max_length=50)
    # 系统身份：admin 管理员 / employee 员工，未传不改
    role: str | None = Field(default=None, pattern="^(admin|employee)$")
    # 部门角色标识列表，传了整体替换，未传不动
    roleIds: list[str] | None = None


class PersonRefOut(_CamelModel):
    """人员引用出参：申请人/被授权人的 id 与姓名。"""

    # 人员标识
    id: str
    # 人员姓名
    name: str


class AccessRequestOut(_CamelModel):
    """权限申请出参，对应契约 AccessRequest。"""

    # 申请唯一标识
    id: str
    # 申请人
    applicant: PersonRefOut
    # 申请对象类型：document 资料 / database 数据库 / other 其他
    targetType: str
    # 资料标识，申请对象是资料且已知时有
    documentId: str | None = None
    # 申请对象名称快照
    targetName: str
    # 申请理由
    reason: str
    # 审批状态：pending 待审批 / approved 已批准 / rejected 已驳回
    status: str
    # 批准时的授权有效天数，长期有效或未批准时省略
    validDays: int | None = None
    # 授权到期时间，批准且设了有效期时有，ISO 8601 带时区字符串
    expiresAt: str | None = None
    # 驳回理由，驳回时有
    rejectReason: str | None = None
    # 审批人姓名，已处理时有
    reviewedBy: str | None = None
    # 审批时间，已处理时有，ISO 8601 带时区字符串
    reviewedAt: str | None = None
    # 提交时间，ISO 8601 带时区字符串
    createdAt: str
    # 提交来源端：desktop / web / mobile
    platform: str


class CreateAccessRequestIn(_CamelModel):
    """提交权限申请入参，对应 POST /access-requests。"""

    # 申请对象类型：document 资料 / database 数据库 / other 其他
    targetType: str = Field(pattern="^(document|database|other)$")
    # 资料标识，targetType 为 document 且已知时填
    documentId: str | None = None
    # 申请对象名称，展示给管理员，1 到 200 字
    targetName: str = Field(min_length=1, max_length=200)
    # 申请理由，必填供管理员判断，1 到 500 字
    reason: str = Field(min_length=1, max_length=500)


class ApproveAccessRequestIn(_CamelModel):
    """批准申请入参，对应 POST /admin/access-requests/{requestId}/approve。

    请求体可不传（长期有效），传了 validDays 只接受 7/30/90。
    """

    # 授权有效天数，可选 7、30、90，不传为长期有效
    validDays: int | None = None

    @field_validator("validDays")
    @classmethod
    def check_valid_days(
        cls,
        # 待校验有效天数，可为空表示长期
        value: int | None,
    ) -> int | None:
        """校验有效天数只接受 7/30/90，入参 value，出参原值或抛错转 400。"""
        # 非空且不在契约三档内拒绝
        if value is not None and value not in (7, 30, 90):
            raise ValueError("validDays 只可选 7、30、90，不传为长期")
        # 返回原值
        return value


class RejectAccessRequestIn(_CamelModel):
    """驳回申请入参，对应 POST /admin/access-requests/{requestId}/reject。"""

    # 驳回理由，必填展示给申请人，1 到 500 字
    reason: str = Field(min_length=1, max_length=500)


class GrantOut(_CamelModel):
    """个人授权出参，对应契约 Grant，状态按时间算不落库。"""

    # 授权唯一标识，撤销时以此定位
    id: str
    # 被授权员工
    user: PersonRefOut
    # 授权对象类型：document 资料 / database 数据库 / other 其他
    targetType: str
    # 资料标识，对象是资料时有
    documentId: str | None = None
    # 授权对象名称快照
    targetName: str
    # 状态：active 有效 / expired 已过期 / revoked 已撤销
    status: str
    # 授权开始时间，ISO 8601 带时区字符串
    grantedAt: str
    # 到期时间，长期有效时省略，ISO 8601 带时区字符串
    expiresAt: str | None = None
