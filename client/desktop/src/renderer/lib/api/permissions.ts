/**
 * 权限/申请/审批域 API 封装：部门角色、员工管理、权限申请审批与个人授权。
 *
 * 接口与字段按契约 docs/api/paths/permissions.yaml，统一经 apiFetch 发出
 * （自动带 access 令牌与 X-Client-Platform 来源端标记）。页面只调这里的
 * 函数，不各自拼路径；出错抛 ApiError，页面按状态码准确提示，
 * 409 冲突（重名、唯一管理员、重复审批、重复撤销）文案以服务端 message 为准。
 */
import { apiFetch, ApiError } from './client'

/** 页码分页响应（契约 PageInfo + items）：列表类接口共用。 */
export interface PageResult<T> {
  /** 本页条目列表。 */
  items: T[]
  /** 符合筛选条件的总条数，分页器据此算总页数。 */
  total: number
  /** 当前页码，从 1 开始。 */
  page: number
  /** 每页条数，可选 10/20/30/50/100。 */
  pageSize: number
}

/** 部门角色（契约 Role）：管理员自建，资料可见范围按它圈人。 */
export interface DeptRole {
  /** 角色唯一标识，成员与资料范围以此引用，改名不受影响。 */
  id: string
  /** 角色名称，如销售部，企业内唯一。 */
  name: string
  /** 角色说明，未填写时为 null 或缺省。 */
  description?: string | null
  /** 当前成员人数，含停用员工、不含已注销（服务端口径）。 */
  memberCount: number
  /** 创建时间，ISO 8601 带时区。 */
  createdAt: string
}

/** 管理员视角的员工条目（契约 AdminUser）。 */
export interface AdminUser {
  /** 员工唯一标识，修改/停用/恢复以此定位。 */
  id: string
  /** 邮箱，登录账号，不可修改。 */
  email: string
  /** 姓名。 */
  name: string
  /** 系统身份：admin 管理员、employee 员工；把别人设为管理员即改此字段。 */
  role: 'admin' | 'employee'
  /** 账号状态：active 正常、disabled 已停用（离职或注销）。 */
  status: 'active' | 'disabled'
  /** 所属部门角色标识列表，可多选、可为空。 */
  roleIds: string[]
  /** 注册来源端：desktop 桌面端、web 网页端、mobile 手机端。 */
  registeredPlatform: 'desktop' | 'web' | 'mobile'
  /** 最近活跃时间，从未登录时为 null 或缺省。 */
  lastActiveAt?: string | null
  /** 账号创建时间，ISO 8601 带时区。 */
  createdAt: string
}

/** 申请/授权对象类型（契约 targetType）：资料、数据库、其他。 */
export type AccessTargetType = 'document' | 'database' | 'other'

/** 权限申请（契约 AccessRequest）：员工申请查看无权对象，管理员审批。 */
export interface AccessRequest {
  /** 申请唯一标识，批准/驳回以此定位。 */
  id: string
  /** 申请人引用。 */
  applicant: {
    /** 申请人标识。 */
    id: string
    /** 申请人姓名。 */
    name: string
  }
  /** 申请对象类型。 */
  targetType: AccessTargetType
  /** 资料标识，申请对象是资料且已知时有。 */
  documentId?: string | null
  /** 申请对象名称快照，展示给管理员与申请人。 */
  targetName: string
  /** 申请理由，申请人填写。 */
  reason: string
  /** 审批状态：pending 待审批、approved 已批准、rejected 已驳回。 */
  status: 'pending' | 'approved' | 'rejected'
  /** 批准时的授权有效天数（7/30/90），长期有效或未批准时为 null 或缺省。 */
  validDays?: number | null
  /** 授权到期时间，批准且设了有效期时有，ISO 8601 带时区。 */
  expiresAt?: string | null
  /** 驳回理由，驳回时有，展示给申请人。 */
  rejectReason?: string | null
  /** 审批人姓名，已处理时有。 */
  reviewedBy?: string | null
  /** 审批时间，已处理时有，ISO 8601 带时区。 */
  reviewedAt?: string | null
  /** 提交时间，ISO 8601 带时区。 */
  createdAt: string
  /** 提交来源端：desktop 桌面端、web 网页端、mobile 手机端。 */
  platform: 'desktop' | 'web' | 'mobile'
}

