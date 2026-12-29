# 客户端更新：双通道、不强制、签名与公证

桌面客户端（`client/desktop/`）的检查更新、下载安装、双通道更新源、
代码签名与 macOS 公证配置说明。实现：主进程 `src/main/updater.ts`
（electron-updater 6.8.11）、纯规则 `src/shared/update.ts`、
打包配置 `electron-builder.yml`（electron-builder 25.1.8，版本全部锁死）。

## 一、用户侧行为（不强制更新）

- 启动时检查一次：有新版弹「立即更新 / 稍后再说 / 跳过此版本」，
  没有新版不打扰；「稍后再说」下次打开再提醒，「跳过此版本」
  该版本不再提醒、更高版本照常提醒。
- 设置 → 通用设置可手动「检查更新」，并可切换更新通道：
  企业内网更新源 / 服务方公网通道 / 关闭自动更新（手动升级）。
- 点「立即更新」才下载，弹框内显示下载进度百分比，按钮禁用防重复触发；
  下载完成自动退出重启升级。绝不自动下载、绝不退出时偷偷安装、
  绝不强制升级（`autoDownload=false`、`autoInstallOnAppQuit=false`）。
- 不降级、不推预发布版（`allowDowngrade=false`、`allowPrerelease=false`）；
  更新源回滚旧包时按已是最新处理，不把降级误报成升级。
- 升级后 `userData/settings.json` 原样保留，企业服务端地址、授权开关、
  登录凭据不丢失（NSIS 已设 `deleteAppDataOnUninstall=false`）。
- 「检查更新」是 16 项本地能力之一，关闭授权后检查与下载都拒绝执行。
- 未配置更新源或开发环境未打包时，检查返回「未配置」，界面不报错刷屏；
  此时手动升级方式是下载新版安装包覆盖安装，设置同样保留。

## 二、双通道更新源

| 通道 | 适用 | 地址环境变量 | 协议要求 |
| --- | --- | --- | --- |
| 企业内网更新源（默认） | 企业有管理员、数据不出内网 | `SAVAWORK_UPDATE_URL_INTRANET` | http / https 均可（内网隔离加包签名校验） |
| 服务方公网通道 | 企业无维护人员、服务方代升级 | `SAVAWORK_UPDATE_URL_PUBLIC` | 只许 https，http 一律拒绝 |
| 关闭自动更新 | 企业统一管控版本 | 手动升级走内网源地址 | 同内网口径 |

- 通道专属变量未配时用通用变量 `SAVAWORK_UPDATE_URL` 兜底
  （公网通道兜底同样只认 https，不能借兜底绕过）。
- 地址内嵌账号密码一律拒绝；地址不合法按未配置处理并记日志。
- 环境变量在客户端启动环境注入（企业部署脚本 / 快捷方式 / 服务方安装包预置），
  仓库与安装包内不写死任何企业地址。示例（占位符，换成真实地址）：

```bash
# 企业内网更新源（管理员把 release 产物放到内网静态文件服务）
export SAVAWORK_UPDATE_URL_INTRANET=http://updates.company.local/savawork/
# 服务方公网通道（必须是 https）
export SAVAWORK_UPDATE_URL_PUBLIC=https://updates.example.com/savawork/
```

- 更新源就是一个静态文件目录：把构建产物里的安装包与 `latest*.yml`
  一起放上去即可，不需要专用更新服务器。客户端按平台取对应元数据：
  Windows `latest.yml`、macOS `latest-mac.yml`、Linux `latest-linux.yml`。
- 发布新版时先上传安装包、最后上传 `latest*.yml`，避免客户端读到
  指向未上传完文件的元数据；旧版本安装包保留至少一个版本供回滚排查。

## 三、打包产物（各平台更新包）

在 `client/desktop/` 执行（Node 22.x、pnpm 9.15.0，依赖已锁版；
国内安装依赖走腾讯云镜像 `UV_INDEX_URL`（清华源备选） 同理给 pnpm 配 registry 镜像）：

```bash
pnpm install --frozen-lockfile   # 按锁文件装依赖，不漂移版本
pnpm dist:mac     # macOS：dmg（首次安装）+ zip（自动更新必需），x64 与 arm64
pnpm dist:win     # Windows：NSIS 安装包（自动更新）
pnpm dist:linux   # Linux：AppImage（自动更新）+ deb（包管理手动安装）
```

- 各平台须在对应系统打包（macOS 包在 Mac、Windows 包在 Windows、
  Linux 包在 Linux 或 CI），不能跨平台硬打签名包。
