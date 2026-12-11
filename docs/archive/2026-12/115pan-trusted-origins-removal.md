# 「可信来源域名」配置项：现状判定与三套处置方案

> 范围：p115assistant（115 网盘助手）功能热更版本 1.6.1 代码现状。
> 目标：判断能否删除设置页的「可信来源域名」配置项，给出可执行的三种处置方案与推荐。
> 本轮只做代码级分析 + 方案设计，**未连 NAS、未改任何运行时文件**。

---

## 0. 结论摘要

| 问题 | 结论 |
|---|---|
| 值是什么形态？ | **JSON 数组**（主机名字符串列表），默认 `[]`。元素小写、去空白、去重；点开头 = 通配子域；**不支持 `*`**。 |
| 现在的实际值？ | 若用户从未手改过 `config.json` → 必然是 `[]`。若手改过 → 可能有值，但**界面永远显示空文本框**，且任何一次「保存设置」都会把它静默清成 `[]`。 |
| 能删吗？ | **能，且建议删（方案 A）**。它不承担任何防护职责，只是一份"额外放行清单"；删掉是**收窄**信任面，不是拆掉一层防护。 |
| 唯一代价 | 网关把 `Host`/`X-Forwarded-Host` 改写成内网地址的自建反代用户，写操作会 403，且再无 UI 自救路径。 |
| 强烈建议同时做的 | 把 403 文案里"请在设置中添加可信来源"改掉（否则指向一个已不存在的输入框）。 |

**关键发现**：`trusted_origins` 是全应用 **31 个可写键里唯一"写得到但读不出"的键**（`EDITABLE_CONFIG_FIELDS` 31 / `PUBLIC_CONFIG_FIELDS` 33，差集只有它一个）。这不是设计，是个 bug —— 也是这次删除诉求的真实来源。

---

## 1. 现状：它到底在哪、怎么生效

### 1.1 六个触点（4 个运行时文件）

| # | 位置 | 作用 | 行号 |
|---|---|---|---|
| 1 | `app/ui/index.html` | 设置卡里的 `<textarea id="trustedOrigins">` + 说明文案 | 1187–1193（7 行 `.setting-row`） |
| 2 | `app/ui/index.html` | `saveAppCfg()` 组装 `updates.trusted_origins`（逗号/换行切分、小写、去重） | 4105–4110（5 行） |
| 3 | `app/ui/index.html` | 回显 `renderAppCfg()`：`d.trusted_origins.join("\n")` | 4784（1 行） |
| 4 | `app/server/store.js` | `DEFAULT_CONFIG.trusted_origins: []` + 2 行注释 | 76–78 |
| 5 | `app/server/server.js` | `EDITABLE_CONFIG_FIELDS` 里的 `"trusted_origins"`（写白名单） | 240 |
| 6 | `app/server/main.js` | 读配置 → 传给同源校验；`matchTrustedOrigin()` 放行分支；导出 | 128–129 / 145–148 / 161–177 / 315–322 / 857 |

第 7 处是文案：`csrfDenyMessage()`（main.js:189）拼出
`拒绝跨站请求：来源校验未通过（检测到来源 x.x，如确需放行请在设置中添加可信来源）`。

### 1.2 调用链（写操作只有这一道门）

```
POST /api/* (写)
  └─ main.js handle()
       ├─ ① X-Trim-Userid 非空？（网关头，缺则 WRITE_DENY_GATEWAY）
       ├─ ② sameOriginOk(headers, _reqMeta.host, trustedOrigins)
       │     ├─ 无 Origin/Referer            → 放行（交 ①）
       │     ├─ Origin 命中官方隧道域        → 放行（fnconnect.net / 5ddd.com）
       │     ├─ Origin 命中 trustedOrigins   → 放行   ← 本项唯一作用点
       │     ├─ 无从比对自身 host            → 拒
       │     └─ Origin.hostname == self.hostname（忽略端口）→ 放行，否则拒
       └─ ③ 业务 ACTION
```

