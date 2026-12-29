/**
 * 本地能力执行（主进程专用）：读/写工作区、运行本地命令、访问本地网络的真实执行通道。
 * 安全口径（与 docs/serve/local-capability-exec.md 一致）：
 * - 调用前由 ipc.ts 先查 16 项授权开关，未授权根本不进本文件；
 * - 工作区只接受相对路径，词面校验后还要真实路径复核，符号链接指到工作区外一律拒绝；
 * - 运行命令逐次弹窗显示完整命令与工作目录，用户点允许才执行，默认按钮为取消；
 * - 本地网络只许私网/本机/.local 地址，域名先解析校验私网 IP 防 DNS 冒充公网，
 *   重定向到公网拒绝，POST 执行前弹窗确认；
 * - 每次执行（成功/失败/用户取消）都写审计日志，文件内容、请求体与请求头不进审计。
 */
import { dialog, type BrowserWindow } from 'electron'
import { spawn } from 'node:child_process'
import { lookup } from 'node:dns/promises'
import {
  existsSync,
  lstatSync,
  mkdirSync,
  readdirSync,
  readFileSync,
  realpathSync,
  statSync,
  writeFileSync,
} from 'node:fs'
import { homedir } from 'node:os'
import { dirname, join, resolve, sep } from 'node:path'
import {
  clampCommandTimeoutSeconds,
  COMMAND_OUTPUT_MAX_CHARS,
  isLocalNetworkHost,
  isPrivateIpv4,
  LOCAL_NETWORK_BODY_MAX_CHARS,
  LOCAL_NETWORK_TIMEOUT_MS,
  normalizeWorkspaceRelativePath,
  parseLocalNetworkUrl,
  truncateText,
  WORKSPACE_LIST_MAX_ENTRIES,
  WORKSPACE_READ_MAX_BYTES,
  WORKSPACE_WRITE_MAX_BYTES,
} from '../shared/local-exec'
import type {
  LocalNetworkRequest,
  LocalNetworkResult,
  RunCommandResult,
  WorkspaceEntry,
  WorkspaceListResult,
  WorkspaceReadResult,
  WorkspaceWriteResult,
} from '../shared/ipc'
import { mainT } from './locale'
import { auditLocalExecution, loadSettings } from './store'

/**
 * 解析工作区根目录真实路径：设置 workDir 支持 ~ 开头，目录必须已存在。
 * @returns 工作区根目录真实路径；未配置或不存在时返回 null
 */
function workspaceRoot(): string | null {
  // configured：设置里的工作目录原文，空串视为未配置
  const configured = loadSettings().workDir.trim()
  if (!configured) return null
  // expanded：展开 ~ 为用户主目录后的绝对路径
  const expanded = configured.startsWith('~/')
    ? join(homedir(), configured.slice(2))
    : configured === '~'
      ? homedir()
      : configured
  try {
    // real：真实路径（解符号链接），后续边界判断都以它为准
    const real = realpathSync(resolve(expanded))
    return statSync(real).isDirectory() ? real : null
  } catch {
    return null
  }
}

/**
 * 把相对路径解析到工作区内的真实位置并做边界复核：
 * 先词面规范化（拒绝对路径与 ..），再对已存在的最深祖先取真实路径，
 * 确认仍在工作区内——符号链接指向工作区外时祖先真实路径会越界，从而被拒绝。
 * @param relativePath 调用方传入的相对路径
 * @returns 工作区根、规范化相对路径与目标绝对路径；任一校验失败返回 null 与原因
 */
function resolveInWorkspace(
  relativePath: unknown,
):
  | { root: string; relative: string; absolute: string }
  | { error: string } {
  const root = workspaceRoot()
  if (!root) return { error: 'workspace not configured or not found' }
  const relative = normalizeWorkspaceRelativePath(relativePath)
  if (relative === null) return { error: 'path outside workspace' }
  // absolute：词面拼接后的目标路径（尚未解符号链接）
  const absolute = relative ? join(root, ...relative.split('/')) : root
  // ancestor：从目标向上找第一个已存在的祖先，它的真实路径决定是否越界
  let ancestor = absolute
  while (!existsSync(ancestor)) {
    const parent = dirname(ancestor)
    if (parent === ancestor) break
    ancestor = parent
  }
  try {
    // realAncestor：祖先真实路径，必须等于工作区根或位于其下
    const realAncestor = realpathSync(ancestor)
    if (realAncestor !== root && !realAncestor.startsWith(root + sep)) {
      return { error: 'path outside workspace (symlink)' }
    }
  } catch {
    return { error: 'path cannot be resolved' }
  }
  return { root, relative, absolute }
}