/** 个人授权（契约 Grant）：审批批准后产生，可到期、可撤销。 */
export interface Grant {
  /** 授权唯一标识，撤销时以此定位。 */
  id: string
  /** 被授权员工引用。 */
  user: {
    /** 员工标识。 */
    id: string
    /** 员工姓名。 */
    name: string
  }
  /** 授权对象类型。 */
  targetType: AccessTargetType
  /** 资料标识，对象是资料时有。 */
  documentId?: string | null
  /** 授权对象名称快照。 */
  targetName: string
  /** 状态：active 有效、expired 已过期、revoked 已撤销。 */
  status: 'active' | 'expired' | 'revoked'
  /** 授权开始时间，ISO 8601 带时区。 */
  grantedAt: string
  /** 到期时间，长期有效时为 null 或缺省，ISO 8601 带时区。 */
  expiresAt?: string | null
}

/**
 * 把查询参数拼成 query string：空值（undefined/空串）不带，避免服务端把空串当筛选值。
 * @param params 参数表，值可为字符串、数字或空。
 * @returns 以 ? 开头的查询串；无有效参数时为空串。
 */
function query(params: Record<string, string | number | undefined>): string {
  // search：URLSearchParams 负责编码关键词等含特殊字符的值
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== '') search.set(key, String(value))
  }
  // text：拼好的参数串（不带问号），为空表示无参数
  const text = search.toString()
  return text ? `?${text}` : ''
}

/**
 * 角色列表（GET /roles，管理员）：不分页全量返回，成员人数含停用员工。
 * @returns 角色条目列表。
 * @throws ApiError：401 登录失效、403 非管理员、status 0 服务端不可达。
 */
export async function listRoles(): Promise<DeptRole[]> {
  // result：契约返回 { items } 包裹的角色列表
  const result = await apiFetch<{ items: DeptRole[] }>('/roles')
  return result.items
}

/**
 * 新建角色（POST /roles，管理员）。
 * @param name 角色名称，企业内唯一，1-50 字。
 * @param description 角色说明，可选，最多 200 字；空串按未填写处理不传。
 * @returns 已创建的角色，成员人数为 0。
 * @throws ApiError：409 角色名称已存在、400 参数不合法。
 */
export async function createRole(name: string, description?: string): Promise<DeptRole> {
  return apiFetch<DeptRole>('/roles', {
    method: 'POST',
    body: JSON.stringify({
      name,
      ...(description?.trim() ? { description: description.trim() } : {}),
    }),
  })
}

/**
 * 修改角色名称/说明（PATCH /roles/{roleId}，管理员）：只改角色本身，
 * 成员与资料范围按 ID 引用不受改名影响；说明传空串可清空。
 * @param roleId 角色标识。
 * @param patch 要改的字段：name 名称、description 说明，未传不改。
 * @returns 修改后的角色。
 * @throws ApiError：409 名称已被其他角色占用、404 角色不存在。
 */
export async function updateRole(
  roleId: string,
  patch: { name?: string; description?: string },
): Promise<DeptRole> {
  return apiFetch<DeptRole>(`/roles/${encodeURIComponent(roleId)}`, {
    method: 'PATCH',
    body: JSON.stringify(patch),
  })
}

/**
 * 删除角色（DELETE /roles/{roleId}，管理员）：逻辑删除只打标记，
 * 有成员也允许删，成员随即失去该角色带来的资料可见权限。
 * @param roleId 角色标识。
 * @throws ApiError：404 角色不存在。
 */