其中 `_reqMeta.host = headers["x-forwarded-host"] || headers["host"]`（main.js:245）。
**这一行很关键**：只要网关或反代把原始 Host 透传，浏览器 Origin 与它同名，②最后一关直接通过，根本用不到可信来源清单。

### 1.3 精确回答三问

**Q1：值是什么形态？**

- 类型：`string[]`，JSON 数组。`store.js` 默认 `[]`。
- 元素语义（`matchTrustedOrigin`，main.js:162）：
  - 精确：`nas.example.com` → `hostname === "nas.example.com"`；
  - 通配：`.mydomain.net`（**点开头**）→ `hostname.endsWith(".mydomain.net")`；
  - 空串/空元素 → `continue`（忽略）；
  - 非数组（字符串、数字、null、对象）→ `Array.isArray` 失败 → **一律不命中**（等于没配）。
- **不支持 `*`**：元素 `"*"` 只在 `hostname === "*"` 时命中，现实中永不成立。前端也没有任何通配转换逻辑（只做 `split(/[\n,]+/)` + `trim` + `toLowerCase` + `Set` 去重）。
- **没有格式校验**：`saveConfig()`（server.js:2119）只按 `EDITABLE_CONFIG_FIELDS` 过滤键名，**不校验值的形状**。所以：
  - 元素 `.com` 会放行**整个 TLD** 下所有域名（`evil.com`.endsWith(`.com`) = true）；
  - 元素 `"*"`、`"http://x"`、`"a b"` 全部可以原样落库，静默失效；
  - 任何 JSON 值都能存进去（字符串 `"a.com"` 存成非数组 → 永远不命中）。

**Q2：现在的实际值是什么？**

我这边没有 NAS 访问（本轮不连），所以分两种情况给判断，且两种情况都有代码依据：

- **从未手改过 `config.json`** → 必然是 `[]`。因为全站唯一的写入口就是设置页那个 textarea，而它回显出来永远是空的（见下条），保存时写的就是 `[]`。
- **手改过 `config.json`** → 可能有值，形如 `["nas.example.com", ".mydomain.net"]`。但界面**看不见**（原因见下条），用户会以为"没配置"；一旦他为了改别的字段点了「保存设置」，`saveAppCfg()` 无条件带上 `updates.trusted_origins = []` → **静默清空**，且无任何提示。

**为什么界面永远看不见**：`get_config` 只回 `PUBLIC_CONFIG_FIELDS` 里的键（server.js:2100 循环），而 `trusted_origins` **不在**这个集合里（它只出现在第 240 行的 `EDITABLE_CONFIG_FIELDS`）。于是：
`d.trusted_origins === undefined` → index.html:4784 写入 `""` → 文本框永远空 → 保存时按空值写回 `[]`。

对比 `feishu_webhook`：同为密码型、同样不回显，但服务端有"空值=保持当前"的特判（server.js:2125）。`trusted_origins` **没有**这个特判，所以"空"= 清空。这是不对称的，也是这个键真正危险的地方：**用户可能已经把一份可信来源清单悄悄弄丢了，而他永远不知道**。

**Q3：删除会连带什么影响？**

