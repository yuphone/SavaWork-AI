/**
 * 自动化域纯逻辑测试：表单校验（各频率排期字段）、排期组装与
 * 展示归一化、每人上限解析（接口没下发不编造）、可选 chat 模型
 * 过滤与立即运行 409 冲突判定。
 */
import { describe, expect, it } from 'vitest'
import { ApiError } from '../src/renderer/lib/api/client'
import type { ModelEntry } from '../src/renderer/lib/api/models'
import {
  buildSchedule,
  isAutomationRunningConflict,
  isValidScheduleTime,
  normalizeWeekdays,
  resolveAutomationLimit,
  selectableChatModels,
  summarizeSchedule,
  validateAutomationForm,
  type AutomationFormInput,
} from '../src/renderer/lib/api/automation'

/**
 * 组装一份合法表单快照供校验/组装测试：每天 09:00、已选模型，
 * 各用例只覆盖要测的字段。
 * @param partial 要覆盖的表单字段。
 * @returns 完整的表单快照。
 */
function makeForm(partial: Partial<AutomationFormInput> = {}): AutomationFormInput {
  return {
    name: '每日销售简报',
    prompt: '汇总昨天的销售数据并指出异常',
    modelId: 'mdl_1',
    frequency: 'daily',
    time: '09:00',
    intervalMinutes: 30,
    weekdays: [1, 3],
    dayOfMonth: 1,
    ...partial,
  }
}

/**
 * 组装一条最小模型条目供可选模型过滤测试：只给类型与启用状态，
 * 其余字段填固定占位值。
 * @param partial 要覆盖的字段（id、modelType、enabled 等）。
 * @returns 完整的模型条目。
 */
function makeModel(partial: Partial<ModelEntry>): ModelEntry {
  return {
    id: 'mdl_1',
    name: '测试模型',
    modelName: 'test-model',
    source: 'company',
    modelType: 'chat',
    isDefault: false,
    enabled: true,
    supportsDeepThinking: false,
    companyDesignated: false,
    ...partial,
  }
}

describe('isValidScheduleTime', () => {
  it('接受 00:00–23:59 的两位时刻，拒绝越界与非两位写法', () => {
    expect(isValidScheduleTime('00:00')).toBe(true)
    expect(isValidScheduleTime('23:59')).toBe(true)
    expect(isValidScheduleTime('24:00')).toBe(false)
    expect(isValidScheduleTime('09:60')).toBe(false)
    expect(isValidScheduleTime('9:00')).toBe(false)
    expect(isValidScheduleTime('')).toBe(false)
  })
})

describe('normalizeWeekdays', () => {
  it('去重、过滤越界值并按周一到周日排序', () => {
    expect(normalizeWeekdays([5, 1, 5, 0, 8, 3])).toEqual([1, 3, 5])
    expect(normalizeWeekdays([])).toEqual([])
  })
})

describe('validateAutomationForm', () => {
  it('合法表单通过：每天/工作日/每周多选/每月/每隔 N 分钟', () => {
    expect(validateAutomationForm(makeForm())).toBeNull()
    expect(validateAutomationForm(makeForm({ frequency: 'weekdays' }))).toBeNull()
    expect(
      validateAutomationForm(makeForm({ frequency: 'weekly', weekdays: [2, 4] })),
    ).toBeNull()
    expect(
      validateAutomationForm(makeForm({ frequency: 'monthly', dayOfMonth: 31 })),
    ).toBeNull()
    expect(
      validateAutomationForm(makeForm({ frequency: 'interval', intervalMinutes: 15 })),
    ).toBeNull()
  })

  it('名称为空/超 100 字、指令为空、未选模型分别拦截', () => {
    expect(validateAutomationForm(makeForm({ name: '  ' }))).toBe('name')
    expect(validateAutomationForm(makeForm({ name: '任'.repeat(101) }))).toBe('name')
    expect(validateAutomationForm(makeForm({ prompt: '' }))).toBe('prompt')
    expect(validateAutomationForm(makeForm({ modelId: '' }))).toBe('model')
  })

  it('按频率校验排期字段：时刻/间隔/星期几/几号', () => {
    expect(validateAutomationForm(makeForm({ time: '25:00' }))).toBe('time')
    expect(
      validateAutomationForm(makeForm({ frequency: 'interval', intervalMinutes: 0 })),
    ).toBe('interval')
    // 下限与服务端对齐为 5：4 分钟拦、5 分钟通过
    expect(
      validateAutomationForm(makeForm({ frequency: 'interval', intervalMinutes: 4 })),
    ).toBe('interval')
    expect(
      validateAutomationForm(makeForm({ frequency: 'interval', intervalMinutes: 5 })),
    ).toBeNull()
    expect(
      validateAutomationForm(makeForm({ frequency: 'interval', intervalMinutes: 1.5 })),
    ).toBe('interval')
    expect(
      validateAutomationForm(makeForm({ frequency: 'interval', intervalMinutes: 10081 })),
    ).toBe('interval')
    expect(validateAutomationForm(makeForm({ frequency: 'weekly', weekdays: [] }))).toBe(
      'weekdays',
    )
    expect(
      validateAutomationForm(makeForm({ frequency: 'monthly', dayOfMonth: 0 })),
    ).toBe('dayOfMonth')
    expect(
      validateAutomationForm(makeForm({ frequency: 'monthly', dayOfMonth: 32 })),
    ).toBe('dayOfMonth')
  })

  it('interval 时保留时刻不合法不拦（组装时回落 09:00）', () => {
    expect(
      validateAutomationForm(
        makeForm({ frequency: 'interval', intervalMinutes: 30, time: '' }),
      ),
    ).toBeNull()
  })
})

