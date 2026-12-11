# config 4 个加密字段每次被重写 —— 代码级定性

> **结论先说（6 条）**
> 1. **加密不在 `crypto.js`。** `crypto.js` 是 p115cipher（pickcode / RSA 取链），跟 config 字段毫无关系。config 的 Fernet 加解密在 **`store.js`**（`store.js:86-160`，AES-128-CBC + HMAC-SHA256，与 Python `cryptography.Fernet` 互通）。
> 2. **密钥不随重启变化。** 三代派生全是确定性的：落盘密钥 = `pbkdf2("p115assistant|<数据目录路径>", salt+":redirect:v1")` → 解出仓库里的 Fernet secret → `pbkdf2(secret, salt)` = config 加密密钥。**只要数据目录路径不变、secret 文件没丢，同一把密钥永远可用。没有"每次启动派生新密钥"这回事。**
> 3. **4 个字段一起变，是因为"一次 save 就把 4 个字段全重新加密"，不是因为 token 刷新碰了它们。** `_encryptConfig()` 每次都遍历 `ENCRYPTED_FIELDS = ["cookie","tokens","fnos_password","feishu_webhook"]` 全量重加密；Fernet 每次用**随机 IV**，所以同明文也必然产出不同密文。
> 4. **对 `feishu_webhook` / `fnos_password` 是纯幂等重加密**（明文未变），**对 `tokens` 是内容真变了**——`_persistTokens()` 每次都带 `refresh_time: Math.floor(Date.now()/1000)`，所以 tokens 明文必然变；`cookie` 多半只是被顺带重加密。文件大小 `3667 B → 3667 B` 不变，正好对上"长度都没变、内容可能变了"。
> 5. **不是 1.6.5（也不是 1.6.4）引入的。** 这套 Fernet 落盘从 1.2.2/1.2.4 就在（`git log -S'fernetEncrypt'`），1.6.1 的打包副本里 `ENCRYPTED_FIELDS` 与本版**一字不差**；1.6.4/1.6.5 两个补丁只动 `server.js`。
> 6. **不建议改加密逻辑**（它是对的）；**值得改的是两处可观测性/防雷**：① `_onTokensChanged` / `checkLogin` 的写回**不打日志**（这就是"静默"的来源）；② 解密失败时字段会保留**密文**，若之后被 save 就会**双重加密**（`tokens` 还会被清成 `{}`）——这是唯一真正的雷。

> 本文只做代码分析：**没改任何源码、没碰 NAS**。

---

## 1. 模块定位：`crypto.js` 不是 config 加密

`fnos/app/server/crypto.js`（282 行）导出的是 `rsa_encrypt/rsa_decrypt/rsa_gen_key/pickcodeToId/toId`，全部服务于 115 的 **pickcode / 302 取链 payload**（`RSA_N/E`、`G_key_l`、`G_kts`、`XOR`）。它**不认识** cookie/tokens：

```js
module.exports = {
  rsa_encrypt: rsaEncrypt, rsa_decrypt: rsaDecrypt,
  rsaEncrypt, rsaDecrypt, rsa_gen_key,
  pickcodeToId, toId, ALPHABET, PREFIX_TO_REV, ...
```

config 字段加密在 **`store.js:86-160`**：

```js
// 格式：0x80 | 8 字节时间戳 | 16 字节 IV | AES-128-CBC 密文 | 32 字节 HMAC-SHA256
function fernetEncrypt(plaintext, key) {
  ...
  const iv = crypto.randomBytes(16);            // ← 每次随机 → 同明文必然不同密文
  const cipher = crypto.createCipheriv("aes-128-cbc", encKey, iv);
```

加密范围（`store.js:78-80`）：

```js
const ENCRYPTION_SALT = "p115liteassistant_v1";
const ENCRYPTED_FIELDS = ["cookie", "tokens", "fnos_password", "feishu_webhook"];   // ← 正好是现场那 4 行
```

`gAAAAA` 前缀 = base64url 的首字节 `0x80`（Fernet version）——现场观察到的正是这个格式，与代码一致。

---

## 2. 密钥链：三代派生，全部确定性