| 关注点 | 结论 |
|---|---|
| 旧 `config.json` 里残留 `trusted_origins` 键 | 无害。`getConfig`/`saveConfig` 都不因未知键报错；`DEFAULT_CONFIG` 里删掉后，该键既不会被读出也不会被展示。**但会永久残留**——因为写路径删了以后没人能再改它（`saveConfig` 只 merge 不 delete）。属死数据，不影响运行。 |
| `save_config` 少传这个字段会不会报"缺字段"？ | 不会。`saveConfig` 遍历 payload 逐键白名单过滤，**无必填校验**；现有 `feishu_webhook`/`relay_port` 都是可选传。前端根本不会再传它。 |
| 其他模块有没有用它？ | 没有。`notify.js`/`webhook`/302 中转（HMAC）/定时任务全都不碰；全仓 **0 处 CORS 头**。唯一消费点是 main.js 那道同源校验。 |
| 仓库文档要不要同步？ | 不用。仓库内 `.md` **0 处**提到 `trusted_origins`/「可信来源」（只有 `generated/` 下的分析文档提过）。 |
| 红线段测试 | `tests/` 下 **0 处**引用，无红线段依赖。 |
| 安全性 | **净变好**。删掉的是"额外放行清单"，不是拦截层：①网关头 ②同源校验 ③官方隧道豁免 ④畸形头拒绝 全部保留。而且现在这份清单**可被误配放大**（`.com` 放行全 TLD、无校验），删掉等于消掉一个可被配置错误打开的缺口。 |
| 付出的代价 | 网关把 `Host`/`X-Forwarded-Host` 改写成内网地址（如 `127.0.0.1:5666`）的反代用户，写操作 403 且**再无 UI 解法**。用 fnOS 桌面直连、官方隧道（fnconnect.net / 5ddd.com）、或反代透传原始 Host 的用户**完全不受影响**。 |

---

## 2. 三套方案

### 方案 A：彻底删除（推荐）

**撤回 6 个触点 + 1 处文案，共 4 个运行时文件。**

| 文件 | 改动 | 规模 |
|---|---|---|
| `app/ui/index.html` | 删 1187–1193 整个 `.setting-row`（`#tab-settings` 内 `.setting-row` 5 → 4：配置行 4 → 3 + 保存行）；删 4105–4110 的 `toEl` 块（5 行）；删 4784 回显行（1 行） | −13 行 |
| `app/server/store.js` | 删 76–78（2 行注释 + `trusted_origins: [],`）→ `DEFAULT_CONFIG` 38 → 37 键 | −3 行 |
| `app/server/server.js` | 删 240 的 `"trusted_origins",` → `EDITABLE_CONFIG_FIELDS` 31 → 30 | −1 行 |
| `app/server/main.js` | ① 129 行签名 `sameOriginOk(headers, host)` 去第三参，128 行注释同步删半句；② 删 144–147 `matchTrustedOrigin` 放行分支（含注释 4 行）；③ 删 160–175 整个 `matchTrustedOrigin()`（16 行含注释 + 空行）；④ 删 315–321 配置读取块（7 行），调用处 322 去第三参；⑤ 177–178 函数注释 + 189 返回文案改掉；⑥ 857 行 `module.exports` 去掉 `matchTrustedOrigin` | −28 行，改 6 行 |

**403 文案怎么改**（必须做，否则指向已删的输入框）：

```
拒绝跨站请求：来源校验未通过（检测到来源 x.x，如确需放行请在设置中添加可信来源）
→
拒绝跨站请求：来源校验未通过（检测到来源 x.x）。请从 fnOS 桌面打开应用；若经自建反向代理，请确认已透传 Host / X-Forwarded-Host。
```

保留 `csrfDenyMessage(headers)` 的"带出真实来源域名"能力——排查时这是最有用的信息，只是不再指向一个不存在的设置项。

**为什么这是安全上的净收益**：

- 删的是"例外清单"，不是校验层。四道现有机制一行未动。
- 现有清单**没有格式校验**，`.com` 一条就能放行整个 TLD——这是配置错误就变洞的典型形态。删掉即消除。
- 它还是全站唯一"写得到读不出"的键，带着"看不见 + 一保存就清空"的双重坑。

**残留处理**：`config.json` 里的 `trusted_origins` 会成为永久死键（没人能再写它）。不建议为它加一次性清理（要引入启动时写盘），留着无害。

---

### 方案 B：只删前端，后端保留（最小改动）

只改 `app/ui/index.html` 三处（同 A 的前三行），后端 0 改动。

**能达成**：设置页少一行，用户不再看到这个输入框。

**做不到 / 反而更糟**：

- `trusted_origins` 仍然是可写键、`main.js` 仍然读它。**若 config 里已有非空值，它照样放行**，只是界面上再也看不到、也改不掉（只能手改文件）。
- 这就是安全项最坏的状态：**不可见、不可审计、无法从 UI 关闭**。用户以为"已经删掉了"，实际还开着。
- 顺带把 A 想解决的根 bug（回显永远空、保存即清空）藏进了地毯下——bug 没消失，只是没有界面去触发它了。