export async function deleteRole(roleId: string): Promise<void> {
  await apiFetch<void>(`/roles/${encodeURIComponent(roleId)}`, { method: 'DELETE' })
}

/**
 * 设置角色成员（PUT /roles/{roleId}/members，管理员）：以提交列表为准整体替换，
 * 传空数组清空成员，变更立即生效。
 * @param roleId 角色标识。
 * @param userIds 成员员工标识列表（含停用员工，恢复后权限原样保留）。
 * @returns 更新后的角色（含新成员人数）。
 * @throws ApiError：400 列表含不存在的员工、404 角色不存在。
 */
export async function setRoleMembers(roleId: string, userIds: string[]): Promise<DeptRole> {
  return apiFetch<DeptRole>(`/roles/${encodeURIComponent(roleId)}/members`, {
    method: 'PUT',
    body: JSON.stringify({ userIds }),
  })
}

/** 员工列表查询参数（GET /admin/users）。 */
export interface AdminUserQuery {
  /** 按账号状态筛选：active 正常、disabled 已停用；不传为全部。 */
  status?: 'active' | 'disabled'
  /** 按部门角色标识筛选；不传为全部。 */
  roleId?: string
  /** 姓名或邮箱搜索关键词；不传为不搜索。 */
  keyword?: string
  /** 页码，从 1 开始。 */
  page: number
  /** 每页条数，可选 10/20/30/50/100。 */
  pageSize: number
}

/**
 * 员工列表（GET /admin/users，管理员）：状态、角色筛选与姓名邮箱搜索，页码分页。
 * @param params 查询参数，见 AdminUserQuery。
 * @returns 本页员工与分页信息。
 * @throws ApiError：401 登录失效、403 非管理员。
 */
export async function listAdminUsers(params: AdminUserQuery): Promise<PageResult<AdminUser>> {
  return apiFetch<PageResult<AdminUser>>(`/admin/users${query({ ...params })}`)
}

/**
 * 拉全部员工（逐页取完）：角色成员展示与设置成员多选需要全量名单，
 * 员工列表接口本身分页，这里按每页 100 条循环取到总数为止。
 * @returns 全部员工条目（含停用，分类展示由页面处理）。
 * @throws ApiError：同 listAdminUsers。
 */
export async function listAllAdminUsers(): Promise<AdminUser[]> {
  // all：逐页累积的全部员工
  const all: AdminUser[] = []
  // page：当前拉取页码，从 1 开始，取满总数后停
  let page = 1
  for (;;) {
    // result：本页员工与总数
    const result = await listAdminUsers({ page, pageSize: 100 })
    all.push(...result.items)
    if (all.length >= result.total || result.items.length === 0) return all
    page += 1
  }
}

/** 管理员建号入参（POST /admin/users）。 */
export interface CreateAdminUserInput {
  /** 员工邮箱，登录账号，企业内唯一。 */
  email: string
  /** 员工姓名，1-50 字。 */
  name: string
  /** 初始密码，8-64 字，员工首次登录强制修改。 */
  password: string
  /** 系统身份：admin 管理员、employee 员工。 */
  role: 'admin' | 'employee'
  /** 部门角色标识列表，可多选、可为空。 */
  roleIds: string[]
}

/**
 * 管理员创建员工账号（POST /admin/users）：初始密码由管理员设定，
 * 员工首次登录必须改密码（mustChangePassword 门禁）。
 * @param input 建号信息，见 CreateAdminUserInput。
 * @returns 已创建的员工条目。
 * @throws ApiError：409 邮箱已被注册、400 参数不合法。
 */
export async function createAdminUser(input: CreateAdminUserInput): Promise<AdminUser> {
  return apiFetch<AdminUser>('/admin/users', { method: 'POST', body: JSON.stringify(input) })
}