/**
 * 列工作区目录：只列一层，文件夹在前、名称排序，超上限截断并标记。
 * @param relativePath 相对工作区的目录路径，空串为根目录
 * @returns 目录条目列表或失败原因
 */
export function listWorkspace(relativePath: unknown): WorkspaceListResult {
  const resolved = resolveInWorkspace(relativePath)
  if ('error' in resolved) {
    auditLocalExecution({ capability: 'read-workspace', action: 'list', ok: false, detail: resolved.error })
    return { ok: false, entries: [], truncated: false, error: resolved.error }
  }
  try {
    // names：目录内全部条目名，排序与截断在此统一处理
    const names = readdirSync(resolved.absolute)
    // entries：逐条 stat 后的条目信息；读不到的条目（权限/竞态删除）跳过不整单失败
    const entries: WorkspaceEntry[] = []
    for (const name of names) {
      try {
        const st = statSync(join(resolved.absolute, name))
        entries.push({
          name,
          path: resolved.relative ? `${resolved.relative}/${name}` : name,
          isDirectory: st.isDirectory(),
          sizeBytes: st.isDirectory() ? 0 : st.size,
          modifiedAt: st.mtime.toISOString(),
        })
      } catch {
        // 单条失败跳过，其余条目照常返回
      }
    }
    entries.sort((a, b) =>
      a.isDirectory === b.isDirectory
        ? a.name.localeCompare(b.name)
        : a.isDirectory
          ? -1
          : 1,
    )
    const truncated = entries.length > WORKSPACE_LIST_MAX_ENTRIES
    auditLocalExecution({
      capability: 'read-workspace',
      action: 'list',
      ok: true,
      detail: resolved.relative || '.',
    })
    return { ok: true, entries: entries.slice(0, WORKSPACE_LIST_MAX_ENTRIES), truncated }
  } catch (err) {
    const error = `list failed: ${String(err)}`
    auditLocalExecution({ capability: 'read-workspace', action: 'list', ok: false, detail: error })
    return { ok: false, entries: [], truncated: false, error }
  }
}

/**
 * 读工作区文本文件：超限与二进制（含空字节）明确报错，不截断冒充全文。
 * @param relativePath 相对工作区的文件路径
 * @returns 文件文本内容或失败原因
 */
export function readWorkspaceFile(relativePath: unknown): WorkspaceReadResult {
  const resolved = resolveInWorkspace(relativePath)
  if ('error' in resolved) {
    auditLocalExecution({ capability: 'read-workspace', action: 'read', ok: false, detail: resolved.error })
    return { ok: false, error: resolved.error }
  }
  try {
    const st = statSync(resolved.absolute)
    if (!st.isFile()) throw new Error('not a file')
    if (st.size > WORKSPACE_READ_MAX_BYTES) {
      throw new Error(`file too large: ${st.size} bytes (limit ${WORKSPACE_READ_MAX_BYTES})`)
    }
    // buffer：文件原始字节，先查空字节判断二进制，再按 UTF-8 解码
    const buffer = readFileSync(resolved.absolute)
    if (buffer.includes(0)) throw new Error('binary file not supported')
    auditLocalExecution({
      capability: 'read-workspace',
      action: 'read',
      ok: true,
      detail: `${resolved.relative} (${st.size} bytes)`,
    })
    return { ok: true, content: buffer.toString('utf8') }
  } catch (err) {
    const error = `read failed: ${err instanceof Error ? err.message : String(err)}`
    auditLocalExecution({ capability: 'read-workspace', action: 'read', ok: false, detail: error })
    return { ok: false, error }
  }
}

/**
 * 写工作区文本文件：自动建父目录；目标已存在时必须显式 overwrite 且用户弹窗确认覆盖；
 * 目标是符号链接一律拒绝（防借链接写到工作区外）。
 * @param win 主窗口（覆盖确认弹窗的父窗口），为 null 时无法确认、覆盖一律拒绝
 * @param relativePath 相对工作区的目标路径
 * @param content 要写入的文本内容
 * @param overwrite 是否声明覆盖已有文件
 * @returns 写入结果与实际字节数或失败原因
 */