**适用**：只想让设置页少一行、且明确接受"残留值仍生效"。**不推荐**。

---

### 方案 C：降级保留（移进高级折叠 + 先修 bug）

保留能力，但把它从主流设置里挪走，并**修掉回显 bug**（这步不能省，否则保留一个隐形放行清单比删掉更危险）：

1. `server.js` `PUBLIC_CONFIG_FIELDS` **加** `"trusted_origins"` —— 修的正是 1.3-Q2 那个根 bug：加进公开集合后，界面能回显当前值，用户至少知道自己在放行谁。
2. `index.html` 把该行移进设置页的「高级」`<details>`（复用现有 `settings-group` / `details` 样式，不新增 CSS）。
3. 给 `saveAppCfg()` 补最小校验：拒绝元素过宽的后缀（单段如 `.com`、`com`），提示"请填写完整域名，如 nas.example.com 或 .mydomain.net"。
4. 版本 bump 同 A。

**代价**：为了一个边缘部署场景（网关改写 Host 的自建反代），长期维护一个跨 4 文件的安全豁免键 + 一段放行逻辑 + 一份前端校验；设置页配置项不减反增复杂度。

**适用**：如果能确认社区里有相当比例的用户在自建反代下被 403 卡住，且短期不想让他们改用官方隧道 —— 那就选 C，但**必须**连同第 1、3 步一起做，只做第 2 步就是方案 B（更糟）。

---

## 3. 推荐

**选 A。**

理由按权重排序：

1. **它不承担防护职责**。防 CSRF 靠的是"同源比对 + 网关头 + 官方隧道豁免"，可信来源清单只是一份"用户说这个域名也算我"的例外表。删例外表不等于拆防线。
2. **正常部署路径不需要它，而且这点可自证**。默认值就是 `[]`（`store.js:78`），即**开箱即用时这份清单是空的**；既然应用现在能正常保存设置/上传/删除，就已经证明同源比对在实际部署里天然通过 —— 否则所有人开箱就该 403。机制上也说得通：`_reqMeta.host` 取 `x-forwarded-host || host`，fnOS 桌面直连同源，官方隧道域已硬编码豁免，反代只要透传原始 Host（Nginx 默认 `proxy_set_header Host $host`）也同源通过。真正会栽的只有"反代把 Host 改写成内网地址"这一种姿势。
3. **它现在就是坏的**，而且坏得很隐蔽：`PUBLIC_CONFIG_FIELDS` 漏了它 → 界面永远空 → 用户一保存就丢配置，还不知道丢了。这种"看起来在用、实际在悄悄清空用户配置"的键，留着比删掉风险更高。
4. **它可被误配放大**：`.com` 一条放行整个 TLD，且没有任何校验拦着。删掉即消除这个口子。
5. 删完设置页少一整行（配置行 4 → 3），配置键 38 → 37，用户心智负担和代码表面积同时变小。

**若担心反代用户**：把 403 文案改成明确指引（方案 A 已含），并在发布说明里写清"经自建反代请确认透传 Host / X-Forwarded-Host"。这比留一个隐形输入框有效得多。

---

## 4. 方案 A 的落地清单（可直接照做）

### 4.1 改代码（4 文件）

1. `fnos/app/ui/index.html`
   - 删 `<div class="setting-row" style="align-items:flex-start">` 整块（1187–1193，含 `trustedOrigins` textarea 与说明）
   - 删 `saveAppCfg()` 里 `const toEl = el("trustedOrigins"); if (toEl) {…}`（4105–4110）
   - 删 `renderAppCfg()` 里 `if (el("trustedOrigins")) …`（4784）
2. `fnos/app/server/store.js` — 删 76–78
3. `fnos/app/server/server.js` — 删 240 `"trusted_origins",`
4. `fnos/app/server/main.js` — 按 §2-方案A 表格六处改；403 文案按 4.1 上方的替换文案改

