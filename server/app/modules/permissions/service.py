"""权限申请审批域业务层（permissions）。

承载契约 docs/api/paths/permissions.yaml 全部业务规则：部门角色与成员、
员工管理、权限申请与审批、个人授权。依据 docs/serve/permissions-plan.md
第三节 21 条与第九节拍板：角色名未删除内唯一、成员整体替换且加回
复活旧行、成员数计入停用、建号首次强制改密标记、唯一管理员禁止
停用降级自己、恢复保留角色与授权、批准有效期 7/30/90/长期、
驳回理由必填、再撤销 409、并发审批状态条件更新防重复。
全部逻辑删除、来源端标记、审计与通知记录与业务同一事务提交，
出错抛 ApiError 走统一 Error。接口层只做参数与响应转换。
"""

# uuid：不透明字符串 ID 生成
import uuid
# datetime：UTC 时间计算，库表存 naive UTC
from datetime import datetime, timedelta, timezone

# SQLAlchemy 查询构造、聚合与条件更新
from sqlalchemy import func, or_, select, update
# SQLAlchemy 异步会话类型
from sqlalchemy.ext.asyncio import AsyncSession

# 统一业务异常
from app.core.errors import ApiError
# 分页工具：响应模型、每页条数归一化、偏移量
from app.core.pagination import PageResult, normalize_page_size, page_offset
# 密码哈希，管理员建号时用
from app.core.security import hash_password
# 账号域数据层模型：用户与审计复用，不重复映射
from app.modules.auth.models import AuditLog, User
# 账号域业务层对外函数：停用员工吊销全部会话
from app.modules.auth.service import revoke_user_sessions
# 本域数据层模型
from app.modules.permissions.models import (
    AccessGrant,
    AccessRequest,
    Notification,
    Role,
    RoleMember,
)
# 知识库域数据层资料模型：批准申请时校验资料未删除，只读模型不调其业务层防循环
from app.modules.knowledge.models import Document
# 本域出入参模型
from app.modules.permissions.schemas import (
    AccessRequestOut,
    AdminUserOut,
    GrantOut,
    PersonRefOut,
    RoleOut,
)

# 允许的来源端取值，契约固定三端
ALLOWED_PLATFORMS = {"desktop", "web", "mobile"}
# 批准有效天数可选档位，不传为长期（grant_days 存 0）
ALLOWED_VALID_DAYS = (7, 30, 90)


def _now() -> datetime:
    """取当前 UTC 时间（naive），与库表 datetime(3) 存储口径一致。

    返回值：去掉时区标记的 UTC 时间。
    """
    # 以 UTC 取当前时间后去掉时区，入库统一口径
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _new_id(
    # ID 前缀，如 rol、req、grt，区分实体类型便于排查
    prefix: str,
) -> str:
    """生成不透明字符串 ID。

    入参：prefix 前缀（角色用 rol_，role_ 加 32 位会超 varchar(36)）。
    返回值：前缀加下划线加 32 位十六进制，总长不超过 36。
    """
    # uuid4 十六进制拼前缀
    return f"{prefix}_{uuid.uuid4().hex}"


def _normalize_platform(
    # 请求头 X-Client-Platform 的原始值，可为空
    platform: str | None,
) -> str:
    """归一化来源端标记。

    入参：platform 原始来源端。
    返回值：desktop/web/mobile 之一，缺失或非法回落 desktop 保证落库非空。
    """
    # 统一小写去空格后校验
    value = (platform or "").strip().lower()
    # 合法原样返回，非法回落默认端
    return value if value in ALLOWED_PLATFORMS else "desktop"


def _iso_utc(
    # 库表 naive UTC 时间，可为空
    value: datetime | None,
) -> str | None:
    """把库表 UTC 时间转 ISO 8601 带时区字符串。

    入参：value naive UTC 时间。
    返回值：带 +00:00 的 ISO 字符串，空值返回 None 供出参省略。
    """
    # 空值返回 None，契约可选时间字段省略
    if value is None:
        return None
    # 补 UTC 时区标记后输出 ISO 格式
    return value.replace(tzinfo=timezone.utc).isoformat()


def _clean_text(
    # 待清洗文本，可为空
    value: str | None,
    # 字段名，报错 details 里指出
    field: str,
    # 为空时的人话说明
    message: str,
) -> str:
    """清洗必填文本：去首尾空格后判空。

    入参：value 文本、field 字段名、message 空值说明。
    返回值：去空格后的文本。
    异常：为空抛 400 并在 details 指出字段。
    """
    # 去首尾空格，空值按空字符串处理
    cleaned = (value or "").strip()
    # 空文本拒绝，如全空格角色名、驳回理由
    if not cleaned:
        raise ApiError(400, "invalid_argument", message, [{"field": field, "message": message}])
    # 返回清洗后文本
    return cleaned


async def _audit(
    # 数据库会话
    session: AsyncSession,
    # 操作人用户 ID
    actor_user_id: str,
    # 操作类型，如 permissions.role_create
    action: str,
    # 来源端标记
    platform: str,
    # 目标类型，如 role/user/access_request/access_grant
    target_type: str,
    # 目标 ID
    target_id: str,
    # 操作 IP，可为空
    ip_address: str | None,
    # 操作详情字典，不记密码等敏感明文，可为空
    detail: dict | None = None,
) -> None:
    """写一条审计日志，只 add 不提交，由调用方与业务变更同一事务提交。

    入参：session 会话、actor_user_id 操作人、action 操作类型、
    platform 来源端、target_type/target_id 目标、ip_address 操作 IP、
    detail 关键变更详情。
    出参：无。
    """
    # 当前时间，审计各时间字段共用
    now = _now()
    # 组装审计记录并加入会话
    session.add(
        AuditLog(
            id=_new_id("aud"),
            actor_user_id=actor_user_id,
            action=action,
            target_type=target_type,
            target_id=target_id,
            platform=platform,
            ip_address=ip_address,
            detail=detail,
            created_at=now,
            updated_at=now,
            created_platform=platform,
        )
    )


def _notify(
    # 数据库会话
    session: AsyncSession,
    # 接收用户 ID
    user_id: str,
    # 通知类型：access_request/access_approved/access_rejected/grant_revoked
    type_: str,
    # 通知标题
    title: str,
    # 通知内容
    content: str,
    # 关联对象类型
    related_type: str,
    # 关联对象 ID
    related_id: str,
    # 来源端标记
    platform: str,
) -> None:
    """写一条通知记录，只 add 不提交，推送与角标等通知域做记录先攒着。

    入参：session 会话、user_id 接收人、type_ 类型、title/content 文案、
    related_type/related_id 关联对象、platform 来源端。
    出参：无。
    """
    # 当前时间，通知各时间字段共用
    now = _now()
    # 组装通知记录并加入会话
    session.add(
        Notification(
            id=_new_id("not"),
            user_id=user_id,
            type=type_,
            title=title,
            content=content,
            related_type=related_type,
            related_id=related_id,
            created_at=now,
            updated_at=now,
            created_platform=platform,
        )
    )


async def _member_counts(
    # 数据库会话
    session: AsyncSession,
    # 角色 ID 列表
    role_ids: list[str],
) -> dict[str, int]:
    """批量统计角色成员人数。

    入参：session 会话、role_ids 角色 ID 列表。
    返回值：角色 ID 到成员人数的字典，无成员角色不在字典里。
    口径：只数未删除成员关系且成员账号未注销，停用员工计入（拍板第 5 条）。
    """
    # 空列表直接返回空字典，省一次查询
    if not role_ids:
        return {}
    # 成员关系连接用户表，排除已注销账号后按角色计数
    result = await session.execute(
        select(RoleMember.role_id, func.count())
        .join(User, User.id == RoleMember.user_id)
        .where(
            RoleMember.role_id.in_(role_ids),
            RoleMember.deleted_at.is_(None),
            User.deleted_at.is_(None),
        )
        .group_by(RoleMember.role_id)
    )
    # 组装计数字典
    return {role_id: count for role_id, count in result.all()}