export async function writeWorkspaceFile(
  win: BrowserWindow | null,
  relativePath: unknown,
  content: unknown,
  overwrite: unknown,
): Promise<WorkspaceWriteResult> {
  const resolved = resolveInWorkspace(relativePath)
  // shownPath：结果与审计里展示的相对路径，非法入参时回显空串
  const shownPath = 'relative' in resolved ? resolved.relative : ''
  if ('error' in resolved || !resolved.relative) {
    const error = 'error' in resolved ? resolved.error : 'path must name a file'
    auditLocalExecution({ capability: 'write-workspace', action: 'write', ok: false, detail: error })
    return { ok: false, path: shownPath, error }
  }
  if (typeof content !== 'string') {
    return { ok: false, path: shownPath, error: 'content must be text' }
  }
  // bytes：内容 UTF-8 字节数，超限拒绝写入
  const bytes = Buffer.byteLength(content, 'utf8')
  if (bytes > WORKSPACE_WRITE_MAX_BYTES) {
    const error = `content too large: ${bytes} bytes (limit ${WORKSPACE_WRITE_MAX_BYTES})`
    auditLocalExecution({ capability: 'write-workspace', action: 'write', ok: false, detail: error })
    return { ok: false, path: shownPath, error }
  }
  try {
    if (existsSync(resolved.absolute)) {
      if (lstatSync(resolved.absolute).isSymbolicLink()) {
        throw new Error('refusing to write through a symlink')
      }
      if (overwrite !== true) throw new Error('file exists; overwrite not declared')
      // 覆盖已有文件逐次弹窗确认，默认按钮为取消
      const choice = win
        ? await dialog.showMessageBox(win, {
            type: 'warning',
            title: mainT('overwriteTitle'),
            message: mainT('overwriteMessage', { path: resolved.relative }),
            buttons: [mainT('overwriteConfirm'), mainT('closeCancel')],
            defaultId: 1,
            cancelId: 1,
          })
        : { response: 1 }
      if (choice.response !== 0) {
        auditLocalExecution({
          capability: 'write-workspace',
          action: 'write',
          ok: false,
          detail: `${resolved.relative} (overwrite cancelled by user)`,
        })
        return { ok: false, path: shownPath, error: 'overwrite cancelled by user' }
      }
    }
    mkdirSync(dirname(resolved.absolute), { recursive: true })
    // 建目录后再复核一次边界：新建路径中若混入符号链接在此拦下
    const recheck = resolveInWorkspace(resolved.relative)
    if ('error' in recheck) throw new Error(recheck.error)
    writeFileSync(resolved.absolute, content, 'utf8')
    auditLocalExecution({
      capability: 'write-workspace',
      action: 'write',
      ok: true,
      detail: `${resolved.relative} (${bytes} bytes)`,
    })
    return { ok: true, path: shownPath, bytesWritten: bytes }
  } catch (err) {
    const error = `write failed: ${err instanceof Error ? err.message : String(err)}`
    auditLocalExecution({ capability: 'write-workspace', action: 'write', ok: false, detail: error })
    return { ok: false, path: shownPath, error }
  }
}

/**
 * 运行本地命令：逐次弹窗显示完整命令与工作目录，用户点允许才执行（默认取消）；
 * 工作目录固定为工作区根，超时强制结束，输出截断并标记，全程审计。
 * @param win 主窗口（确认弹窗父窗口），为 null 时无法确认、一律不执行
 * @param command 要执行的命令原文（经系统 shell 执行，弹窗中原样展示）
 * @param timeoutSeconds 超时秒数，钳制在 1 到 120 秒
 * @returns 执行结果：是否批准、退出码、输出、是否超时/截断
 */
