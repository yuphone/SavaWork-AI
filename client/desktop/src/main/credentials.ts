/**
 * 凭据存储（主进程专用）：只保管刷新令牌 refresh token。
 * 短期 access token 只放渲染进程内存、不落盘；refresh token 必须跨重启保留，
 * 因此放主进程并经操作系统加密后落盘，渲染进程只能通过 IPC 写入/清除、读不到原文。
 */
import { app, safeStorage } from 'electron'
import { existsSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'

/**
 * refresh token 只存主进程，经操作系统加密落盘
 * （macOS 钥匙串 / Windows DPAPI / Linux 密钥环）。
 * Linux 无可用密钥环时 safeStorage 退化为弱保护：检测并拒绝假装安全。
 */
/** 加密后的 refresh token 落盘路径：位于应用 userData 目录，内容为密文字节而非明文 */
const file = () => join(app.getPath('userData'), 'refresh-token.bin')

/**
 * 系统加密存储是否可用。
 * Linux 无可用密钥环时为 false，此时拒绝保存凭据，避免以弱保护冒充安全。
 * @returns true 表示可安全加密落盘
 */
export function encryptionAvailable(): boolean {
  return safeStorage.isEncryptionAvailable()
}

/**
 * 加密保存 refresh token（登录成功、令牌轮换后调用，覆盖旧值）。
 * @param token 服务端下发的 refresh token 明文，仅在本函数内短暂存在
 * @throws 系统加密不可用时抛错，绝不退化为明文落盘
 */
export function setRefreshToken(token: string): void {
  if (!encryptionAvailable()) {
    throw new Error('系统加密存储不可用，拒绝以明文保存凭据')
  }
  writeFileSync(file(), safeStorage.encryptString(token))
}

/**
 * 读取并解密已保存的 refresh token（启动时静默续登、刷新 access token 时用）。
 * @returns 明文令牌；未保存或系统加密不可用时返回 null，调用方应走重新登录
 */
export function getRefreshToken(): string | null {
  if (!existsSync(file()) || !encryptionAvailable()) return null
  return safeStorage.decryptString(readFileSync(file()))
}

/** 清除已保存的 refresh token（退出登录时调用）；文件不存在也不报错 */
export function clearRefreshToken(): void {
  rmSync(file(), { force: true })
}