```js
  /** 302 取链 secret 落盘加密的「稳定密钥」：仅由「数据目录路径+应用名」+ 常量盐派生，
   * 永远稳定（不依赖任何运行时环境变量），是本机唯一权威的落盘密钥。 */
  _redirectFileKey() {                                        // store.js:205-207（注释在 200-204）
    const basis = `p115assistant|${this._dir}`;
    return crypto.pbkdf2Sync(basis, ENCRYPTION_SALT + ":redirect:v1", 100000, 32, "sha256");
  }

  getRedirectSecret() {                                       // store.js:228-250
    const stored = this._readJson(REDIRECT_SECRET_KEY);        // <data>/<REDIRECT_SECRET_KEY>.json
    for (const { key, stable } of this._redirectKeyCandidates()) {
      const plain = fernetDecrypt(stored, key);
      if (plain !== null && plain.length >= 16) { ... return plain; }
    }
    // 全部候选失败 → 视为损坏，重新生成 32 字节随机 secret 并落盘
    const generated = crypto.randomBytes(32).toString("hex");
    ...
  }

  _encryptionKey() {                                           // store.js:255-266
    if (this._encryptionKeyCache === null) {
      const secret = this.getRedirectSecret();
      this._encryptionKeyCache = crypto.pbkdf2Sync(secret, ENCRYPTION_SALT, 100000, 32, "sha256");
    }
    return this._encryptionKeyCache;
  }
```

链式关系与生命周期：

| 层 | 输入 | 稳定性 | 存哪 |
| --- | --- | --- | --- |
| ① 落盘密钥 `_redirectFileKey()` | `"p115assistant|" + this._dir` + 常量盐 | **确定性**：同一数据目录路径 → 永远同一把 | 不落盘（每次现算） |
| ② redirect secret（32 字节 hex） | ①加密的 Fernet 密文 | **持久**：只要 secret 文件在且能解开 | `<data>/<REDIRECT_SECRET_KEY>.json`（Fernet 密文） |
| ③ config 密钥 `_encryptionKey()` | `pbkdf2(②, salt, 100k)` | **持久**（因为②持久） | 只在内存缓存（`_encryptionKeyCache`），进程重启重算 |

**所以：重启后同一把密钥照样能用，旧密文照常能解开。** 唯一的"漂移源"是历史遗留的 `_redirectEnvKey()`（`TRIM_API_TOKEN` 派生），它只在**解密候选**里出现，命中后立刻用稳定密钥重加密迁移（`store.js:236-239`），不参与新加密。

**同一个 `this._dir` 是隐含前提**：数据目录改成别的路径（换挂载点、换安装位置、恢复到新目录）→ ①变了 → ②解不开 → `getRedirectSecret()` **生成新 secret** → ③变 → 4 个字段全解不开。见 §5。

---

## 3. 谁会写 config？——14 个调用点，只有 2 个是"静默"的

`saveConfig` 会整份重加密（`store.js:289-305`），所以**任何一次 save 都会让这 4 个字段全部换密文**。写 config 的调用点全表（`grep -n 'saveConfig(\|updateConfig(' *.js`）：

| 行 | 调用者 | 触发 | 有日志？ |
| --- | --- | --- | --- |
| `server.js:2443` | `_onTokensChanged()` | **115 token 获取/刷新** 回调（`client._persistTokens`） | **无**（只在失败时 `console.warn`） |
| `server.js:2661` | `saveConfig` **HTTP handler** | 用户在界面改配置 | ✅ `配置已保存：<keys>`（`2690`） |
| `server.js:2782` | `checkLogin()`（登录状态检查） | 扫码浮层轮询命中 `status===2` | **无** |
| `server.js:2789` | `logout()` | 用户退出 | ✅（`recordLog` 略） |
| `server.js:3075/3092` | 上传映射增删 | 用户操作 | ✅ |
| `server.js:3201` | `_syncWatcher()` | **启动时**/开关变更，且 `watch_enabled` 与实际不一致 | ❌ 无（一次性收敛） |
| `server.js:3647/3660` | watcher 启停 API | 用户操作 | ✅ |
| `server.js:4135/4141` | `fnosLogin` / `fnosForget` | 用户填/清 fnOS 凭据 | ✅ |
| `server.js:4280/4299` | STRM 映射保存/删除 | 用户操作 | ✅ |

**启动序列**（`main.js:760-784`）：`_syncWatcher()` → `_syncStrmDeleteWatcher()` → `_syncShadowLedger()`。其中**只有 `_syncWatcher()` 可能写 config**，且条件是 `Boolean(config.watch_enabled) !== shouldWatch` —— 收敛后就再也不写，**不会每次重启都写**。