def _role_out(
    # 角色数据层对象
    role: Role,
    # 成员人数
    member_count: int,
) -> RoleOut:
    """把角色数据层对象映射为契约 Role 出参。

    入参：role 角色对象、member_count 成员人数。
    返回值：RoleOut。
    """
    # 组装出参，时间转 ISO 带时区
    return RoleOut(
        id=role.id,
        name=role.name,
        description=role.description,
        memberCount=member_count,
        createdAt=_iso_utc(role.created_at) or "",
    )


async def _get_role(
    # 数据库会话
    session: AsyncSession,
    # 角色 ID
    role_id: str,
) -> Role:
    """按 ID 查未删除角色，不存在抛 404。

    入参：session 会话、role_id 角色 ID。
    返回值：Role 对象。
    异常：不存在或已逻辑删除抛 404。
    """
    # 按主键且未逻辑删除查询
    result = await session.execute(
        select(Role).where(Role.id == role_id, Role.deleted_at.is_(None))
    )
    # 取角色对象
    role = result.scalars().first()
    # 不存在统一 404，不泄露删除记录
    if role is None:
        raise ApiError(404, "not_found", "角色不存在")
    # 返回角色
    return role


async def _check_role_name_unique(
    # 数据库会话
    session: AsyncSession,
    # 待校验角色名称，已去空格
    name: str,
    # 排除的角色 ID，改名时排除自己；新建时为空
    exclude_role_id: str | None = None,
) -> None:
    """校验角色名称在未删除角色内唯一，重名抛 409。

    入参：session 会话、name 名称、exclude_role_id 排除 ID。
    出参：无，通过即返回。
    """
    # 在未删除角色里按名称查询
    stmt = select(Role.id).where(Role.name == name, Role.deleted_at.is_(None))
    # 改名时排除自己，避免原名保存误报重名
    if exclude_role_id:
        stmt = stmt.where(Role.id != exclude_role_id)
    # 执行查询
    result = await session.execute(stmt)
    # 已有同名未删除角色冲突
    if result.scalars().first() is not None:
        raise ApiError(409, "role_name_exists", "角色名称已存在")


async def list_roles(
    # 数据库会话
    session: AsyncSession,
) -> list[RoleOut]:
    """角色列表，含成员人数，按创建时间升序。

    入参：session 会话。
    返回值：RoleOut 列表，已逻辑删除角色不展示。
    """
    # 查全部未删除角色
    result = await session.execute(
        select(Role).where(Role.deleted_at.is_(None)).order_by(Role.created_at.asc())
    )
    # 取全部角色
    roles = result.scalars().all()
    # 批量统计成员人数，避免逐个查询
    counts = await _member_counts(session, [role.id for role in roles])
    # 映射出参，无成员人数为 0
    return [_role_out(role, counts.get(role.id, 0)) for role in roles]


async def create_role(
    # 数据库会话
    session: AsyncSession,
    # 操作管理员
    admin: User,
    # 角色名称
    name: str,
    # 角色说明，可为空
    description: str | None,
    # 来源端标记
    platform: str | None,
    # 请求 IP，可为空
    ip_address: str | None,
) -> RoleOut:
    """新建部门角色，名称未删除内唯一。

    入参：session 会话、admin 操作管理员、name 名称、description 说明、
    platform 来源端、ip_address 请求 IP。
    返回值：201 RoleOut，memberCount 为 0。
    异常：名称为空 400、重名 409。
    """
    # 归一化来源端
    platform = _normalize_platform(platform)
    # 名称去空格判空
    name = _clean_text(name, "name", "角色名称不能为空")
    # 说明去空格，空说明存 NULL
    description = (description or "").strip() or None
    # 重名校验，只对未删除角色判重，删除后可同名新建
    await _check_role_name_unique(session, name)
    # 当前时间
    now = _now()
    # 创建角色记录
    role = Role(
        id=_new_id("rol"),
        name=name,
        description=description,
        created_at=now,
        updated_at=now,
        created_platform=platform,
    )
    # 加入会话
    session.add(role)
    # 记审计，与业务同一事务
    await _audit(
        session, admin.id, "permissions.role_create", platform,
        "role", role.id, ip_address, {"name": name},
    )
    # 提交事务
    await session.commit()
    # 返回新角色，成员数为 0
    return _role_out(role, 0)


async def update_role(
    # 数据库会话
    session: AsyncSession,
    # 操作管理员
    admin: User,
    # 角色 ID
    role_id: str,
    # 新角色名称，未传为 None
    name: str | None,
    # 新角色说明，未传为 None，传空字符串清空
    description: str | None,
    # 请求体实际传了的字段集合，区分未传与传空
    fields: set[str],
    # 来源端标记
    platform: str | None,
    # 请求 IP，可为空
    ip_address: str | None,
) -> RoleOut:
    """修改角色名称或说明，未传字段不改。

    入参：session 会话、admin 操作管理员、role_id 角色 ID、
    name/description 新值、fields 已传字段集合、platform 来源端、
    ip_address 请求 IP。
    返回值：修改后的 RoleOut。
    异常：角色不存在 404、名称为空 400、改成已有角色名 409。
    """
    # 归一化来源端
    platform = _normalize_platform(platform)
    # 查角色，不存在 404
    role = await _get_role(session, role_id)
    # 变更详情，记审计用
    detail: dict = {}
    # 传了名称才改，去空格判空并查重（排除自己）
    if "name" in fields:
        new_name = _clean_text(name, "name", "角色名称不能为空")
        await _check_role_name_unique(session, new_name, exclude_role_id=role.id)
        detail["name"] = {"from": role.name, "to": new_name}
        role.name = new_name
    # 传了说明才改，空字符串清空为 NULL
    if "description" in fields:
        new_description = (description or "").strip() or None
        detail["description"] = {"from": role.description, "to": new_description}
        role.description = new_description
    # 更新时间与来源端
    role.updated_at = _now()
    role.updated_platform = platform
    # 记审计
    await _audit(
        session, admin.id, "permissions.role_update", platform,
        "role", role.id, ip_address, detail,
    )
    # 提交事务
    await session.commit()
    # 查成员人数组装出参
    counts = await _member_counts(session, [role.id])
    # 返回修改后角色
    return _role_out(role, counts.get(role.id, 0))


async def delete_role(
    # 数据库会话
    session: AsyncSession,
    # 操作管理员
    admin: User,
    # 角色 ID
    role_id: str,
    # 来源端标记
    platform: str | None,
    # 请求 IP，可为空
    ip_address: str | None,
) -> None:
    """逻辑删除角色，有成员也允许删，成员关系一并逻辑删除。

    入参：session 会话、admin 操作管理员、role_id 角色 ID、
    platform 来源端、ip_address 请求 IP。
    出参：无，接口返回 204。删除后成员立即失去该角色资料可见权限，
    引用该角色的资料范围记录保留但不再匹配任何人。
    异常：角色不存在 404。
    """
    # 归一化来源端
    platform = _normalize_platform(platform)
    # 查角色，不存在 404
    role = await _get_role(session, role_id)
    # 删除前成员人数，记审计
    counts = await _member_counts(session, [role.id])
    # 当前时间
    now = _now()
    # 角色逻辑删除，只打标记不物理删
    role.deleted_at = now
    role.updated_at = now
    role.updated_platform = platform
    # 成员关系一并逻辑删除
    await session.execute(
        update(RoleMember)
        .where(RoleMember.role_id == role.id, RoleMember.deleted_at.is_(None))
        .values(deleted_at=now, updated_at=now, updated_platform=platform)
    )
    # 记审计，含删除时成员人数
    await _audit(
        session, admin.id, "permissions.role_delete", platform,
        "role", role.id, ip_address,
        {"name": role.name, "memberCount": counts.get(role.id, 0)},
    )
    # 提交事务
    await session.commit()


