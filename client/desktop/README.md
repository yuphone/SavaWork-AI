# 随应AI（SavaWork）桌面客户端

Electron + Vue 3 + TypeScript 跨平台桌面应用（Windows / macOS Intel 与 Apple Silicon / Linux）。
架构定稿见同目录 `front-arch.md`（同步到仓库后位于 `client/desktop/front-arch.md`）。

## 环境

- Node.js 22.x（见 .nvmrc）
- pnpm 9（`packageManager` 已锁定；`corepack enable` 后自动使用）

## 命令

```bash
pnpm install        # 安装依赖（锁文件入库）
pnpm dev            # 渲染进程开发服务器（浏览器预览）
pnpm build          # 构建渲染进程到 dist/
pnpm build:electron # 编译主进程/预加载到 dist-electron/
pnpm typecheck      # 类型检查（渲染 + 主进程，strict）
pnpm lint           # ESLint
pnpm test           # Vitest 单元测试
pnpm start          # 构建并启动 Electron 桌面应用
pnpm dist           # electron-builder 打包（需签名证书环境变量）
```

> 注：脚手架在无 pnpm 的环境中以 npm 验证过 install/typecheck/lint/test/build；
> 正式开发以 pnpm 为准，首次 `pnpm install` 生成 `pnpm-lock.yaml` 后入库，
> 并删除验证时产生的 `package-lock.json`。

## 目录

```
src/
├── main/       # 主进程：窗口/托盘/关窗弹窗、IPC 白名单、safeStorage 凭据、更新
├── preload/    # contextBridge 窄命名 API
├── shared/     # 主/渲染共享 IPC 契约与本地能力清单
└── renderer/
    ├── app/        # 路由、三栏布局、权限守卫
    ├── features/   # 按业务域：auth/chat/plugins/automation/applications/admin/settings
    ├── components/ # 公共组件
    ├── i18n/       # 中文/英文语言包，默认随系统
    ├── lib/        # 数据层（API 客户端、契约类型占位、mock）、桌面能力层、Markdown 安全渲染
    └── styles/     # SCSS + CSS 变量设计令牌
```

## 安全基线

`contextIsolation: true`、`sandbox: true`、`nodeIntegration: false`；
渲染进程只能经 preload 暴露的窄 API 调用本地能力清单内的能力；
refresh token 只存主进程并经操作系统加密；代码内容转义显示、不执行、不删除。