/**
 * 修改员工（PATCH /admin/users/{userId}，管理员）：改姓名、系统身份或部门角色。
 * 把别人设为管理员就在这里传 role='admin'；唯一管理员降级自己会被服务端 409 拒绝。
 * @param userId 员工标识。
 * @param patch 要改的字段：name 姓名、role 系统身份、roleIds 部门角色（整体替换），未传不改。
 * @returns 修改后的员工条目。
 * @throws ApiError：409 唯一管理员不能降级自己、404 员工不存在、400 参数不合法。
 */
export async function updateAdminUser(
  userId: string,
  patch: { name?: string; role?: 'admin' | 'employee'; roleIds?: string[] },
): Promise<AdminUser> {
  return apiFetch<AdminUser>(`/admin/users/${encodeURIComponent(userId)}`, {
    method: 'PATCH',
    body: JSON.stringify(patch),
  })
}

/**
 * 停用员工账号（POST /admin/users/{userId}/disable，管理员）：离职处理，
 * 立即不能登录、全部设备令牌失效，对话与审计保留；唯一管理员停用自己 409 拒绝。
 * @param userId 员工标识。
 * @returns 停用后的员工条目。
 * @throws ApiError：409 唯一管理员不能停用自己、404 员工不存在。
 */
export async function disableAdminUser(userId: string): Promise<AdminUser> {
  return apiFetch<AdminUser>(`/admin/users/${encodeURIComponent(userId)}/disable`, {
    method: 'POST',
  })
}

/**
 * 恢复员工账号（POST /admin/users/{userId}/enable，管理员）：
 * 部门角色与个人授权原样保留，不清空。
 * @param userId 员工标识。
 * @returns 恢复后的员工条目。
 * @throws ApiError：404 员工不存在。
 */
export async function enableAdminUser(userId: string): Promise<AdminUser> {
  return apiFetch<AdminUser>(`/admin/users/${encodeURIComponent(userId)}/enable`, {
    method: 'POST',
  })
}

/**
 * 我的申请（GET /access-requests/mine）：服务端按登录人过滤，本页只看进度不提交，
 * 申请只能从聊天碰到无权资料时发起，避免文档名称暴露给无权员工。
 * @param params status 状态筛选（不传为全部）、page 页码、pageSize 每页条数。
 * @returns 本页申请与分页信息。
 * @throws ApiError：401 登录失效。
 */
export async function listMyAccessRequests(params: {
  /** 按审批状态筛选；不传为全部。 */
  status?: AccessRequest['status']
  /** 页码，从 1 开始。 */
  page: number
  /** 每页条数，可选 10/20/30/50/100。 */
  pageSize: number
}): Promise<PageResult<AccessRequest>> {
  return apiFetch<PageResult<AccessRequest>>(`/access-requests/mine${query({ ...params })}`)
}

/**
 * 申请列表（GET /admin/access-requests，管理员）：按状态筛选、页码分页。
 * @param params status 状态筛选（不传服务端缺省 pending，页面显式传）、page、pageSize。
 * @returns 本页申请与分页信息。
 * @throws ApiError：401 登录失效、403 非管理员。
 */
export async function listAdminAccessRequests(params: {
  /** 按审批状态筛选；契约缺省 pending，页面显式传所选状态。 */
  status?: AccessRequest['status']
  /** 页码，从 1 开始。 */
  page: number
  /** 每页条数，可选 10/20/30/50/100。 */
  pageSize: number
}): Promise<PageResult<AccessRequest>> {
  return apiFetch<PageResult<AccessRequest>>(`/admin/access-requests${query({ ...params })}`)
}

/**
 * 批准申请（POST /admin/access-requests/{requestId}/approve，管理员）：
 * 选授权有效期，到期自动失效；长期有效不传 validDays。
 * @param requestId 申请标识。
 * @param validDays 有效天数，只可选 7/30/90；undefined 表示长期有效。
 * @returns 批准后的申请。
 * @throws ApiError：409 申请已被处理不能重复审批、404 申请不存在。
 */