async def _replace_role_members(
    # 数据库会话
    session: AsyncSession,
    # 角色 ID
    role_id: str,
    # 目标成员用户 ID 集合，已校验去重
    target_user_ids: set[str],
    # 来源端标记
    platform: str,
) -> tuple[list[str], list[str]]:
    """把某角色成员整体替换为目标集合，只改不提交。

    入参：session 会话、role_id 角色 ID、target_user_ids 目标成员集合、
    platform 来源端。
    返回值：(新增成员 ID 列表, 移出成员 ID 列表)，供审计记录。
    说明：移出后加回复活旧行清 deleted_at，不新插撞唯一键。
    """
    # 当前时间
    now = _now()
    # 查该角色全部成员关系，含已逻辑删除旧行（复活用）
    result = await session.execute(
        select(RoleMember).where(RoleMember.role_id == role_id)
    )
    # 现有关系按用户 ID 索引
    existing = {member.user_id: member for member in result.scalars().all()}
    # 新增与移出名单，记审计
    added: list[str] = []
    removed: list[str] = []
    # 目标成员逐个加入：有旧行复活，无旧行新建
    for user_id in target_user_ids:
        # 取已有关系
        member = existing.get(user_id)
        # 无关系新建一行
        if member is None:
            session.add(
                RoleMember(
                    id=_new_id("rmb"),
                    role_id=role_id,
                    user_id=user_id,
                    created_at=now,
                    updated_at=now,
                    created_platform=platform,
                )
            )
            added.append(user_id)
        # 旧行已逻辑删除则复活，清标记更新来源端
        elif member.deleted_at is not None:
            member.deleted_at = None
            member.updated_at = now
            member.updated_platform = platform
            added.append(user_id)
    # 现有在册成员不在目标集合的移出，逻辑删除保留记录
    for user_id, member in existing.items():
        if member.deleted_at is None and user_id not in target_user_ids:
            member.deleted_at = now
            member.updated_at = now
            member.updated_platform = platform
            removed.append(user_id)
    # 返回增减名单
    return added, removed


async def _replace_user_roles(
    # 数据库会话
    session: AsyncSession,
    # 用户 ID
    user_id: str,
    # 目标部门角色 ID 集合，已校验去重
    target_role_ids: set[str],
    # 来源端标记
    platform: str,
) -> tuple[list[str], list[str]]:
    """把某员工部门角色整体替换为目标集合，只改不提交。

    入参：session 会话、user_id 用户 ID、target_role_ids 目标角色集合、
    platform 来源端。
    返回值：(新增角色 ID 列表, 移出角色 ID 列表)，供审计记录。
    说明：与角色成员替换同一口径，移出后加回复活旧行。
    """
    # 当前时间
    now = _now()
    # 查该员工全部成员关系，含已逻辑删除旧行（复活用）
    result = await session.execute(
        select(RoleMember).where(RoleMember.user_id == user_id)
    )
    # 现有关系按角色 ID 索引
    existing = {member.role_id: member for member in result.scalars().all()}
    # 新增与移出名单，记审计
    added: list[str] = []
    removed: list[str] = []
    # 目标角色逐个加入：有旧行复活，无旧行新建
    for role_id in target_role_ids:
        # 取已有关系
        member = existing.get(role_id)
        # 无关系新建一行
        if member is None:
            session.add(
                RoleMember(
                    id=_new_id("rmb"),
                    role_id=role_id,
                    user_id=user_id,
                    created_at=now,
                    updated_at=now,
                    created_platform=platform,
                )
            )
            added.append(role_id)
        # 旧行已逻辑删除则复活
        elif member.deleted_at is not None:
            member.deleted_at = None
            member.updated_at = now
            member.updated_platform = platform
            added.append(role_id)
    # 现有在册角色不在目标集合的移出
    for role_id, member in existing.items():
        if member.deleted_at is None and role_id not in target_role_ids:
            member.deleted_at = now
            member.updated_at = now
            member.updated_platform = platform
            removed.append(role_id)
    # 返回增减名单
    return added, removed


async def set_role_members(
    # 数据库会话
    session: AsyncSession,
    # 操作管理员
    admin: User,
    # 角色 ID
    role_id: str,
    # 目标成员员工 ID 列表，可为空数组清空
    user_ids: list[str],
    # 来源端标记
    platform: str | None,
    # 请求 IP，可为空
    ip_address: str | None,
) -> RoleOut:
    """整体替换角色成员，提交列表为准，空数组清空。

    入参：session 会话、admin 操作管理员、role_id 角色 ID、
    user_ids 目标成员列表、platform 来源端、ip_address 请求 IP。
    返回值：更新后的 RoleOut。
    异常：角色不存在 404；userIds 含不存在、已注销或已停用员工
    整单 400 并在 details 指出问题 ID，不做一半。重复 ID 去重。
    """
    # 归一化来源端
    platform = _normalize_platform(platform)
    # 查角色，不存在 404
    role = await _get_role(session, role_id)
    # 重复 ID 去重，保持集合语义
    target_ids = set(user_ids)
    # 有目标成员时逐个校验存在、未注销、未停用
    if target_ids:
        # 查目标用户，未注销才算存在
        result = await session.execute(
            select(User).where(User.id.in_(target_ids), User.deleted_at.is_(None))
        )
        # 查到的用户按 ID 索引
        found = {user.id: user for user in result.scalars().all()}
        # 收集问题 ID：不存在/已注销，或已停用
        details = []
        for user_id in sorted(target_ids):
            # 取用户对象
            user = found.get(user_id)
            # 不存在或已注销
            if user is None:
                details.append({"field": "userIds", "message": f"员工不存在或已注销：{user_id}"})
            # 已停用员工不能新加入角色
            elif user.status != "active":
                details.append({"field": "userIds", "message": f"员工已停用，不能加入角色：{user_id}"})
        # 有问题整单拒绝，成员不变
        if details:
            raise ApiError(400, "invalid_argument", "成员列表包含无效员工", details)
    # 整体替换成员关系
    added, removed = await _replace_role_members(session, role.id, target_ids, platform)
    # 记审计，含增减名单
    await _audit(
        session, admin.id, "permissions.role_members_set", platform,
        "role", role.id, ip_address,
        {"addedUserIds": sorted(added), "removedUserIds": sorted(removed)},
    )
    # 提交事务
    await session.commit()
    # 查最新成员人数组装出参
    counts = await _member_counts(session, [role.id])
    # 返回更新后角色
    return _role_out(role, counts.get(role.id, 0))


async def _user_role_ids(
    # 数据库会话
    session: AsyncSession,
    # 用户 ID 列表
    user_ids: list[str],
) -> dict[str, list[str]]:
    """批量查员工所属部门角色 ID。

    入参：session 会话、user_ids 用户 ID 列表。
    返回值：用户 ID 到角色 ID 列表的字典，无角色员工不在字典里。
    口径：只算未删除成员关系且角色未删除。
    """
    # 空列表直接返回空字典
    if not user_ids:
        return {}
    # 成员关系连接角色表，排除已删除角色
    result = await session.execute(
        select(RoleMember.user_id, RoleMember.role_id)
        .join(Role, Role.id == RoleMember.role_id)
        .where(
            RoleMember.user_id.in_(user_ids),
            RoleMember.deleted_at.is_(None),
            Role.deleted_at.is_(None),
        )
        .order_by(RoleMember.created_at.asc())
    )
    # 按用户归组角色 ID
    grouped: dict[str, list[str]] = {}
    for user_id, role_id in result.all():
        grouped.setdefault(user_id, []).append(role_id)
    # 返回归组结果
    return grouped


def _admin_user_out(
    # 用户数据层对象
    user: User,
    # 所属部门角色 ID 列表
    role_ids: list[str],
) -> AdminUserOut:
    """把用户数据层对象映射为契约 AdminUser 出参。

    入参：user 用户对象、role_ids 部门角色 ID 列表。
    返回值：AdminUserOut，lastActiveAt 从未登录省略。
    """
    # 组装出参，注册来源端缺失回落 desktop 保证必填字段有值
    return AdminUserOut(
        id=user.id,
        email=user.email,
        name=user.display_name or "",
        role=user.role,
        status=user.status,
        roleIds=role_ids,
        registeredPlatform=user.registered_platform or "desktop",
        lastActiveAt=_iso_utc(user.last_login_at),
        createdAt=_iso_utc(user.created_at) or "",
    )


async def _get_admin_user(
    # 数据库会话
    session: AsyncSession,
    # 员工 ID
    user_id: str,
) -> User:
    """按 ID 查未注销员工，不存在抛 404。

    入参：session 会话、user_id 员工 ID。
    返回值：User 对象，含停用账号。
    异常：不存在或已注销抛 404。
    """
    # 按主键且未逻辑删除查询，停用账号仍在管理列表内
    result = await session.execute(
        select(User).where(User.id == user_id, User.deleted_at.is_(None))
    )
    # 取用户对象
    user = result.scalars().first()
    # 不存在统一 404
    if user is None:
        raise ApiError(404, "not_found", "员工不存在")
    # 返回用户
    return user


