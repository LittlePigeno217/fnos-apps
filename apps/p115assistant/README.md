# 115网盘助手（p115assistant）— fnOS 应用

本地自研 fnOS 应用：115 网盘上传、STRM 生成（含刮削与字幕复制）、签到、302 中转播放、飞书通知。

## STRM 同步

STRM 同步除生成 `.strm` 外，会把云端同目录的**字幕与刮削元数据**实体复制到本地
STRM 同目录（开关「复制字幕和海报」，配置项 `strm_copy_sidecar`，默认开）：

- **字幕**：与媒体文件同目录同名的 `.srt/.ass/.ssa/.sup/.vtt`（播放器自动加载）。
- **刮削**：
  - 与媒体文件去扩展同名（大小写不敏感）的 `.nfo/.jpg/.png/.webp`；
  - Kodi/Emby/Jellyfin 风格固定刮削名：`movie.nfo`、`tvshow.nfo`、
    `poster.jpg/png`、`fanart.jpg/png`、`backdrop.jpg/png`、`folder.jpg/png`、
    `season*.jpg/png`、`season*-poster.jpg`、`season*-fanart.jpg`。
- 既有本地文件且大小一致时跳过；映射停用/删除时随 `.strm` 一并清理。

旧配置键 `strm_add_subtitles` 仍兼容读取（`true`/未设置均视为开启）。

仓库路径：`apps/p115assistant/`（打包内容在 `fnos/` 下）。由统一更新引擎 `scripts/update.sh` 维护构建与热更清单，结构权威文档见 `docs/architecture.md`。

## 版本双轨制（重要）

| 版本 | 位置 | 含义 |
|---|---|---|
| **功能版本** | `apps/p115assistant/VERSION`（单一事实源）→ 同步到 `runtime-manifest.json` 与 `store.js` 字面量 | 应用内功能热更新版本；设置页「关于」组的版本徽标与「检查功能更新」按钮使用 |
| **FPK 版本** | `fnos/manifest` `version` → 构建注入 `config/bootstrap/p115assistant-version.env` | 安装包版本；当前 `1.0.1`。发布模型=纯热更，不走 fpk 升级（FPK 版本不随功能热更递增） |

**规则**：日常功能开发只升功能版本（改代码 → `--bump` 生成清单 → 推送 → NAS `apply_hotfix`），无需频繁发 fpk；FPK 版本在纯热更模型下保持 `1.0.1`，若未来启用 fpk 升级通道按官方语义随发布递增。

## 热更新机制

- **清单**：`apps/p115assistant/runtime-manifest.json`（version / generated_at / files{安装相对路径: sha256, size}）
- **映射规则**（hotfix.js `rawRel` 与 gen 脚本同源）：
  - 安装 `server/*.js` ← 仓库 `apps/p115assistant/fnos/app/server/*.js`
  - 安装 `www/*` ← 仓库 `apps/p115assistant/fnos/app/ui/*`
- **下载源**：raw.githubusercontent.com 直连，失败自动回退 ghproxy.net / ghproxy.com 镜像（公开只读代码，无敏感）
- **安全**：路径白名单（仅 server/ www/）+ 拒绝路径穿越；下载后 SHA-256 校验（与清单不符不落盘）
- **备份与失败处理**：替换前备份到 `patches/backup/<时间戳>/`（应用数据目录）；任一步失败（含 SHA-256 校验失败）时从备份回滚已替换文件，并写 `patches/rollback.json` 记录原因与回滚清单，避免新旧版本混合（K1）
- **生效**：应用功能文件后自动重启（后端）或刷新（前端）；设置页「关于」组的「检查功能更新」入口

## 发布流程（功能热更，统一引擎）

```bash
# 1. 修改 fnos/app/server|ui 下运行时文件
# 2. 递增功能版本 + 同步 store.js/页面版本字面量 + 生成热更清单
python3 scripts/gen_runtime_manifest.py --app p115assistant --bump
# 3. 构建（可选；纯热更可不构建 fpk）+ 重生成清单
./scripts/update.sh p115assistant
# 4. 校验清单与仓库一致
python3 scripts/gen_runtime_manifest.py --app p115assistant --check
# 5. 提交并推送（runtime-manifest.json 必须随代码一起提交）
git add apps/p115assistant && git commit && git push
# 6. 等 CDN 传播（1-3 分钟），NAS 上 POST /apply_hotfix → 自动重启
```

> 新增运行时文件：server/*.js 或 app/ui/* 自动被清单发现（`gen_runtime_manifest.py` 自动扫描），无需手动注册；
> 唯一例外是 `server/package.json`（依赖清单，不属于热更文件）。

## 发布流程（fpk 安装包）

```bash
./scripts/update.sh p115assistant     # 产物 dist/p115assistant_<fpk_version>_all.fpk（fpk 版本取 manifest 实值）
scp dist/*.fpk nas:/tmp/
trim-cli app install-fpk /tmp/p115assistant_<fpk_version>_all.fpk --accept-license --yes --custom-parameters "[]"
```

## 安全边界（威胁模型）

> 以下描述的是当前**实际**具备的安全属性，供部署与风险评估参考，非承诺性保证。

- **凭据加密 = 混淆而非防护**：cookie / tokens / fnos_password 用 Fernet
  （AES-128-CBC + HMAC-SHA256）加密落盘，但密钥种子（`p115liteassistant_redirect_secret.json`，
  经 PBKDF2 派生密钥）与密文**同在一个数据目录**。对能读取该目录的本地攻击者，种子与密文
  同时可得，「加密存储」不构成实质保护。它只防「意外读取 / 备份被拖走明文」这类场景；
  真正的部署侧防护是数据目录权限最小化（`0o700`）与运行账号 root 化。
- **302 播放中转暴露面**：`/redirect` 中转监听绑定 `0.0.0.0:<relay_port>`（默认 `3667`），对
  所在网段全部网卡开放。请求靠 **HMAC 签名 + 每 IP 60 req/60s 限流**保护，无用户名/密码认证
  （播放器直连取链的用例所需）。它不是开放代理（无有效签名不转发生效），但可被局域网内端口
  扫描探测。若 NAS 直连不可信网段（客用 Wi-Fi / 公网），建议在防火墙或路由器层面把
  `<relay_port>` 的入站访问限制到受信 VLAN / 网段。
- **`get_config` 不泄露敏感值**：响应只下发 `PUBLIC_CONFIG_FIELDS` 白名单字段，cookie /
  tokens / fnos_password 永不下发，feishu_webhook 掩码显示（真机验证）。

## 本地校验

```bash
# 清单与仓库一致性校验（发布前跑）
python3 scripts/gen_runtime_manifest.py --app p115assistant --check
```

## 构建合约（scripts/apps/p115assistant/）

| 脚本 | 作用 |
|---|---|
| `meta.env` | 构建合约（唯一差异承载点：FILE_PREFIX / RELEASE_TITLE / DEFAULT_PORT / HOMEPAGE_URL / CATEGORY / POST_INSTALL_NOTE） |
| （统一引擎）`scripts/update.sh` | 构建 → `dist/<file_prefix>_<fpk_version>_all.fpk` + 自动重生成热更清单 |
| （统一引擎）`scripts/gen_runtime_manifest.py` | 生成/校验热更新清单（自动发现 + 双向映射校验；`--check` 模式供 CI） |
