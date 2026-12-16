# 更新日志

## 0.3.5

- 热更新全链路审计优化：主源 SHA 失败改为只重试镜像，避免反复命中旧 CDN。
- 热更写入版本清单失败时回滚已替换文件，避免半更新状态。
- 自动重启改为确认健康后再报告成功，并持久化待重启状态；关于页新增「重试重启」。

## 0.3.4

- 应用对外名称统一为「9KG工程中心」；内部 slug 仍为 `avhelper`，安装路径与数据目录保持不变。
- 规范 FPK 的 `display_name`、`desc`、`changelog`，同步浏览器标题、登录页、关于页与「我的」页脚文案。
- 同步更新根目录 README 与应用 README，保持版本说明一致。

## 0.3.3

- 应用对外名称统一为「9KG工程中心」；内部 slug 仍为 `avhelper`，安装路径与数据目录保持不变。
- 规范 FPK 的 `display_name`、`desc`、`changelog`，同步浏览器标题、登录页、关于页与「我的」页脚文案。
- 同步更新根目录 README 与应用 README，补充功能热更的界面入口说明。

## 0.3.2

- 默认打开页改为「下载」。

## 0.3.1

- 修复单文件 UI 内联脚本 `export` 语法导致白屏。
- 后端版本统一读取功能版本，页面显示真实版本。

## 0.3.0

- 完成全链路审计优化：清理重复路由、降低同步阻塞、修复图片代理重定向白名单绕过、修正缓存提示与登录态竞态。

## 0.1.0

- 后端从 Node.js 重写为 **Python / FastAPI**（Unix Socket，仅经 fnOS 统一网关访问）。
- 站点配置（M-Team / Rousi）、BT 来源、qBittorrent 下载器配置；`apiKey` / `cookie` / 密码
  使用 AES-256-GCM 加密落盘，对外只回 `hasApiKey` / `hasCookie` / `hasPassword` 布尔标志。
- 配置原子写 + 备份（`config.json.bak`）+ 损坏自愈。
- 下载器连通性测试（qBittorrent `/api/v2/auth/login`），密码不回传、不写日志。
- 应用内功能热更：比对 GitHub 清单 → 下载并逐文件 SHA-256 校验 → 原子替换 →
  自动重启（优先 `appcenter-cli`，回退 `trim-cli` 会话）。
- 统一网关前缀剥离、`x-trim-userid` 鉴权、写请求同源校验、静态资源路径穿越防护。