async def _validate_role_ids(
    # 数据库会话
    session: AsyncSession,
    # 待校验部门角色 ID 列表
    role_ids: list[str],
) -> set[str]:
    """校验部门角色 ID 全部存在且未删除，返回去重集合。

    入参：session 会话、role_ids 角色 ID 列表。
    返回值：去重后的角色 ID 集合。
    异常：有无效角色整单 400 并在 details 指出问题 ID。
    """
    # 重复 ID 去重
    target_ids = set(role_ids)
    # 空列表直接通过
    if not target_ids:
        return target_ids
    # 查未删除角色
    result = await session.execute(
        select(Role.id).where(Role.id.in_(target_ids), Role.deleted_at.is_(None))
    )
    # 查到的角色 ID 集合
    found = {row[0] for row in result.all()}
    # 无效 ID 逐个进 details
    details = [
        {"field": "roleIds", "message": f"部门角色不存在或已删除：{role_id}"}
        for role_id in sorted(target_ids - found)
    ]
    # 有无效角色整单拒绝
    if details:
        raise ApiError(400, "invalid_argument", "部门角色列表包含无效角色", details)
    # 返回去重集合
    return target_ids


async def _other_active_admin_count(
    # 数据库会话
    session: AsyncSession,
    # 排除的用户 ID，一般为被降级/停用对象
    exclude_user_id: str,
) -> int:
    """统计除某人外在职管理员人数，唯一管理员保护判断用。

    入参：session 会话、exclude_user_id 排除 ID。
    返回值：其他未注销、正常状态管理员人数。
    """
    # 统计其他在职管理员
    result = await session.execute(
        select(func.count())
        .select_from(User)
        .where(
            User.role == "admin",
            User.status == "active",
            User.deleted_at.is_(None),
            User.id != exclude_user_id,
        )
    )
    # 返回计数
    return result.scalar() or 0


async def list_admin_users(
    # 数据库会话
    session: AsyncSession,
    # 状态筛选：active/disabled，可为空
    status: str | None,
    # 部门角色筛选 ID，可为空
    role_id: str | None,
    # 姓名邮箱搜索关键词，可为空
    keyword: str | None,
    # 页码，从 1 开始
    page: int,
    # 每页条数，五档之一
    page_size: int,
) -> PageResult[AdminUserOut]:
    """员工列表，支持状态、角色筛选与姓名邮箱搜索，页码分页。

    入参：session 会话、status 状态、role_id 角色 ID、keyword 关键词、
    page 页码、page_size 每页条数。
    返回值：PageResult，items 为 AdminUserOut，不含已注销账号。
    异常：status 非法抛 400。
    """
    # 状态筛选只认契约两档
    if status is not None and status not in ("active", "disabled"):
        raise ApiError(
            400, "invalid_argument", "status 只可选 active、disabled",
            [{"field": "status", "message": "status 只可选 active、disabled"}],
        )
    # 每页条数归一化到契约五档，页码下限 1
    page_size = normalize_page_size(page_size)
    page = max(page, 1)
    # 基础条件：未注销账号
    conditions = [User.deleted_at.is_(None)]
    # 状态筛选
    if status:
        conditions.append(User.status == status)
    # 关键词对姓名和邮箱模糊匹配，转义通配符防误匹配
    if keyword and keyword.strip():
        # 转义 LIKE 通配符后拼包含匹配
        escaped = keyword.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{escaped}%"
        conditions.append(
            or_(User.display_name.like(pattern, escape="\\"), User.email.like(pattern, escape="\\"))
        )
    # 列表与计数共用查询骨架，按角色筛选时连接成员关系
    list_stmt = select(User).where(*conditions)
    count_stmt = select(func.count(func.distinct(User.id))).select_from(User).where(*conditions)
    # 角色筛选：只看该角色未删除成员关系里的员工
    if role_id:
        list_stmt = list_stmt.join(
            RoleMember,
            (RoleMember.user_id == User.id)
            & (RoleMember.role_id == role_id)
            & (RoleMember.deleted_at.is_(None)),
        )
        count_stmt = count_stmt.join(
            RoleMember,
            (RoleMember.user_id == User.id)
            & (RoleMember.role_id == role_id)
            & (RoleMember.deleted_at.is_(None)),
        )
    # 查总数
    total_result = await session.execute(count_stmt)
    # 总条数
    total = total_result.scalar() or 0
    # 查本页，按创建时间升序稳定翻页
    result = await session.execute(
        list_stmt.order_by(User.created_at.asc())
        .offset(page_offset(page, page_size))
        .limit(page_size)
    )
    # 取本页员工，去重防连接放大
    users = list({user.id: user for user in result.scalars().all()}.values())
    # 批量查部门角色
    role_map = await _user_role_ids(session, [user.id for user in users])
    # 组装分页出参
    return PageResult(
        items=[_admin_user_out(user, role_map.get(user.id, [])) for user in users],
        total=total,
        page=page,
        pageSize=page_size,
    )


async def create_admin_user(
    # 数据库会话
    session: AsyncSession,
    # 操作管理员
    admin: User,
    # 员工邮箱，已归一化
    email: str,
    # 员工姓名
    name: str,
    # 初始明文密码
    password: str,
    # 系统身份：admin/employee
    role: str,
    # 部门角色 ID 列表，可为空
    role_ids: list[str] | None,
    # 来源端标记
    platform: str | None,
    # 请求 IP，可为空
    ip_address: str | None,
) -> AdminUserOut:
    """管理员创建员工账号，初始密码首次登录强制改密。

    入参：session 会话、admin 操作管理员、email/name/password 账号信息、
    role 系统身份、role_ids 部门角色、platform 来源端、ip_address 请求 IP。
    返回值：201 AdminUserOut。
    异常：姓名为空 400、邮箱已注册（含已注销占用）409、角色无效 400。
    """
    # 归一化来源端，记入注册来源
    platform = _normalize_platform(platform)
    # 姓名去空格判空
    name = _clean_text(name, "name", "员工姓名不能为空")
    # 邮箱查重含已注销账号，与自注册口径一致
    result = await session.execute(select(User.id).where(User.email == email))
    # 邮箱已被占用冲突
    if result.scalars().first() is not None:
        raise ApiError(409, "email_exists", "邮箱已被注册")
    # 部门角色逐个校验，无效整单 400
    target_role_ids = await _validate_role_ids(session, role_ids or [])
    # 当前时间
    now = _now()
    # 创建员工：密码加盐哈希、首次改密标记置 1、注册来源记操作端
    user = User(
        id=_new_id("usr"),
        email=email,
        password_hash=hash_password(password),
        display_name=name,
        role=role,
        status="active",
        must_change_password=1,
        registered_platform=platform,
        created_at=now,
        updated_at=now,
        created_platform=platform,
    )
    # 加入会话
    session.add(user)
    # 部门角色成员关系逐个新建
    for role_id in target_role_ids:
        session.add(
            RoleMember(
                id=_new_id("rmb"),
                role_id=role_id,
                user_id=user.id,
                created_at=now,
                updated_at=now,
                created_platform=platform,
            )
        )
    # 记审计，不记初始密码明文
    await _audit(
        session, admin.id, "permissions.user_create", platform,
        "user", user.id, ip_address,
        {"email": email, "role": role, "roleIds": sorted(target_role_ids)},
    )
    # 提交事务
    await session.commit()
    # 返回新员工
    return _admin_user_out(user, sorted(target_role_ids))


