## 0.1.0

- 后端从 Node.js 重写为 **Python / FastAPI**（Unix Socket，仅经 fnOS 统一网关访问）。
- 站点配置（M-Team / Rousi）、BT 来源、qBittorrent 下载器配置；`apiKey` / `cookie` / 密码
  使用 AES-256-GCM 加密落盘，对外只回 `hasApiKey` / `hasCookie` / `hasPassword` 布尔标志。
- 配置原子写 + 备份（`config.json.bak`）+ 损坏自愈。
- 下载器连通性测试（qBittorrent `/api/v2/auth/login`），密码不回传、不写日志。
- 应用内功能热更：比对 GitHub 清单 → 下载并逐文件 SHA-256 校验 → 原子替换 →
  自动重启（优先 `appcenter-cli`，回退 `trim-cli` 会话）。
- 统一网关前缀剥离、`x-trim-userid` 鉴权、写请求同源校验、静态资源路径穿越防护。