export async function approveAccessRequest(
  requestId: string,
  validDays?: 7 | 30 | 90,
): Promise<AccessRequest> {
  return apiFetch<AccessRequest>(
    `/admin/access-requests/${encodeURIComponent(requestId)}/approve`,
    { method: 'POST', body: JSON.stringify(validDays ? { validDays } : {}) },
  )
}

/**
 * 驳回申请（POST /admin/access-requests/{requestId}/reject，管理员）：理由必填并通知申请人。
 * @param requestId 申请标识。
 * @param reason 驳回理由，1-500 字。
 * @returns 驳回后的申请。
 * @throws ApiError：409 申请已被处理、400 理由不合法、404 申请不存在。
 */
export async function rejectAccessRequest(
  requestId: string,
  reason: string,
): Promise<AccessRequest> {
  return apiFetch<AccessRequest>(`/admin/access-requests/${encodeURIComponent(requestId)}/reject`, {
    method: 'POST',
    body: JSON.stringify({ reason }),
  })
}

/**
 * 个人授权列表（GET /admin/grants，管理员）：含有效期与状态，页码分页。
 * @param params status 状态筛选（不传为全部）、page 页码、pageSize 每页条数。
 * @returns 本页授权与分页信息。
 * @throws ApiError：401 登录失效、403 非管理员。
 */
export async function listGrants(params: {
  /** 按授权状态筛选；不传为全部。 */
  status?: Grant['status']
  /** 页码，从 1 开始。 */
  page: number
  /** 每页条数，可选 10/20/30/50/100。 */
  pageSize: number
}): Promise<PageResult<Grant>> {
  return apiFetch<PageResult<Grant>>(`/admin/grants${query({ ...params })}`)
}

/**
 * 撤销个人授权（DELETE /admin/grants/{grantId}，管理员）：立即生效，
 * 记录逻辑删除保留审计；已撤销/已过期再撤销服务端返回 409。
 * @param grantId 授权标识。
 * @throws ApiError：409 已撤销或已过期不能重复撤销、404 授权不存在。
 */
export async function revokeGrant(grantId: string): Promise<void> {
  await apiFetch<void>(`/admin/grants/${encodeURIComponent(grantId)}`, { method: 'DELETE' })
}

/**
 * 把接口错误转成可展示文案：按状态码准确提示，不笼统报「失败」。
 * 403/409 冲突与 400 校验直接用服务端 message/details（需要管理员权限、唯一管理员、重名等以服务端为准），
 * 401/404/429/5xx/网络失败给本地化说明。
 * @param err 捕获到的错误，通常为 ApiError。
 * @param t vue-i18n 取词函数，取 common.error* 文案。
 * @returns 展示给用户的错误文案。
 */
export function apiErrorMessage(err: unknown, t: (key: string) => string): string {
  if (!(err instanceof ApiError)) return err instanceof Error ? err.message : String(err)
  if (err.status === 0) return t('common.errorNetwork')
  if (err.status === 401) return t('common.errorUnauthorized')
  // 403/409：服务端 message 是具体原因（需要管理员权限、唯一管理员、重名等），
  // 必须原样展示，不被本地笼统文案盖掉；无服务端文案（默认占位）才回落本地化提示
  if (
    (err.status === 403 || err.status === 409) &&
    err.message &&
    !/^API \d+:/.test(err.message)
  ) {
    return err.message
  }
  if (err.status === 403) return t('common.errorForbidden')
  if (err.status === 404) return t('common.errorNotFound')
  if (err.status === 429) return t('common.errorTooMany')
  if (err.status >= 500) return t('common.errorServer')
  // 400 校验：有字段级 details 时逐条拼出，没有则用服务端 message
  if (err.status === 400 && err.details.length) {
    return (
      err.details
        .map((d) => d.message)
        .filter(Boolean)
        .join('；') || err.message
    )
  }
  // 409 等其余状态：服务端 message 已是人话说明（如唯一管理员须先设别人为管理员）
  return err.message
}