export async function runCommand(
  win: BrowserWindow | null,
  command: unknown,
  timeoutSeconds: unknown,
): Promise<RunCommandResult> {
  // base：未执行时的统一结果骨架，各失败分支在此基础上填原因
  const base: RunCommandResult = {
    ok: false,
    approved: false,
    exitCode: null,
    stdout: '',
    stderr: '',
    truncated: false,
    timedOut: false,
  }
  if (typeof command !== 'string' || !command.trim()) {
    return { ...base, error: 'command must be non-empty text' }
  }
  const root = workspaceRoot()
  if (!root) return { ...base, error: 'workspace not configured or not found' }
  // timeout：钳制后的实际超时秒数，弹窗中一并告知用户
  const timeout = clampCommandTimeoutSeconds(timeoutSeconds)
  const choice = win
    ? await dialog.showMessageBox(win, {
        type: 'warning',
        title: mainT('runCommandTitle'),
        message: mainT('runCommandMessage'),
        detail: `${command}\n\n${mainT('runCommandDetail', { cwd: root, timeout })}`,
        buttons: [mainT('runCommandConfirm'), mainT('closeCancel')],
        defaultId: 1,
        cancelId: 1,
      })
    : { response: 1 }
  if (choice.response !== 0) {
    auditLocalExecution({
      capability: 'run-command',
      action: 'run',
      ok: false,
      detail: `cancelled by user: ${command.slice(0, 500)}`,
    })
    return { ...base, error: 'cancelled by user' }
  }
  return await new Promise<RunCommandResult>((resolvePromise) => {
    // child：经系统 shell 执行的命令进程，工作目录锁定工作区根
    const child = spawn(command, { cwd: root, shell: true, windowsHide: true })
    // stdout/stderr：累积输出，超上限后只保留头部并标记截断
    let stdout = ''
    let stderr = ''
    let truncated = false
    let timedOut = false
    // timer：超时强制结束进程，避免命令挂死
    const timer = setTimeout(() => {
      timedOut = true
      child.kill('SIGKILL')
    }, timeout * 1000)
    child.stdout.on('data', (chunk: Buffer) => {
      if (stdout.length < COMMAND_OUTPUT_MAX_CHARS) stdout += chunk.toString('utf8')
      else truncated = true
    })
    child.stderr.on('data', (chunk: Buffer) => {
      if (stderr.length < COMMAND_OUTPUT_MAX_CHARS) stderr += chunk.toString('utf8')
      else truncated = true
    })
    child.on('error', (err) => {
      clearTimeout(timer)
      const error = `command failed to start: ${err.message}`
      auditLocalExecution({ capability: 'run-command', action: 'run', ok: false, detail: `${command.slice(0, 500)} -> ${error}` })
      resolvePromise({ ...base, approved: true, stdout, stderr, truncated, timedOut, error })
    })
    child.on('close', (code) => {
      clearTimeout(timer)
      // out/errOut：最终截断到上限的输出，截断标记合并累积阶段的标记
      const out = truncateText(stdout, COMMAND_OUTPUT_MAX_CHARS)
      const errOut = truncateText(stderr, COMMAND_OUTPUT_MAX_CHARS)
      auditLocalExecution({
        capability: 'run-command',
        action: 'run',
        ok: code === 0 && !timedOut,
        detail: `${command.slice(0, 500)} -> exit ${code ?? 'signal'}${timedOut ? ' (timeout)' : ''}`,
      })
      resolvePromise({
        ok: code === 0 && !timedOut,
        approved: true,
        exitCode: code,
        stdout: out.text,
        stderr: errOut.text,
        truncated: truncated || out.truncated || errOut.truncated,
        timedOut,
        ...(timedOut ? { error: `command timed out after ${timeout}s` } : {}),
      })
    })
  })
}

/**
 * 校验域名解析结果仍在本地网络范围：.local/localhost 之外的私网域名
 * （如企业内网 DNS 名）先解析，解析到公网 IP 一律拒绝，防 DNS 冒充绕过限定。
 * IP 字面量与 localhost/.local 已由 parseLocalNetworkUrl 限定，这里直接放行。
 * @param url 已通过词面校验的 URL
 * @returns 允许访问时为 true
 */
async function hostResolvesLocally(url: URL): Promise<boolean> {
  const host = url.hostname.toLowerCase()
  if (host === 'localhost' || host.endsWith('.local') || isPrivateIpv4(host)) return true
  if (host.includes(':')) return isLocalNetworkHost(host) // IPv6 字面量已词面限定
  try {
    // records：域名全部解析结果，任一指向公网即拒绝（防一域名双解析绕过）
    const records = await lookup(host, { all: true })
    return records.length > 0 && records.every((r) => isPrivateIpv4(r.address) || isLocalNetworkHost(r.address))
  } catch {
    return false
  }
}