async def update_admin_user(
    # 数据库会话
    session: AsyncSession,
    # 操作管理员
    admin: User,
    # 员工 ID
    user_id: str,
    # 新姓名，未传为 None
    name: str | None,
    # 新系统身份，未传为 None；把别人设为管理员传 admin
    role: str | None,
    # 新部门角色 ID 列表，未传为 None，传了整体替换
    role_ids: list[str] | None,
    # 请求体实际传了的字段集合
    fields: set[str],
    # 来源端标记
    platform: str | None,
    # 请求 IP，可为空
    ip_address: str | None,
) -> AdminUserOut:
    """修改员工姓名、系统身份、部门角色，未传字段不改，邮箱不许改。

    入参：session 会话、admin 操作管理员、user_id 员工 ID、
    name/role/role_ids 新值、fields 已传字段集合、platform 来源端、
    ip_address 请求 IP。
    返回值：修改后的 AdminUserOut。
    异常：员工不存在 404、姓名为空 400、角色无效 400、
    降级唯一管理员 409（须先把别人设为管理员，多管理员时可降级自己）。
    """
    # 归一化来源端
    platform = _normalize_platform(platform)
    # 查员工，不存在 404
    user = await _get_admin_user(session, user_id)
    # 变更详情，记审计用
    detail: dict = {}
    # 传了姓名才改，去空格判空
    if "name" in fields:
        new_name = _clean_text(name, "name", "员工姓名不能为空")
        detail["name"] = {"from": user.display_name, "to": new_name}
        user.display_name = new_name
    # 传了系统身份才改，降级唯一管理员拒绝
    if "role" in fields and role is not None and role != user.role:
        # 管理员降为员工前检查是否还有其他在职管理员
        if user.role == "admin" and role == "employee":
            if await _other_active_admin_count(session, user.id) == 0:
                raise ApiError(
                    409, "sole_admin",
                    "唯一管理员不能降级自己，须先把别人设为管理员",
                )
        detail["role"] = {"from": user.role, "to": role}
        user.role = role
    # 传了部门角色整体替换，校验无效整单 400
    if "roleIds" in fields:
        target_role_ids = await _validate_role_ids(session, role_ids or [])
        added, removed = await _replace_user_roles(session, user.id, target_role_ids, platform)
        detail["roleIds"] = {"added": sorted(added), "removed": sorted(removed)}
    # 更新时间与来源端
    user.updated_at = _now()
    user.updated_platform = platform
    # 记审计
    await _audit(
        session, admin.id, "permissions.user_update", platform,
        "user", user.id, ip_address, detail,
    )
    # 提交事务
    await session.commit()
    # 查最新部门角色组装出参
    role_map = await _user_role_ids(session, [user.id])
    # 返回修改后员工
    return _admin_user_out(user, role_map.get(user.id, []))


async def disable_admin_user(
    # 数据库会话
    session: AsyncSession,
    # 操作管理员
    admin: User,
    # 员工 ID
    user_id: str,
    # 来源端标记
    platform: str | None,
    # 请求 IP，可为空
    ip_address: str | None,
) -> AdminUserOut:
    """停用员工账号：立即不能登录、全部令牌失效，数据保留追溯。

    入参：session 会话、admin 操作管理员、user_id 员工 ID、
    platform 来源端、ip_address 请求 IP。
    返回值：停用后的 AdminUserOut，已停用重复停用直接返回当前状态。
    异常：员工不存在 404；唯一管理员停用自己 409，
    须先把别人设为管理员，多管理员时可停用自己。
    """
    # 归一化来源端
    platform = _normalize_platform(platform)
    # 查员工，不存在 404
    user = await _get_admin_user(session, user_id)
    # 已停用直接返回，不重复吊销与审计
    if user.status == "disabled":
        role_map = await _user_role_ids(session, [user.id])
        return _admin_user_out(user, role_map.get(user.id, []))
    # 停用管理员前检查是否还有其他在职管理员
    if user.role == "admin" and await _other_active_admin_count(session, user.id) == 0:
        raise ApiError(
            409, "sole_admin",
            "唯一管理员不能停用自己，须先把别人设为管理员",
        )
    # 当前时间
    now = _now()
    # 账号停用，部门角色与个人授权原样保留（拍板第 3 条）
    user.status = "disabled"
    user.disabled_at = now
    user.updated_at = now
    user.updated_platform = platform
    # 全部令牌与设备立即失效，access 下一次请求即 401
    await revoke_user_sessions(session, user.id, platform)
    # 记审计
    await _audit(
        session, admin.id, "permissions.user_disable", platform,
        "user", user.id, ip_address, {"email": user.email},
    )
    # 提交事务
    await session.commit()
    # 查部门角色组装出参，停用期间保留展示
    role_map = await _user_role_ids(session, [user.id])
    # 返回停用后员工
    return _admin_user_out(user, role_map.get(user.id, []))


async def enable_admin_user(
    # 数据库会话
    session: AsyncSession,
    # 操作管理员
    admin: User,
    # 员工 ID
    user_id: str,
    # 来源端标记
    platform: str | None,
    # 请求 IP，可为空
    ip_address: str | None,
) -> AdminUserOut:
    """恢复员工账号，部门角色与个人授权原样保留继续有效。

    入参：session 会话、admin 操作管理员、user_id 员工 ID、
    platform 来源端、ip_address 请求 IP。
    返回值：恢复后的 AdminUserOut，已正常重复恢复直接返回当前状态，
    员工用原密码重新登录。
    异常：员工不存在 404。
    """
    # 归一化来源端
    platform = _normalize_platform(platform)
    # 查员工，不存在 404
    user = await _get_admin_user(session, user_id)
    # 已正常直接返回，不重复审计
    if user.status == "active":
        role_map = await _user_role_ids(session, [user.id])
        return _admin_user_out(user, role_map.get(user.id, []))
    # 恢复正常并清停用时间，角色授权不动
    user.status = "active"
    user.disabled_at = None
    user.updated_at = _now()
    user.updated_platform = platform
    # 记审计
    await _audit(
        session, admin.id, "permissions.user_enable", platform,
        "user", user.id, ip_address, {"email": user.email},
    )
    # 提交事务
    await session.commit()
    # 查部门角色组装出参
    role_map = await _user_role_ids(session, [user.id])
    # 返回恢复后员工
    return _admin_user_out(user, role_map.get(user.id, []))


async def _user_names(
    # 数据库会话
    session: AsyncSession,
    # 用户 ID 集合
    user_ids: set[str],
) -> dict[str, str]:
    """批量查用户姓名，含已注销账号保证历史记录可展示。

    入参：session 会话、user_ids 用户 ID 集合。
    返回值：用户 ID 到姓名的字典，查不到的不在字典里。
    """
    # 空集合直接返回空字典
    if not user_ids:
        return {}
    # 按 ID 查姓名，不排除逻辑删除
    result = await session.execute(
        select(User.id, User.display_name).where(User.id.in_(user_ids))
    )
    # 组装姓名字典，姓名为空回落空字符串
    return {user_id: name or "" for user_id, name in result.all()}


def _access_request_out(
    # 申请数据层对象
    request: AccessRequest,
    # 申请人姓名
    applicant_name: str,
    # 审批人姓名，未审批为空
    reviewer_name: str | None,
) -> AccessRequestOut:
    """把申请数据层对象映射为契约 AccessRequest 出参。

    入参：request 申请对象、applicant_name 申请人姓名、
    reviewer_name 审批人姓名。
    返回值：AccessRequestOut，validDays/expiresAt 仅批准设有效期时有，
    rejectReason 仅驳回时有。
    """
    # 批准且设了有效天数才有到期时间：审批时刻加天数（UTC）
    expires_at = None
    if request.status == "approved" and request.grant_days > 0 and request.reviewed_at:
        expires_at = _iso_utc(request.reviewed_at + timedelta(days=request.grant_days))
    # 组装出参
    return AccessRequestOut(
        id=request.id,
        applicant=PersonRefOut(id=request.applicant_user_id, name=applicant_name),
        targetType=request.target_type,
        documentId=request.target_id if request.target_type == "document" else None,
        targetName=request.target_name or "",
        reason=request.reason or "",
        status=request.status,
        # 有效天数仅批准且非长期时返回，长期与未批准省略
        validDays=request.grant_days if request.status == "approved" and request.grant_days > 0 else None,
        expiresAt=expires_at,
        rejectReason=request.review_comment if request.status == "rejected" else None,
        reviewedBy=reviewer_name if request.reviewed_at else None,
        reviewedAt=_iso_utc(request.reviewed_at),
        createdAt=_iso_utc(request.created_at) or "",
        platform=request.created_platform or "desktop",
    )