**所以"start 之后 7 秒"最可能是第 1 行**：`_onTokensChanged`。链路：

```
某个 115 请求（界面拉数据 / 登录状态检查 / 302 取链 / 首页自动刷新）
  → U115Client 发现 access_token 过期 → 刷新 → _persistTokens()
  → tokenSaver 回调 → Server._onTokensChanged()            （server.js:2436-2447）
  → store.saveConfig(整份 config)                          ← 重加密 4 个字段
```

这条路径**故意不打 `recordLog`**（只在 `catch` 里 `console.warn`），于是"配置被改了但日志里什么都没有"——这正是你们一直追的「token 静默回写」。

### 3.1 用你们自己那份 diff 就能锁定写入者（排除法）

现场 diff **只有 4 行变化，全是加密字段**，**没有任何明文字段变化**。这一条把候选砍到 2 个：

| 写入者 | 会改的明文字段 | 与"只有 4 个加密字段变"是否相符 |
| --- | --- | --- |
| `_syncWatcher()`（启动即跑，最像"7 秒"） | `watch_enabled`（明文） | ❌ **排除**：它一旦写入，`watch_enabled` 必在明文里体现 |
| `saveConfig` handler（用户操作） | 用户改的键（明文） | ❌ 排除：除非用户刚好只改了敏感字段，且日志会有 `配置已保存` |
| `fnosLogin` / `logout` | `fnos_username` / `login_client_type` | ⚠️ 若值未变则不可见，但都需要人动手 |
| **`_onTokensChanged()`** | 只改加密字段（`tokens`）+ `login_client_type`（值不变则无痕） | ✅ **相符** |
| **`checkLogin()` status===2** | 同上（`tokens`/`cookie`） | ✅ **相符** |

→ **写入者是"115 登录态持久化"（token 刷新 / 登录态确认），不是配置变更、也不是启动例程。** 配合 §4 的 `refresh_time` 论证，结论闭合：`tokens` 明文真的变了，其余三个字段只是被整组重加密。

**决定性判据（只读，不碰配置）**：

```bash
DATA_DIR=/vol1/@appdata/p115assistant
# ① 若那次写来自用户操作，run-log 必有这一行；没有就排除 handler 路径
grep -n '配置已保存' "$DATA_DIR"/logs/* 2>/dev/null | tail -5

# ② 若来自 token 刷新，日志里应能看到 token 刷新相关的行为（如取链/登录检查），
#    但没有 "配置已保存"；同时 config mtime 会精确落在该请求之后
stat -c '%y %s' "$DATA_DIR/p115assistant_config.json"

# ③ 直接看 tokens 里 refresh_time 是否被更新（解密后才能看，需在应用内看；或看界面「登录状态」时间）
```

> 7 秒 vs 之前那次 10 分钟（00:21:20）：**同一类写入者、不同触发时机**。启动后第一次碰 115 的时机取决于谁先发请求（界面轮询/自动刷新/302 取链），不是固定值。所以这两次是**同一机制**，不需要当成两件事查；但也不是"启动即写"（启动本身不写）。

---

## 4. 幂等性：哪些字段是"白写"，哪些真变

### 4.1 代码路径：加载 → 解密 → 原样再加密 → 写回

```js
  getConfig() {                       // store.js:269-287
    ...合并 DEFAULT_CONFIG...
    return this._decryptConfig(config);        // ← 解密成明文（内存）
  }
  saveConfig(config) {                // store.js:289-291
    this._writeJson(CONFIG_KEY, this._encryptConfig(config));   // ← 明文整份重新加密
  }
```

`_onTokensChanged` 的写法就是典型的"读整份 → 改 2 个字段 → 写整份"：

```js
  _onTokensChanged(tokens) {
      const config = this.store.getConfig();          // 解密得到明文
      config.tokens = Object.assign({}, tokens);      // 只有 tokens 真变
      if (this._client && this._client.clientType) config.login_client_type = ...;
      this.store.saveConfig(config);                  // 其余 3 个字段被原样重加密
```

### 4.2 Fernet 长度公式（用来解释"文件 3667 B 没变"）

token 字节数 = `1 + 8 + 16 + 16*ceil((len+1)/16) + 32`，再 base64url 编码。所以**密文长度是明文长度的阶梯函数**（16 字节一档），与 IV/时间戳无关。

