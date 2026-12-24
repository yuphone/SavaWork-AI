/**
 * 本地能力清单与授权模式（主进程 / 渲染进程共享的纯逻辑，可单测）。
 * 这里是「随应AI可调用的全部本地能力」的唯一清单：未列出的能力系统无权调用，
 * 主进程 IPC 只为清单内能力注册通道；展示文案在渲染层语言包中按能力 id 取词。
 */

/** 全部 16 项本地能力的标识清单（顺序即授权页展示顺序）；新增能力必须先加进这里 */
export const LOCAL_CAPABILITIES = [
  'pick-workspace',
  'pick-files',
  'read-workspace',
  'write-workspace',
  'run-command',
  'local-network',
  'notification',
  'tray',
  'auto-launch',
  'global-shortcut',
  'download-export',
  'open-external',
  'clipboard-write',
  'clipboard-read',
  'microphone',
  'check-update',
] as const
/** 单项本地能力标识类型：由清单推导，保证类型与清单永不脱节 */
export type LocalCapability = (typeof LOCAL_CAPABILITIES)[number]

/** 单项本地能力的元信息：只含标识与默认授权，不含展示文案（名称/说明/风险提示在渲染层语言包按 id 取词，保证中英文切换即时生效） */
export interface CapabilityMeta {
  /** 能力标识，与 LOCAL_CAPABILITIES 中的取值对应 */
  id: LocalCapability
  /** 默认开启状态 */
  defaultOn: boolean
  /** 开启前是否需风险确认（确认文案在语言包 settings.caps.<id>.risk） */
  hasRisk?: boolean
}

/**
 * 16 项本地能力的元信息全集：标识、默认开关与高风险标记。
 * 运行本地命令、访问本地网络默认关闭且开启前须风险确认；麦克风默认开启。
 * 名称、说明与风险确认文案不在此处，见渲染层语言包 settings.caps.<id>.*。
 */
export const CAPABILITY_META: readonly CapabilityMeta[] = [
  { id: 'pick-workspace', defaultOn: true },
  { id: 'pick-files', defaultOn: true },
  { id: 'read-workspace', defaultOn: true },
  { id: 'write-workspace', defaultOn: true },
  { id: 'run-command', defaultOn: false, hasRisk: true },
  { id: 'local-network', defaultOn: false, hasRisk: true },
  { id: 'notification', defaultOn: true },
  { id: 'tray', defaultOn: true },
  { id: 'auto-launch', defaultOn: false },
  { id: 'global-shortcut', defaultOn: false },
  { id: 'download-export', defaultOn: true },
  { id: 'open-external', defaultOn: true },
  { id: 'clipboard-write', defaultOn: true },
  { id: 'clipboard-read', defaultOn: false },
  { id: 'microphone', defaultOn: true },
  { id: 'check-update', defaultOn: true },
]
/** 授权状态表：每项能力当前是否开启，随设置一起落盘 */
export type CapabilityMap = Record<LocalCapability, boolean>

/**
 * 生成默认授权状态表（按各能力的 defaultOn），首次启动与缺失字段回落时用。
 * @returns 16 项能力齐全的默认授权表（新对象，可安全修改）
 */
export function defaultCapabilities(): CapabilityMap {
  const map = {} as CapabilityMap
  for (const meta of CAPABILITY_META) map[meta.id] = meta.defaultOn
  return map
}

/**
 * 用已保存的授权状态覆盖默认值：只接受清单内能力且值为布尔的键，
 * 未知键忽略、缺失或非法键回落默认，绝不信任落盘内容。
 * @param saved 从 settings.json 读出的 capabilities 字段，可为任意值
 * @returns 16 项能力齐全的授权状态表
 */
export function mergeCapabilities(saved: unknown): CapabilityMap {
  const map = defaultCapabilities()
  if (saved && typeof saved === 'object') {
    for (const id of LOCAL_CAPABILITIES) {
      const v = (saved as Record<string, unknown>)[id]
      if (typeof v === 'boolean') map[id] = v
    }
  }
  return map
}

/**
 * 授权模式：只读 / 默认权限 / 完全访问三档预设，custom 表示逐项调整后与三档都不一致。
 * custom 只能由开关状态推导得出，不能作为预设直接套用。
 */
export type AuthMode = 'readonly' | 'default' | 'full' | 'custom'

/** 三档授权预设键清单（顺序即授权页展示顺序）；名称与说明在语言包 settings.authMode.<key>.* */
export const AUTH_MODES: readonly { key: Exclude<AuthMode, 'custom'> }[] = [
  { key: 'readonly' },
  { key: 'default' },
  { key: 'full' },
]

/**
 * 套用三档授权预设：只联动读工作区 / 写工作区 / 运行命令 / 访问本地网络四项，
 * 其余 12 项开关保持用户逐项设置不变，避免一键覆盖掉用户的精细授权。
 * @param caps 当前授权状态表
 * @param mode 要套用的预设（只读 / 默认权限 / 完全访问）
 * @returns 套用后的新授权状态表（不改动入参）
 */
export function applyAuthMode(
  caps: CapabilityMap,
  mode: Exclude<AuthMode, 'custom'>,
): CapabilityMap {
  return {
    ...caps,
    'read-workspace': true,
    'write-workspace': mode !== 'readonly',
    'run-command': mode === 'full',
    'local-network': mode === 'full',
  }
}

/**
 * 由当前开关状态反推所属授权模式：读/写/命令/网络四项与某档预设完全一致时
 * 返回该档，否则为 custom（逐项调整过）。
 * @param caps 当前授权状态表
 * @returns 推导出的授权模式
 */
export function authModeOf(caps: CapabilityMap): AuthMode {
  // 四项联动开关的当前状态，是模式推导的唯一依据
  const read = caps['read-workspace']
  const write = caps['write-workspace']
  const cmd = caps['run-command']
  const net = caps['local-network']
  if (read && write && cmd && net) return 'full'
  if (read && write && !cmd && !net) return 'default'
  if (read && !write && !cmd && !net) return 'readonly'
  return 'custom'
}