async def _access_requests_out(
    # 数据库会话
    session: AsyncSession,
    # 申请对象列表
    requests: list[AccessRequest],
) -> list[AccessRequestOut]:
    """批量映射申请出参，一次查齐申请人与审批人姓名。

    入参：session 会话、requests 申请列表。
    返回值：AccessRequestOut 列表，顺序与入参一致。
    """
    # 收集申请人与审批人 ID
    user_ids = {request.applicant_user_id for request in requests}
    user_ids.update(
        request.reviewer_user_id for request in requests if request.reviewer_user_id
    )
    # 批量查姓名
    names = await _user_names(session, user_ids)
    # 逐个映射
    return [
        _access_request_out(
            request,
            names.get(request.applicant_user_id, ""),
            names.get(request.reviewer_user_id) if request.reviewer_user_id else None,
        )
        for request in requests
    ]


async def create_access_request(
    # 数据库会话
    session: AsyncSession,
    # 申请人，登录员工，管理员也可提交
    applicant: User,
    # 申请对象类型：document/database/other
    target_type: str,
    # 资料 ID，申请资料且已知时有
    document_id: str | None,
    # 申请对象名称快照
    target_name: str,
    # 申请理由
    reason: str,
    # 来源端标记
    platform: str | None,
    # 请求 IP，可为空
    ip_address: str | None,
) -> AccessRequestOut:
    """提交权限申请，同一对象已有待审批申请时防重 409。

    入参：session 会话、applicant 申请人、target_type 对象类型、
    document_id 资料 ID、target_name 对象名称、reason 理由、
    platform 来源端、ip_address 请求 IP。
    返回值：201 AccessRequestOut，状态 pending。
    异常：名称或理由为空 400；同对象待审批重复提交 409
    （同一对象按 targetType+documentId 判，documentId 为空按
    targetType+targetName 判）。提交后给全部在职管理员写通知记录。
    """
    # 归一化来源端，记入申请 platform
    platform = _normalize_platform(platform)
    # 名称与理由去空格判空
    target_name = _clean_text(target_name, "targetName", "申请对象名称不能为空")
    reason = _clean_text(reason, "reason", "申请理由不能为空")
    # 资料 ID 只在申请资料时保留，去空格后空值按未填处理
    target_id = (document_id or "").strip() or None
    if target_type != "document":
        target_id = None
    # 防重：本人同对象已有 pending 申请拒绝重复提交
    dup_stmt = select(AccessRequest.id).where(
        AccessRequest.applicant_user_id == applicant.id,
        AccessRequest.status == "pending",
        AccessRequest.deleted_at.is_(None),
        AccessRequest.target_type == target_type,
    )
    # 有资料 ID 按 ID 判同一对象，无 ID 按名称判
    if target_id:
        dup_stmt = dup_stmt.where(AccessRequest.target_id == target_id)
    else:
        dup_stmt = dup_stmt.where(
            AccessRequest.target_id.is_(None),
            AccessRequest.target_name == target_name,
        )
    # 执行防重查询
    dup_result = await session.execute(dup_stmt)
    # 已有待审批申请冲突
    if dup_result.scalars().first() is not None:
        raise ApiError(409, "request_pending", "已有相同对象的待审批申请")
    # 当前时间
    now = _now()
    # 创建申请记录，名称快照存 target_name
    request = AccessRequest(
        id=_new_id("req"),
        applicant_user_id=applicant.id,
        target_type=target_type,
        target_id=target_id,
        target_name=target_name,
        reason=reason,
        status="pending",
        grant_days=0,
        created_at=now,
        updated_at=now,
        created_platform=platform,
    )
    # 加入会话
    session.add(request)
    # 给全部在职管理员各写一条通知记录
    admin_result = await session.execute(
        select(User.id).where(
            User.role == "admin",
            User.status == "active",
            User.deleted_at.is_(None),
        )
    )
    # 逐个管理员写通知
    for (admin_id,) in admin_result.all():
        _notify(
            session, admin_id, "access_request", "新的权限申请",
            f"{applicant.display_name or ''} 申请查看「{target_name}」：{reason}",
            "access_request", request.id, platform,
        )
    # 记审计
    await _audit(
        session, applicant.id, "permissions.request_create", platform,
        "access_request", request.id, ip_address,
        {"targetType": target_type, "targetName": target_name, "documentId": target_id},
    )
    # 提交事务
    await session.commit()
    # 返回新申请
    return _access_request_out(request, applicant.display_name or "", None)


async def _list_access_requests(
    # 数据库会话
    session: AsyncSession,
    # 额外筛选条件列表
    conditions: list,
    # 页码，从 1 开始
    page: int,
    # 每页条数，五档之一
    page_size: int,
) -> PageResult[AccessRequestOut]:
    """申请列表通用查询，页码分页按提交时间倒序。

    入参：session 会话、conditions 筛选条件、page 页码、page_size 条数。
    返回值：PageResult，items 为 AccessRequestOut。
    """
    # 每页条数归一化，页码下限 1
    page_size = normalize_page_size(page_size)
    page = max(page, 1)
    # 基础条件：未逻辑删除加调用方筛选
    base_conditions = [AccessRequest.deleted_at.is_(None), *conditions]
    # 查总数
    total_result = await session.execute(
        select(func.count()).select_from(AccessRequest).where(*base_conditions)
    )
    # 总条数
    total = total_result.scalar() or 0
    # 查本页，最新申请在前
    result = await session.execute(
        select(AccessRequest)
        .where(*base_conditions)
        .order_by(AccessRequest.created_at.desc())
        .offset(page_offset(page, page_size))
        .limit(page_size)
    )
    # 取本页申请
    requests = result.scalars().all()
    # 批量映射出参
    items = await _access_requests_out(session, list(requests))
    # 组装分页出参
    return PageResult(items=items, total=total, page=page, pageSize=page_size)


def _check_request_status(
    # 状态筛选值，可为空
    status: str | None,
) -> None:
    """校验申请状态筛选只认契约三档，非法抛 400。

    入参：status 状态筛选值。
    出参：无，通过即返回。
    """
    # 非空且不在 pending/approved/rejected 内拒绝
    if status is not None and status not in ("pending", "approved", "rejected"):
        raise ApiError(
            400, "invalid_argument", "status 只可选 pending、approved、rejected",
            [{"field": "status", "message": "status 只可选 pending、approved、rejected"}],
        )


async def list_my_access_requests(
    # 数据库会话
    session: AsyncSession,
    # 当前登录员工，只看自己的申请
    applicant: User,
    # 状态筛选，可为空
    status: str | None,
    # 页码，从 1 开始
    page: int,
    # 每页条数，五档之一
    page_size: int,
) -> PageResult[AccessRequestOut]:
    """我的申请列表，按登录人过滤，可按状态筛选，页码分页。

    入参：session 会话、applicant 当前员工、status 状态、
    page 页码、page_size 条数。
    返回值：PageResult，员工只能看到自己的申请。
    """
    # 状态筛选校验
    _check_request_status(status)
    # 条件：只看本人申请
    conditions = [AccessRequest.applicant_user_id == applicant.id]
    # 状态筛选
    if status:
        conditions.append(AccessRequest.status == status)
    # 通用查询
    return await _list_access_requests(session, conditions, page, page_size)


async def list_admin_access_requests(
    # 数据库会话
    session: AsyncSession,
    # 状态筛选，缺省 pending 由接口层传入
    status: str | None,
    # 页码，从 1 开始
    page: int,
    # 每页条数，五档之一
    page_size: int,
) -> PageResult[AccessRequestOut]:
    """管理员申请列表，status 缺省 pending，页码分页。

    入参：session 会话、status 状态、page 页码、page_size 条数。
    返回值：PageResult，items 为 AccessRequestOut。
    """
    # 状态筛选校验
    _check_request_status(status)
    # 状态条件，接口层缺省传 pending
    conditions = [AccessRequest.status == status] if status else []
    # 通用查询
    return await _list_access_requests(session, conditions, page, page_size)


async def _get_access_request(
    # 数据库会话
    session: AsyncSession,
    # 申请 ID
    request_id: str,
) -> AccessRequest:
    """按 ID 查未删除申请，不存在抛 404。

    入参：session 会话、request_id 申请 ID。
    返回值：AccessRequest 对象。
    异常：不存在或已逻辑删除抛 404。
    """
    # 按主键且未逻辑删除查询
    result = await session.execute(
        select(AccessRequest).where(
            AccessRequest.id == request_id, AccessRequest.deleted_at.is_(None)
        )
    )
    # 取申请对象
    request = result.scalars().first()
    # 不存在统一 404
    if request is None:
        raise ApiError(404, "not_found", "申请不存在")
    # 返回申请
    return request