- 现场：`3667 B → 3667 B`，字节数一模一样 → 4 个字段的**明文长度全部落在同一档**（不可能有字段被多包一层：双重加密会让长度跳 ~33%，文件至少涨几百字节）。
- `feishu_webhook` / `fnos_password`：没有任何代码路径在这条链上改它们的值 → **明文未变，纯幂等重加密**。
- `tokens`：`_persistTokens()`（`client.js:356-360`、`468`、`591`、`636`）每次都写 `refresh_time: Math.floor(Date.now()/1000)` → **明文必然变**（`refresh_time` 从 10 位变 10 位，长度不变，正好对上文件大小不变）。
- `cookie`：`_onTokensChanged` 不碰它 → 大概率也是幂等重加密（除非刷新流程同时更新了 cookie）。

**结论：这是"一次 save 触发整组重加密"，其中 `tokens` 内容真变（refresh_time），其余三个是纯幂等重写。**

---

## 5. 影响面

| # | 问题 | 结论 |
| --- | --- | --- |
| 1 | 应用内有谁依赖"密文稳定"？ | **没有**。全仓没有任何地方对 config 做哈希比对；`_clientSignature`（`server.js:2417-2431`）用的是**解密后的明文**（cookie/tokens/client_type/rate_limit_profile）。密文只写不读回比 |
| 2 | 外部校验会不会失效？ | **会**。你们用 `config sha256` 判断"配置有没有被改"——这个信号**从设计上就不可用**（任何一次 token 刷新都会让它变）。改用"解密后的字段值"或"`配置已保存` 日志 + 字段级对照" |
| 3 | 换设备 / 重装还解得开吗？ | **同一数据目录路径 + 完整恢复数据目录 → 解得开**。密钥只依赖 `p115assistant|<dataDir>` 与 secret 文件，**不依赖机器标识/MAC/CPU**。若恢复到**不同路径**，或 secret 文件丢失 → 解不开。见 5.1 |
| 4 | 是 1.6.5 引入的吗？ | **不是**。`git log -S'fernetEncrypt' -- store.js` 最早是 `1.2.2/1.2.4`（`8a6394e`/`92f5711`，其中 1.2.4 专门做"302 签名密钥稳定化，修复重启后旧 STRM 全部失效"）；1.6.1 打包副本 `generated/hotfix-1.6.1/files/server/store.js:82` 的 `ENCRYPTED_FIELDS` 与本版一字不差；1.6.4/1.6.5 补丁只动 `server.js` |

### 5.1 唯一真正的数据风险：解密失败 → 保留密文 → 被再加密 = 双重加密（`tokens` 会被清空）

`store.js:318-333`：

```js
  _decryptConfig(config) {
    for (const field of ENCRYPTED_FIELDS) {
      if (field === "tokens") {
        const parsed = decryptTokens(value, key);
        result[field] = parsed !== null ? parsed : {};      // ← 解不开 → 直接清成 {}
      } else {
        const plaintext = fernetDecrypt(value, key);
        if (plaintext !== null) result[field] = plaintext;   // ← 解不开 → 保留密文当明文
      }
    }
```

一旦密钥漂移（换数据目录路径 / secret 文件丢）：

1. `tokens` → `{}`，下一次 save 就把空对象加密写回 → **token 永久丢失**（需重新登录）；
2. `cookie` / `feishu_webhook` / `fnos_password` → **保留密文字符串**，下一次 save 把这串密文当明文再加密 → **双重加密**，此后无论密钥对不对都解不出原值；
3. 现场证据：文件大小不变说明**当前没有发生**双重加密（密钥是好的）。

> 这条不是本次现象的成因，但它是同一段代码里唯一会造成**不可逆损失**的路径，修的时候应该顺手处理（§7-b）。

---

## 6. 该不该修

**加密与重加密行为本身：不修。** 随机 IV 是 Fernet 的正确用法；"值变了才写"这条**其实已经成立**——`_onTokensChanged` 只在 token 真的刷新时被调用（且 `refresh_time` 必然变），不是定时轮询写。

**建议改两处（都不是加密逻辑）：**

**a. 让写回不再"静默"（1 行日志，零行为变化）**

```diff
  _onTokensChanged(tokens) {
    ...
      this.store.saveConfig(config);
+     this.recordLog(`115 登录态已更新（token 刷新，${Object.keys(tokens).length} 项），配置已重加密落盘`, "INFO", "AUTH");
    } catch (err) {
```