- `dist` 脚本带 `--publish never`：只产出本地 `release/` 产物，
  不自动上传任何服务器；上传更新源由发布人员手动或 CI 流水线完成。
- 发版前把 `package.json` 的 `version` 升到新版本号，`latest*.yml`
  里的版本与安装包文件名由此生成；版本号只升不降。

## 四、代码签名与公证（正式发布必需）

签名校验由 electron-updater 在下载后自动完成，校验不通过的包不安装；
但前提是安装包本身已签名。未签名包的后果：macOS Gatekeeper 拦截、
自动更新直接失败；Windows SmartScreen 弹未知发布者警告。
开发联调可以不签，正式交付必须签。证书与密码只经 CI 密钥注入，
绝不进 Git、绝不贴聊天。

### macOS：Developer ID 签名 + Apple 公证

1. 前提：Apple Developer Program 账号，创建 Developer ID Application 证书，
   导出为 `.p12`（含私钥），并生成 App 专用密码（公证用）。
2. CI 注入环境变量后执行 `pnpm dist:mac`，electron-builder 自动签名、
   提交公证并装订票据（`electron-builder.yml` 已设 `hardenedRuntime: true`、
   `notarize: true`、entitlements 见 `build/entitlements.mac.plist`）：

```bash
# Developer ID 证书：.p12 文件路径或 base64（CI 密钥注入，不进仓库）
export CSC_LINK=/path/to/developer-id.p12
# .p12 导出时设的密码（CI 密钥注入）
export CSC_KEY_PASSWORD=改成证书密码
# Apple ID 与 App 专用密码（公证提交用，CI 密钥注入）
export APPLE_ID=改成AppleID邮箱
export APPLE_APP_SPECIFIC_PASSWORD=改成App专用密码
# 开发者团队 ID（Apple Developer 后台查看）
export APPLE_TEAM_ID=改成团队ID
pnpm dist:mac
```

3. 验证：`codesign --verify --deep --strict release/mac*/SavaWork.app`、
   `spctl -a -vv release/mac*/SavaWork.app` 应显示 accepted 且来源为
   Notarized Developer ID。
4. 注意：dmg 与 zip 必须同一次构建产出，zip 内的 app 才是自动更新
   实际安装的包；只发 dmg 不发 zip，macOS 自动更新会失败。

### Windows：代码签名

1. 前提：代码签名证书（OV 或 EV，EV 可直接建立 SmartScreen 信誉）。
2. CI 注入后执行 `pnpm dist:win`，electron-builder 自动签 NSIS 安装包：

```bash
# 代码签名证书：.pfx 文件路径或 base64（CI 密钥注入，不进仓库）
export CSC_LINK=/path/to/codesign.pfx
# .pfx 密码（CI 密钥注入）
export CSC_KEY_PASSWORD=改成证书密码
pnpm dist:win
```

3. 验证：右键安装包 → 属性 → 数字签名，应显示发布者名称且签名有效；
   自动更新下载的包签名发布者与已安装版不一致时 electron-updater 会拒绝安装。

### Linux

AppImage 自动更新靠 `latest-linux.yml` 里的 sha512 校验包完整性，
无代码签名体系；更新源仍建议 https 或内网隔离。deb 包走企业包管理分发。

## 五、验证清单

1. 未配更新源：启动不弹窗，设置里手动检查提示已是最新（不报错）。
2. 内网源放新版：启动弹更新提醒，稍后/跳过/立即更新三选行为正确；
   下载进度百分比递增，完成后重启为新版本，服务端地址与登录态保留。
3. 公网通道配 http 地址：检查按未配置处理（拒绝不安全源）；改 https 后正常。
4. 更新源放旧版本：不提醒、不降级。
5. 关闭「检查更新」本地能力：手动检查提示未授权，下载不执行。
6. 篡改更新包一个字节再发布：签名/哈希校验失败，不安装并提示失败。
7. macOS 正式包：`spctl` 验证公证通过，另一台 Mac 下载 dmg 首次打开无拦截；
   已装旧版经 zip 自动更新成功。
8. Windows 正式包：安装无 SmartScreen 未知发布者警告（EV 证书），
   已装旧版自动更新成功。

## 六、未做与待办

- 更新源地址目前靠启动环境变量注入；企业管理员在服务端下发更新源配置
  （员工零配置）未做，后续与企业设置域一并设计。
- 灰度发布（按企业/比例分批推新版）未做：当前更新源放什么版本全员可见，
  企业可通过内网源放行时机自行控制节奏。
- 增量差分更新未启用：每次下载完整安装包；包体积成为问题时再评估
  electron-updater 的 blockmap 差分（NSIS/AppImage 已生成 blockmap）。