describe('buildSchedule', () => {
  it('只带当前频率需要的字段，time 始终带出', () => {
    expect(buildSchedule(makeForm())).toEqual({ frequency: 'daily', time: '09:00' })
    expect(buildSchedule(makeForm({ frequency: 'weekdays' }))).toEqual({
      frequency: 'weekdays',
      time: '09:00',
    })
    expect(buildSchedule(makeForm({ frequency: 'weekly', weekdays: [5, 1, 5] }))).toEqual(
      {
        frequency: 'weekly',
        time: '09:00',
        weekdays: [1, 5],
      },
    )
    expect(buildSchedule(makeForm({ frequency: 'monthly', dayOfMonth: 15 }))).toEqual({
      frequency: 'monthly',
      time: '09:00',
      dayOfMonth: 15,
    })
    expect(
      buildSchedule(makeForm({ frequency: 'interval', intervalMinutes: 45 })),
    ).toEqual({
      frequency: 'interval',
      time: '09:00',
      intervalMinutes: 45,
    })
  })

  it('interval 且保留时刻不合法时 time 回落 09:00', () => {
    expect(
      buildSchedule(
        makeForm({ frequency: 'interval', intervalMinutes: 10, time: 'bad' }),
      ),
    ).toEqual({ frequency: 'interval', time: '09:00', intervalMinutes: 10 })
  })
})

describe('summarizeSchedule', () => {
  it('归一化星期与缺省字段，未知频率回落 daily 展示', () => {
    expect(
      summarizeSchedule({ frequency: 'weekly', time: '08:30', weekdays: [5, 1, 5, 9] }),
    ).toEqual({
      frequency: 'weekly',
      time: '08:30',
      intervalMinutes: 0,
      weekdays: [1, 5],
      dayOfMonth: 0,
    })
    expect(summarizeSchedule({ frequency: 'interval', intervalMinutes: 20 })).toEqual({
      frequency: 'interval',
      time: '',
      intervalMinutes: 20,
      weekdays: [],
      dayOfMonth: 0,
    })
    // 未知新频率：不报错、按 daily 只展示时刻
    expect(
      summarizeSchedule({ frequency: 'yearly' as never, time: '09:00' }).frequency,
    ).toBe('daily')
  })
})

describe('resolveAutomationLimit', () => {
  it('依次兼容 limit / automationLimitPerUser / limitPerUser 三种下发名', () => {
    expect(resolveAutomationLimit({ limit: 20 })).toBe(20)
    expect(resolveAutomationLimit({ automationLimitPerUser: 30 })).toBe(30)
    expect(resolveAutomationLimit({ limitPerUser: 5 })).toBe(5)
    expect(resolveAutomationLimit({ limit: null, automationLimitPerUser: 20 })).toBe(20)
  })

  it('接口没下发或下发不合法时返回 null，不编造上限', () => {
    expect(resolveAutomationLimit({})).toBeNull()
    expect(resolveAutomationLimit({ limit: 0 })).toBeNull()
    expect(resolveAutomationLimit({ limit: -1 })).toBeNull()
    expect(resolveAutomationLimit({ limit: 2.5 })).toBeNull()
  })
})

describe('selectableChatModels', () => {
  it('只留启用的 chat 模型，过滤向量/重排序/语音与停用模型', () => {
    // models：混合类型与启用状态的模型列表
    const models = [
      makeModel({ id: 'mdl_chat', modelType: 'chat', enabled: true }),
      makeModel({ id: 'mdl_emb', modelType: 'embedding', enabled: true }),
      makeModel({ id: 'mdl_rerank', modelType: 'reranker', enabled: true }),
      makeModel({ id: 'mdl_asr', modelType: 'asr', enabled: true }),
      makeModel({ id: 'mdl_off', modelType: 'chat', enabled: false }),
    ]
    expect(selectableChatModels(models).map((m) => m.id)).toEqual(['mdl_chat'])
  })
})

describe('isAutomationRunningConflict', () => {
  it('只有 409 的 ApiError 算正在执行冲突', () => {
    expect(isAutomationRunningConflict(new ApiError(409, 'CONFLICT', '正在执行中'))).toBe(
      true,
    )
    expect(
      isAutomationRunningConflict(new ApiError(400, 'BAD_REQUEST', '参数不合法')),
    ).toBe(false)
    expect(isAutomationRunningConflict(new Error('boom'))).toBe(false)
    expect(isAutomationRunningConflict(null)).toBe(false)
  })
})