async def approve_access_request(
    # 数据库会话
    session: AsyncSession,
    # 操作管理员
    admin: User,
    # 申请 ID
    request_id: str,
    # 授权有效天数 7/30/90，为空长期
    valid_days: int | None,
    # 来源端标记
    platform: str | None,
    # 请求 IP，可为空
    ip_address: str | None,
) -> AccessRequestOut:
    """批准申请并生成个人授权，同一事务写审计与通知。

    入参：session 会话、admin 操作管理员、request_id 申请 ID、
    valid_days 有效天数（7/30/90/长期）、platform 来源端、
    ip_address 请求 IP。
    返回值：批准后的 AccessRequestOut。
    异常：申请不存在 404、已处理 409、validDays 非法 400。
    并发审批以状态条件更新为准，后到者影响行数为 0 返回 409，
    不会批出两条授权。
    """
    # 归一化来源端
    platform = _normalize_platform(platform)
    # 有效天数只认契约三档或长期
    if valid_days is not None and valid_days not in ALLOWED_VALID_DAYS:
        raise ApiError(
            400, "invalid_argument", "validDays 只可选 7、30、90，不传为长期",
            [{"field": "validDays", "message": "validDays 只可选 7、30、90，不传为长期"}],
        )
    # 查申请，不存在 404
    request = await _get_access_request(session, request_id)
    # 已处理不能重复审批
    if request.status != "pending":
        raise ApiError(409, "request_processed", "申请已被处理，不能重复审批")
    # 申请指向具体资料时，资料已删不能批准：申请记录保留，批准校验拦住，
    # 避免批出指向不存在资料的授权（知识库域拍板第 8 条）
    if request.target_type == "document" and request.target_id:
        # 查未删除资料
        doc_result = await session.execute(
            select(Document.id).where(
                Document.id == request.target_id, Document.deleted_at.is_(None)
            )
        )
        # 资料不存在或已逻辑删除，冲突拒绝批准
        if doc_result.scalars().first() is None:
            raise ApiError(409, "document_deleted", "资料已删除，不能批准该申请")
    # 当前时间，批准时刻
    now = _now()
    # 有效天数落库口径：长期存 0
    grant_days = valid_days or 0
    # 到期时间：批准时刻加天数，长期为空
    expires_at = now + timedelta(days=grant_days) if grant_days else None
    # 状态条件更新防并发重复审批，只批 pending
    result = await session.execute(
        update(AccessRequest)
        .where(
            AccessRequest.id == request.id,
            AccessRequest.status == "pending",
            AccessRequest.deleted_at.is_(None),
        )
        .values(
            status="approved",
            reviewer_user_id=admin.id,
            grant_days=grant_days,
            reviewed_at=now,
            updated_at=now,
            updated_platform=platform,
        )
    )
    # 影响行数为 0 说明已被其他管理员处理，回滚后 409
    if result.rowcount == 0:
        await session.rollback()
        raise ApiError(409, "request_processed", "申请已被处理，不能重复审批")
    # 同步内存对象供出参组装
    request.status = "approved"
    request.reviewer_user_id = admin.id
    request.grant_days = grant_days
    request.reviewed_at = now
    request.updated_at = now
    request.updated_platform = platform
    # 新建个人授权，名称快照随申请带入
    grant = AccessGrant(
        id=_new_id("grt"),
        user_id=request.applicant_user_id,
        target_type=request.target_type,
        target_id=request.target_id,
        target_name=request.target_name,
        request_id=request.id,
        expires_at=expires_at,
        created_at=now,
        updated_at=now,
        created_platform=platform,
    )
    # 加入会话
    session.add(grant)
    # 给申请人写批准通知记录
    _notify(
        session, request.applicant_user_id, "access_approved", "权限申请已批准",
        f"「{request.target_name or ''}」查看权限已批准"
        + (f"，有效期 {grant_days} 天" if grant_days else "，长期有效"),
        "access_request", request.id, platform,
    )
    # 记审计，含有效天数与授权 ID
    await _audit(
        session, admin.id, "permissions.request_approve", platform,
        "access_request", request.id, ip_address,
        {"validDays": valid_days, "grantId": grant.id},
    )
    # 提交事务：申请、授权、通知、审计一起落库
    await session.commit()
    # 批量映射出参带申请人姓名
    items = await _access_requests_out(session, [request])
    # 返回批准后申请
    return items[0]


async def reject_access_request(
    # 数据库会话
    session: AsyncSession,
    # 操作管理员
    admin: User,
    # 申请 ID
    request_id: str,
    # 驳回理由，必填展示给申请人
    reason: str,
    # 来源端标记
    platform: str | None,
    # 请求 IP，可为空
    ip_address: str | None,
) -> AccessRequestOut:
    """驳回申请，理由必填存 review_comment 申请人可见。

    入参：session 会话、admin 操作管理员、request_id 申请 ID、
    reason 驳回理由、platform 来源端、ip_address 请求 IP。
    返回值：驳回后的 AccessRequestOut。
    异常：申请不存在 404、理由为空 400、已处理 409。
    并发处理同样以状态条件更新为准。
    """
    # 归一化来源端
    platform = _normalize_platform(platform)
    # 理由去空格判空
    reason = _clean_text(reason, "reason", "驳回理由不能为空")
    # 查申请，不存在 404
    request = await _get_access_request(session, request_id)
    # 已处理不能重复审批
    if request.status != "pending":
        raise ApiError(409, "request_processed", "申请已被处理，不能重复审批")
    # 当前时间
    now = _now()
    # 状态条件更新防并发，只驳回 pending
    result = await session.execute(
        update(AccessRequest)
        .where(
            AccessRequest.id == request.id,
            AccessRequest.status == "pending",
            AccessRequest.deleted_at.is_(None),
        )
        .values(
            status="rejected",
            reviewer_user_id=admin.id,
            review_comment=reason,
            reviewed_at=now,
            updated_at=now,
            updated_platform=platform,
        )
    )
    # 影响行数为 0 说明已被处理，回滚后 409
    if result.rowcount == 0:
        await session.rollback()
        raise ApiError(409, "request_processed", "申请已被处理，不能重复审批")
    # 同步内存对象供出参组装
    request.status = "rejected"
    request.reviewer_user_id = admin.id
    request.review_comment = reason
    request.reviewed_at = now
    request.updated_at = now
    request.updated_platform = platform
    # 给申请人写驳回通知记录，含理由
    _notify(
        session, request.applicant_user_id, "access_rejected", "权限申请已驳回",
        f"「{request.target_name or ''}」查看权限申请已驳回：{reason}",
        "access_request", request.id, platform,
    )
    # 记审计，含驳回理由
    await _audit(
        session, admin.id, "permissions.request_reject", platform,
        "access_request", request.id, ip_address, {"reason": reason},
    )
    # 提交事务
    await session.commit()
    # 批量映射出参带申请人姓名
    items = await _access_requests_out(session, [request])
    # 返回驳回后申请
    return items[0]


def _grant_status(
    # 授权数据层对象
    grant: AccessGrant,
    # 判断时刻，UTC
    now: datetime,
) -> str:
    """按时间算授权状态，不落库。

    入参：grant 授权对象、now 判断时刻。
    返回值：revoked 已撤销 / expired 已过期 / active 有效。
    """
    # 撤销时间非空即已撤销
    if grant.revoked_at is not None:
        return "revoked"
    # 到期时间已过即已过期
    if grant.expires_at is not None and grant.expires_at <= now:
        return "expired"
    # 其余有效
    return "active"