### 4.2 发版（不要手改哈希）

```bash
# 在仓库根（/…/Projects/fnos-apps）
python3 scripts/gen_runtime_manifest.py --app p115assistant --bump   # VERSION 1.6.1→1.6.2
                                                                      # 自动同步 store.js version: / update.js CURRENT_VERSION / index.html vX.Y.Z 三处字面量
                                                                      # 并重算 16 个文件的 sha256+size
python3 scripts/gen_runtime_manifest.py --app p115assistant --check    # 校验清单与仓库一致
git add apps/p115assistant && git commit && git push                   # runtime-manifest.json 必须一起提交
# 等 CDN 1–3 分钟 → NAS POST /apply_hotfix → 自动重启
```

本次改到清单里 16 个文件中的 4 个（`server/main.js`、`server/server.js`、`server/store.js`、`www/index.html`），其余 12 条哈希不变（`--bump` 会统一重算，无需人工比对）。

### 4.3 上线后验证（8 条，可按顺序打勾）

1. 设置页**无**「可信来源域名」行；`#tab-settings` 内 `.setting-row` 5 → 4；DOM 里 `document.getElementById("trustedOrigins") === null`。
2. 配置键 38 → 37；`get_config` 返回体里**不含** `trusted_origins`（删前也不含，此处只是确认没新引入）。
3. 「保存设置」仍正常（改 `relay_port` / `checkin_time_range` 各存一次，刷新后值保留）。
4. 正常同源写操作全通：登录、保存设置、上传、删除、STRM 映射增删各一次 → 无 403。
5. 伪造跨站来源 → 必拒：
   `curl -H 'Origin: https://evil.example' -H 'X-Trim-Userid: u1' …/api/save_config` → 403，文案为**新文案**，不再出现"设置中添加可信来源"。
6. 官方隧道豁免未受影响：`Origin: https://abc.fnconnect.net` → 放行（这是硬编码 `TRUSTED_TUNNEL_DOMAINS`，本轮一行未动）。
7. 无 Origin 的本地调用（`curl` 不带 Origin/Referer + 合法网关头）→ 放行；不带网关头 → 仍是 `WRITE_DENY_GATEWAY`。
8. 版本徽标 `v1.6.2`；`--check` 通过；NAS 上 `Backups/` 有上一版可回滚。

### 4.4 风险与回滚

- **风险等级：低**。纯减法，无新增分支、无新增配置、无迁移逻辑。
- **唯一功能风险**：反代改写 Host 的用户写操作 403。可观测（403 文案会直接告诉他查 Host 透传），可回滚。
- **回滚**：热更新按文件哈希备份在 NAS 应用数据目录 `Backups/`，重新 `apply_hotfix` 上一版清单即可；`config.json` 未被本次改动波及（旧键原样留着）。

---

## 5. 附：本轮核过的证据（可复现）

```bash
# 1) trusted_origins 全仓触点
grep -rn "trusted_origins\|可信来源" apps/p115assistant/fnos/app --include=*.js --include=*.html
# → ui/index.html:1189,1192,4106,4109,4784 / server/store.js:76,78 / server/server.js:240 / server/main.js:128,315,318,322,857

# 2) 写得到但读不出（本项是唯一差集）
node -e '...'   # EDITABLE 31 / PUBLIC 33 / 写-only: trusted_origins / 读-only: version, login_client_type, watch_enabled

# 3) 默认值与非数组行为
# store.js:78  trusted_origins: []
# main.js:164  if (!hostname || !Array.isArray(trustedOrigins)) return false;

# 4) 无格式校验
# server.js:2119-2123  saveConfig 仅按 EDITABLE_CONFIG_FIELDS 过滤键名，不校验 value 形状

# 5) 断言无红线段/文档依赖
grep -rn "trusted" apps/p115assistant/tests/          # 0 命中
grep -rln "可信来源\|trusted_origins" --include=*.md .  # 0 命中（仓库文档）
```