/**
 * 访问本地网络：只许私网/本机/.local 地址，公网拒绝；POST 逐次弹窗确认；
 * 重定向手动跟随且每跳复核目标仍在本地范围；响应体截断标记；全程审计（不记请求体/头）。
 * @param win 主窗口（POST 确认弹窗父窗口），为 null 时 POST 一律不执行
 * @param request 请求参数（URL、方法、请求头、请求体）
 * @returns HTTP 状态与响应体，或失败原因
 */
export async function localNetworkRequest(
  win: BrowserWindow | null,
  request: unknown,
): Promise<LocalNetworkResult> {
  const base: LocalNetworkResult = { ok: false, truncated: false }
  // req：入参形状校验后的请求对象，非法入参直接拒绝
  const req = (request && typeof request === 'object' ? request : {}) as Partial<LocalNetworkRequest>
  const url = parseLocalNetworkUrl(req.url)
  if (!url) {
    const error = 'url must be http(s) to a local-network address'
    auditLocalExecution({ capability: 'local-network', action: 'request', ok: false, detail: error })
    return { ...base, error }
  }
  const method = req.method === 'POST' ? 'POST' : 'GET'
  if (!(await hostResolvesLocally(url))) {
    const error = 'host does not resolve to a local-network address'
    auditLocalExecution({ capability: 'local-network', action: 'request', ok: false, detail: `${method} ${url.origin} -> ${error}` })
    return { ...base, error }
  }
  if (method === 'POST') {
    const choice = win
      ? await dialog.showMessageBox(win, {
          type: 'warning',
          title: mainT('localNetworkTitle'),
          message: mainT('localNetworkMessage'),
          detail: `${method} ${url.toString()}`,
          buttons: [mainT('localNetworkConfirm'), mainT('closeCancel')],
          defaultId: 1,
          cancelId: 1,
        })
      : { response: 1 }
    if (choice.response !== 0) {
      auditLocalExecution({ capability: 'local-network', action: 'request', ok: false, detail: `${method} ${url.origin} cancelled by user` })
      return { ...base, error: 'cancelled by user' }
    }
  }
  // headers：过滤后的请求头，host/cookie 等危险头不许调用方伪造
  const headers: Record<string, string> = {}
  if (req.headers && typeof req.headers === 'object') {
    for (const [name, value] of Object.entries(req.headers)) {
      if (typeof value !== 'string') continue
      if (/^(host|cookie|content-length|connection)$/i.test(name)) continue
      headers[name] = value
    }
  }
  try {
    // current：当前请求 URL，重定向时逐跳替换并复核
    let current = url
    for (let hop = 0; hop <= 3; hop++) {
      // requestBody：仅首跳 POST 且请求体为文本时才有值；无请求体时不传 body 字段，
      // 满足 exactOptionalPropertyTypes 下可选字段不许显式赋 undefined 的严格类型要求
      const requestBody =
        hop === 0 && method === 'POST' && typeof req.body === 'string' ? req.body : undefined
      const res = await fetch(current, {
        method: hop === 0 ? method : 'GET',
        headers,
        ...(requestBody !== undefined ? { body: requestBody } : {}),
        redirect: 'manual',
        signal: AbortSignal.timeout(LOCAL_NETWORK_TIMEOUT_MS),
      })
      // location：重定向目标，跳到公网或超跳数一律拒绝
      const location = res.headers.get('location')
      if (res.status >= 300 && res.status < 400 && location) {
        const next = parseLocalNetworkUrl(new URL(location, current).toString())
        if (!next || !(await hostResolvesLocally(next))) {
          throw new Error('redirect to non-local address refused')
        }
        current = next
        continue
      }
      // body：响应体文本，超限截断并标记
      const body = truncateText(await res.text(), LOCAL_NETWORK_BODY_MAX_CHARS)
      auditLocalExecution({
        capability: 'local-network',
        action: 'request',
        ok: true,
        detail: `${method} ${url.origin}${url.pathname} -> HTTP ${res.status}`,
      })
      return { ok: true, status: res.status, body: body.text, truncated: body.truncated }
    }
    throw new Error('too many redirects')
  } catch (err) {
    const error = `request failed: ${err instanceof Error ? err.message : String(err)}`
    auditLocalExecution({ capability: 'local-network', action: 'request', ok: false, detail: `${method} ${url.origin} -> ${error}` })
    return { ...base, error }
  }
}