async def list_grants(
    # 数据库会话
    session: AsyncSession,
    # 状态筛选：active/expired/revoked，可为空
    status: str | None,
    # 页码，从 1 开始
    page: int,
    # 每页条数，五档之一
    page_size: int,
) -> PageResult[GrantOut]:
    """个人授权列表，可按状态筛选，页码分页按授权时间倒序。

    入参：session 会话、status 状态、page 页码、page_size 条数。
    返回值：PageResult，items 为 GrantOut。
    说明：状态按时间算拼条件；已撤销记录逻辑删除保留，
    列表仍展示 revoked 状态供管理员追溯，故不按 deleted_at 过滤。
    异常：status 非法抛 400。
    """
    # 状态筛选只认契约三档
    if status is not None and status not in ("active", "expired", "revoked"):
        raise ApiError(
            400, "invalid_argument", "status 只可选 active、expired、revoked",
            [{"field": "status", "message": "status 只可选 active、expired、revoked"}],
        )
    # 每页条数归一化，页码下限 1
    page_size = normalize_page_size(page_size)
    page = max(page, 1)
    # 判断时刻，状态筛选与出参共用
    now = _now()
    # 按状态口径拼条件
    conditions = []
    if status == "active":
        # 有效：未撤销且未到期
        conditions.append(AccessGrant.revoked_at.is_(None))
        conditions.append(
            or_(AccessGrant.expires_at.is_(None), AccessGrant.expires_at > now)
        )
    elif status == "expired":
        # 已过期：未撤销且到期已过
        conditions.append(AccessGrant.revoked_at.is_(None))
        conditions.append(AccessGrant.expires_at.is_not(None))
        conditions.append(AccessGrant.expires_at <= now)
    elif status == "revoked":
        # 已撤销：撤销时间非空
        conditions.append(AccessGrant.revoked_at.is_not(None))
    # 查总数
    total_result = await session.execute(
        select(func.count()).select_from(AccessGrant).where(*conditions)
    )
    # 总条数
    total = total_result.scalar() or 0
    # 查本页，最新授权在前
    result = await session.execute(
        select(AccessGrant)
        .where(*conditions)
        .order_by(AccessGrant.created_at.desc())
        .offset(page_offset(page, page_size))
        .limit(page_size)
    )
    # 取本页授权
    grants = list(result.scalars().all())
    # 批量查被授权人姓名
    names = await _user_names(session, {grant.user_id for grant in grants})
    # 组装出参，状态按时间算
    items = [
        GrantOut(
            id=grant.id,
            user=PersonRefOut(id=grant.user_id, name=names.get(grant.user_id, "")),
            targetType=grant.target_type,
            documentId=grant.target_id if grant.target_type == "document" else None,
            targetName=grant.target_name or "",
            status=_grant_status(grant, now),
            grantedAt=_iso_utc(grant.created_at) or "",
            expiresAt=_iso_utc(grant.expires_at),
        )
        for grant in grants
    ]
    # 组装分页出参
    return PageResult(items=items, total=total, page=page, pageSize=page_size)


async def revoke_grant(
    # 数据库会话
    session: AsyncSession,
    # 操作管理员
    admin: User,
    # 授权 ID
    grant_id: str,
    # 来源端标记
    platform: str | None,
    # 请求 IP，可为空
    ip_address: str | None,
) -> None:
    """撤销个人授权，立即生效，记录逻辑删除保留审计。

    入参：session 会话、admin 操作管理员、grant_id 授权 ID、
    platform 来源端、ip_address 请求 IP。
    出参：无，接口返回 204。被撤销人写通知记录。
    异常：授权不存在 404；已撤销或已过期再撤销 409（拍板第 6 条）。
    """
    # 归一化来源端
    platform = _normalize_platform(platform)
    # 按主键查授权，含已撤销逻辑删除记录以便区分 409 与 404
    result = await session.execute(
        select(AccessGrant).where(AccessGrant.id == grant_id)
    )
    # 取授权对象
    grant = result.scalars().first()
    # 不存在统一 404
    if grant is None:
        raise ApiError(404, "not_found", "授权不存在")
    # 当前时间
    now = _now()
    # 已撤销或已过期再撤销冲突，提示已失效
    if _grant_status(grant, now) != "active":
        raise ApiError(409, "grant_inactive", "授权已撤销或已过期，不能重复撤销")
    # 记撤销人与撤销时间，同步逻辑删除保留审计
    grant.revoked_at = now
    grant.revoked_by_user_id = admin.id
    grant.deleted_at = now
    grant.updated_at = now
    grant.updated_platform = platform
    # 给被授权人写撤销通知记录
    _notify(
        session, grant.user_id, "grant_revoked", "个人授权已撤销",
        f"「{grant.target_name or ''}」查看授权已被管理员撤销",
        "access_grant", grant.id, platform,
    )
    # 记审计
    await _audit(
        session, admin.id, "permissions.grant_revoke", platform,
        "access_grant", grant.id, ip_address,
        {"userId": grant.user_id, "targetName": grant.target_name},
    )
    # 提交事务
    await session.commit()


# ---------------------------------------------------------------------
# 对外判权函数：供知识库等其他域调用，跨域不直查本域表
# ---------------------------------------------------------------------


async def user_role_ids(
    # 数据库会话
    session: AsyncSession,
    # 用户 ID
    user_id: str,
) -> set[str]:
    """查员工所属未删除部门角色 ID 集合，供资料判权等跨域调用。

    入参：session 会话、user_id 用户 ID。
    返回值：角色 ID 集合，无角色为空集合。
    口径：只算未删除成员关系且角色未删除，角色被删后不再匹配。
    """
    # 复用批量查询取单个用户
    grouped = await _user_role_ids(session, [user_id])
    # 转集合便于交集判断
    return set(grouped.get(user_id, []))


async def validate_role_ids(
    # 数据库会话
    session: AsyncSession,
    # 待校验部门角色 ID 列表
    role_ids: list[str],
) -> set[str]:
    """校验部门角色 ID 全部存在且未删除，供资料可见范围等跨域调用。

    入参：session 会话、role_ids 角色 ID 列表。
    返回值：去重后的角色 ID 集合。
    异常：有无效角色整单 400 并在 details 指出问题 ID。
    """
    # 复用本域内部校验，口径与成员设置一致
    return await _validate_role_ids(session, role_ids)


async def validate_user_ids(
    # 数据库会话
    session: AsyncSession,
    # 待校验员工 ID 列表
    user_ids: list[str],
) -> set[str]:
    """校验员工 ID 全部存在且未注销，供资料可见范围等跨域调用。

    入参：session 会话、user_ids 员工 ID 列表。
    返回值：去重后的员工 ID 集合。
    异常：有不存在或已注销员工整单 400 并在 details 指出问题 ID。
    说明：停用员工允许进名单，恢复后生效，与成员口径一致。
    """
    # 重复 ID 去重
    target_ids = set(user_ids)
    # 空列表直接通过
    if not target_ids:
        return target_ids
    # 查未注销员工，含停用账号
    result = await session.execute(
        select(User.id).where(User.id.in_(target_ids), User.deleted_at.is_(None))
    )
    # 查到的员工 ID 集合
    found = {row[0] for row in result.all()}
    # 无效 ID 逐个进 details
    details = [
        {"field": "userIds", "message": f"员工不存在或已注销：{user_id}"}
        for user_id in sorted(target_ids - found)
    ]
    # 有无效员工整单拒绝
    if details:
        raise ApiError(400, "invalid_argument", "指定人列表包含无效员工", details)
    # 返回去重集合
    return target_ids


async def has_active_document_grant(
    # 数据库会话
    session: AsyncSession,
    # 用户 ID
    user_id: str,
    # 资料 ID
    document_id: str,
) -> bool:
    """查员工对某资料是否有有效个人授权，供资料判权叠加调用。

    入参：session 会话、user_id 用户 ID、document_id 资料 ID。
    返回值：有未撤销、未到期、target_type=document 且指向本资料
    的授权返回 True，否则 False。含 admin_only 资料，批准了就能看。
    """
    # 判断时刻，授权到期口径与授权列表一致
    now = _now()
    # 查有效授权：未撤销、未逻辑删除、未到期
    result = await session.execute(
        select(func.count())
        .select_from(AccessGrant)
        .where(
            AccessGrant.user_id == user_id,
            AccessGrant.target_type == "document",
            AccessGrant.target_id == document_id,
            AccessGrant.revoked_at.is_(None),
            AccessGrant.deleted_at.is_(None),
            or_(AccessGrant.expires_at.is_(None), AccessGrant.expires_at > now),
        )
    )
    # 有一条有效即放行
    return (result.scalar() or 0) > 0