`checkLogin()`（`server.js:2769-2790`，写盘在 `2782`）同理。收益：以后任何人再用 `config sha256` 或 mtime 追"配置被谁改了"，日志里能直接对上，不用再逆向推理。**风险：无。**

**b. 防双加密 / 防 token 被静默清空（真正的雷，建议修）**

```diff
  _decryptConfig(config) {
      if (field === "tokens") {
        const parsed = decryptTokens(value, key);
-       result[field] = parsed !== null ? parsed : {};
+       // 解不开时保留原密文（不改写），并在 saveConfig 前拒绝把"看起来像密文"的值再加密
+       result[field] = parsed !== null ? parsed : value;
      } else {
        const plaintext = fernetDecrypt(value, key);
        if (plaintext !== null) result[field] = plaintext;
      }
```

配套：`_encryptConfig()` 里若某字段已是 Fernet 形态（`/^gAAAAA/`）且本次未显式更新 → **原样写回、不重复加密**，并 `recordLog` 一条 WARN。这样密钥漂移的后果从"数据不可逆损坏"降级为"需要重新登录 + 一条明确告警"。

**c. 可选（不推荐现在做）**：让 `saveConfig` 对"未变字段"沿用文件里已有的密文，使密文对未变字段稳定。收益只是外部比对方便，代价是多一份"必须确认密钥没变"的耦合判断——**不如直接改运维判据（§7）省事**。

---

## 7. 给运维的判据修正（立刻生效，不需要改代码）

1. **不要再用 `config` 文件的 `sha256` 作为"配置有没有被改"的证据。** 任何一次 115 token 刷新都会让它变，这是设计使然。
2. 判断"配置是否被改"用这两条：
   - **字段级**：解密后（应用内 `get_config` 接口返回的就是明文，敏感字段已 mask）逐字段比对；
   - **日志级**：`配置已保存：<keys>`（用户操作）vs **无该行但 mtime 变了**（token 刷新等静默写回）。
3. 判断"哪 4 个字段变了"没有诊断价值——**只要有一次 save，这 4 个必然全变**。要看的是"这次 save 是谁触发的"（§3 的表 + §6-a 的日志）。
4. 迁移/备份：**必须整目录 `cp -a` 数据目录**（含 secret 文件），且**恢复到同一路径** `/vol1/@appdata/p115assistant`。换路径 = 4 个字段全解不开 + `tokens` 被清空。
5. 现场看到 `gAAAAA...` 变长（比原来长 30%+）→ 说明已经双重加密过（§5.1），立刻停机留档，不要继续让它写。

---

## 8. 只读验证命令（不碰配置内容）

```bash
DATA_DIR=/vol1/@appdata/p115assistant
CFG="$DATA_DIR/p115assistant_config.json"

# ① 现在被加密的是哪几个字段（只看键名与类型，不打印值）
jq -r 'to_entries[] | select(.value|type=="string") | select(.value|startswith("gAAAAA"))
       | "\(.key)\t\(.value|length) chars"' "$CFG"

# ② Fernet 明文长度档位（用来判断"长度没变"是否成立；len 单位为明文 UTF-8 字节）
python3 - <<'PY'
import math
def tok(n): return 4*math.ceil((1+8+16+16*math.ceil((n+1)/16)+32)/3)
for n in (16,17,32,33,100,101):
    print(f"plain {n}B -> token {tok(n)} chars")
PY

# ③ mtime 与日志对齐（判断这次 save 是"用户操作"还是"静默回写"）
stat -c 'mtime=%y size=%s' "$CFG"
grep -n '配置已保存' "$DATA_DIR"/logs/* 2>/dev/null | tail -3
```

---

## 9. 一句话总结

`crypto.js` 是 pickcode/RSA，与 config 无关；config 的 Fernet 加解密在 `store.js`，密钥由「数据目录路径 + 常量盐」确定性派生，**重启不换密钥、旧密文照常能解**。现场"4 个字段一起变"不是"token 刷新碰了 feishu/fnos"，而是**任何一次 config 保存都会把 4 个字段整组重加密**（随机 IV）；其中 `tokens` 内容真变了（`refresh_time`），另外三个是纯幂等重写——文件大小 3667→3667 正好证明没有双重加密。这不是 1.6.5 引入（1.2.x 起就这样），加密逻辑不用改；该改的是"token 写回不打日志"，以及"解密失败时保留密文会被再加密"这条不可逆的雷。
