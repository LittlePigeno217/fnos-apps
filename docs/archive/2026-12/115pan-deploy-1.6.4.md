# 115 网盘助手 1.6.4 部署单（性能修复 · 单文件投递）

> **本单只做一件事**：把 `server/server.js` 换成 1.6.4（侧车去重 + 失败负缓存），其余 15 个运行时文件**一个都不动**。
> 1.6.3 → 1.6.4 的净差异就是这一个文件：`+24 / −3` 行，3 个 hunk，全部在 `_runStrmMapping()` 的写循环与 `_copySidecarFile()`。
> 交付物：`generated/115pan-perf-fix.patch`（正向 `patch -p1` / 反向 `patch -R -p1`）、`generated/115pan-perf-fix.md`（等价性论证与耗时估算）、`generated/115pan-perf-selftest.cjs`（可重复自测）。
> **谁执行**：运维。写这份单的人没有连 NAS、没有部署、没有改线上任何文件。

---

## 0. 动手之前：有一个门禁会让"升版"白做（**必须先看**）

**事实（读代码得出，不是推测）**：应用内「检查功能更新」的判定**只比 sha256，不比版本号**——`hotfix.js:149-172` 的 `checkHotfix()`（判定在 `hotfix.js:170`） 是拿**远端**清单（GitHub raw `main`）里每个文件的 `sha256` 去比对**安装目录**里对应文件，`has_update = changed.length > 0`。清单里的 `version` 字段只用于展示，**不参与"要不要更新"的判断**。

推论，两条都要成立才安全：

1. **只要远端 `main` 上还是 1.6.3 的 `server.js`**，装完 1.6.4 之后 `checkHotfix` 仍会返回 `has_update: true, changed:[server/server.js]`。此时**任何一次点击「立即更新」都会把 1.6.3 的 `server.js` 拉回来覆盖补丁**——升版到 1.6.4 本身**不能**阻止这件事。
2. 真正让 `has_update` 变 `false` 的唯一条件：**远端 `main` 上的这两个路径同步成新内容**——
   - `apps/p115assistant/fnos/app/server/server.js` → sha256 `79773127e2dca28e50cb84430c7780f83b8ee8b6cc017bebd5c0eb1099e2a1ad`
   - `apps/p115assistant/runtime-manifest.json` → 里面该文件的 sha256/size 与上一条一致（本单已把工作区的清单改好，直接提交即可）

所以顺序必须是：**先发布（push 到 `main`）→ 再投递到 NAS**，或者「投递 + 发布」同一窗口内完成，**中间不要留一天**。

**缓冲事实（可以喘口气的地方）**：应用**没有**后台自动检查更新——`checkHotfix` 只由界面按钮 `#hotfixMiniBtn`/`hotfixMiniClick()` 触发（`main.js:93` 的 `check_hotfix` 是普通 API，无定时器、启动时不调用）。也就是说：不点就不会被覆盖；但**任何人点一次就中招**，包括"顺手点一下看看有没有更新"。

> 结论：不要把「不点按钮」当方案（那是你在上个回合明确否掉的"关检查式回避"）。要真正闭环，就得把远端清单一起更新。

---

## 1. 版本号：一共 4 个位置，本单只改了 2 个（另 2 个不改，理由在下面）

先给结论表，再给判断依据。

| # | 位置（仓库相对路径） | 当前 | 1.6.4 要改成 | 本单是否改 |
| --- | --- | --- | --- | --- |
| 1 | `VERSION` | `1.6.3` | `1.6.4` | **改 ✅**（功能版本单一事实源） |
| 2 | `runtime-manifest.json` → `"version"`（同时 `generated_at`） | `1.6.3` / `2026-12-02T16:10:15Z` | `1.6.4` / `2026-12-02T17:49:34Z` | **改 ✅**（远端清单的版本，`has_update` 之外的所有比对都以它为准） |
| 3 | `fnos/app/server/store.js:23` → `DEFAULT_CONFIG.version` | `1.6.3` | `1.6.4` | **不改 ⛔**（理由见 1.2） |
| 4 | `fnos/app/ui/index.html:734` → `<span class="ver" id="appVersion">v1.6.3</span>` | `v1.6.3` | `v1.6.4` | **不改 ⛔**（理由见 1.2；UI 冻结在 `216c221e…`） |

外加第 5 个位置，**不在仓库里、在 NAS 上**：

| # | 位置 | 值 | 谁写 |
| --- | --- | --- | --- |
| 5 | `<DATA_DIR>/patches/current.json` | `{"version":"1.6.4","applied_at":"<ISO>","files":["server/server.js"],"source":"manual-install"}` | **部署时手工写**（见 §5.3）。界面左下角的 `v1.6.4` 就是读这里 |

### 1.1 为什么 3、4 两个位置必须一起考虑

展示链路是：`getConfig()` → `function_version` = `patches/current.json.version`（存在时）→ 否则回退 `config.version`（`server.js:2407-2418`）→ 前端 `index.html:4881` 用 `d.function_version` 覆盖静态徽标。

所以界面上那个 `v1.6.4` **是数据驱动的**，由 §5.3 写的 `current.json` 决定，**不需要**改 `index.html` 的字面量——那个 `v1.6.3` 只在 JS 跑到第 4881 行之前闪一下。

### 1.2 不改 3、4 的两条硬理由（这也是"有风险，先说"的部分）

1. **改 `store.js` 或 `index.html` 会连带改清单哈希**，从而把"只投递一个文件"变成"投递三个文件"，并且**必须**同步更新 `runtime-manifest.json` 里 `server/store.js` / `www/index.html` 两条记录的 sha256+size。而 `www/index.html` 的哈希是 `216c221e…`——这是别的文档（`generated/115pan-config-copy-style.md`）用来证明"UI 未被夹带改动"的审计锚点。为了一个只闪一下的徽标去动它，收益为零、审计成本为正。
2. **`store.js` 的 `DEFAULT_CONFIG.version` 只影响"全新安装且 `current.json` 不存在"的场景**：`_functionVersion()` 的优先序是 `current.json` → `config.version`。现网既有 config（`version: "1.6.3"`）不会被这个默认值覆盖，写它等于改了一个本轮永远不会被读到的常量，却要付一个文件的哈希变更。

**如果主持人坚持"四处字面量必须一致"**，那就必须连带做三件事，缺一不可（这是 3 行源码 + 2 条清单记录的连锁改动，本单没有擅自做）：

```diff
--- a/fnos/app/server/store.js
+++ b/fnos/app/server/store.js
-  version: "1.6.3",
+  version: "1.6.4",
--- a/fnos/app/ui/index.html
+++ b/fnos/app/ui/index.html
-      <span class="ver" id="appVersion">v1.6.3</span>
+      <span class="ver" id="appVersion">v1.6.4</span>
```

连带：重新生成 `runtime-manifest.json` 里 `server/store.js`、`www/index.html` 两条（sha256 + size），投递清单从 1 个文件变成 3 个文件，回滚也要多回滚 2 个。UI 冻结锚点 `216c221e…` 随之作废，需要同步更新那份审计文档。

### 1.3 `patches/current.json` 的字段：**没有 `ui_sha256`，别去找了**

代码是唯一依据（`hotfix.js:232-237`）：热更成功后写的就是 `{ version, applied_at, files }` 三个字段。`server.js:2407-2418` 读它时也只取 `j.version`。全仓（含 `generated/`、`Nas/`、`archive/`）`grep -r ui_sha256` **零命中**。

所以"`ui_sha256` 保持 `216c221e…`"这件事在本单里**自动成立**：这个字段不存在，而 UI 文件本身本单不动，`runtime-manifest.json` 里 `www/index.html` 的那条记录**保持 `216c221e…` 原值未变**（已用脚本逐条核过，见 §1.4）。唯一记录 UI 哈希的地方是 `runtime-manifest.json`。

### 1.4 清单改动自查（"别顺手改了不该动的"）

清单 16 条，逐条用脚本对比工作树（`fnos/app/server/*` 与 `fnos/app/ui/*`）：

```
entries: 16   mismatch: []
```

即**改完之后 16 条全部与工作树逐字节一致**。以 1.6.3 清单为基线，**只有 `server/server.js` 一条**的 sha256/size 发生变化（`801d29f8…/261381` → `79773127…/263240`），另外 15 条（含 `www/index.html` = `216c221e…`）**一字未动**：

```
$ git diff --numstat -- apps/p115assistant/runtime-manifest.json
12  12   apps/p115assistant/runtime-manifest.json
```

12 行 = 5 个"1.6.3 遗留待更新条目"（client/main/store/www/server 各 2 行）中本次随版更新的记录 + `version` + `generated_at`。**注意**：这 12 行里包含的是 1.6.3 工作树本就未提交的 4 条（client.js / main.js / store.js / www/index.html）——它们相对 `HEAD`（1.6.1）有变化，但**相对 1.6.3 基线没有变化**。若走发版，这 4 条本来也必须一起带上（否则远端清单与 1.6.3 线上文件不符，会凭空制造 4 个 `changed`）。

---

## 2. 需要投递的文件清单

`APP_DIR=/vol1/@appcenter/p115assistant`、`DATA_DIR=/vol1/@appdata/p115assistant`（用 `ls -d /vol1/@appcenter/p115*` 确认）。

| # | NAS 目标路径（相对 `$APP_DIR`） | 绝对路径 | 期望 sha256 | 期望 size | 期望权限/属主 |
| --- | --- | --- | --- | --- | --- |
| 1 | `server/server.js` | `/vol1/@appcenter/p115assistant/server/server.js` | `79773127e2dca28e50cb84430c7780f83b8ee8b6cc017bebd5c0eb1099e2a1ad` | `263240` | `root:root` `744`（脚本；与热更自身一致） |

**就这一个文件。** 其余 15 个运行时文件保持 1.6.3 不动，投递后要用 `checksums.txt` 验证它们**没被碰过**（见 §4.2）。

另需**写入**（不是拷贝，是新建/覆盖一个 JSON，见 §5.3）：

| # | NAS 目标路径 | 内容 |
| --- | --- | --- |
| 2 | `<DATA_DIR>/patches/current.json` | `{"version":"1.6.4","applied_at":"<ISO8601 Z>","files":["server/server.js"],"source":"manual-install"}` |

---

## 3. 投递前：三段前置校验（任一不过就停）

```bash
APP_DIR=/vol1/@appcenter/p115assistant
DATA_DIR=/vol1/@appdata/p115assistant
CK=/path/to/115pan-1.6.4-checksums.txt      # 随本单一起拷到 NAS

# 3.1 现状就是 1.6.3（server.js 必须是旧哈希，否则说明基线不对，别继续）
sha256sum "$APP_DIR/server/server.js" | tee /tmp/pre-server.sha256
#   期望：801d29f8127fe90aa346ed11561f9b39276f7ebfd03f2e3ef8eeb42f0ef35cd4
stat -c '%s %U:%G %a' "$APP_DIR/server/server.js"
#   期望：261381 root:root 744

# 3.2 其余 15 个文件必须与 1.6.4 清单一致（本单不改它们，所以现在就该一致）
cd "$APP_DIR" && sha256sum -c "$CK" 2>&1 | grep -v '^server/server.js' | grep -v ': OK$'
#   期望：无输出（只有 server/server.js 那条会 FAILED，已过滤）

# 3.3 现场空闲：没有正在跑的同步/上传（避免拿写阶段中途的状态当基线）
#   见执行卡 §0 的 get/idle 助手；或界面确认「同步队列 0、上传队列空闲」
```

> 若 3.1 的 `server.js` 不是 `801d29f8…`：说明线上已经不是 1.6.3（有人动过/被别的补丁覆盖），**停下来对齐基线**，不要硬投。

---

## 4. 投递与校验

### 4.1 备份（先备份，后覆盖）

命名沿用现有规范：`<DATA_DIR>/patches/backup/manual-<YYYYmmdd-HHMMSS>/`，内部镜像安装目录结构、**只放本次被替换的文件**。

```bash
TS=$(date +%Y%m%d-%H%M%S)
BAK="$DATA_DIR/patches/backup/manual-$TS"
mkdir -p "$BAK/server"
cp -a "$APP_DIR/server/server.js"        "$BAK/server/server.js"
cp -a "$DATA_DIR/patches/current.json"   "$BAK/current.json" 2>/dev/null || echo "current.json 不存在（首次投递，正常）"
sha256sum "$BAK/server/server.js" | tee "$BAK/SOURCE.sha256"      # 期望 801d29f8…
echo "$BAK" | tee /tmp/115-bak-dir.txt
```

### 4.2 落位 + sha256 三段校验

```bash
# ① 落位
cp -a /path/to/server.js "$APP_DIR/server/server.js"
chown root:root "$APP_DIR/server/server.js"
chmod 744       "$APP_DIR/server/server.js"
node --check    "$APP_DIR/server/server.js" && echo "SYNTAX-OK"    # NAS 上有 node（install_dep_apps=nodejs_v24）

# ② 段校验（1）——单文件身份
sha256sum "$APP_DIR/server/server.js"
#   期望：79773127e2dca28e50cb84430c7780f83b8ee8b6cc017bebd5c0eb1099e2a1ad
stat -c 'size=%s owner=%U:%G mode=%a' "$APP_DIR/server/server.js"
#   期望：size=263240 owner=root:root mode=744

# ③ 段校验（2）——全清单一致性（16 条全 OK，证明没夹带别的改动）
cd "$APP_DIR" && sha256sum -c /path/to/115pan-1.6.4-checksums.txt
#   期望：16 行全 OK，0 FAILED

# ④ 段校验（3）——工作树静止（重启后再做一次，见 §6.2）
```

### 4.3 重启

```bash
# fnOS 用 cmd/main 管进程：进程退出不会被自动拉起，禁止 kill -9
/usr/local/bin/appcenter-cli stop  p115assistant; sleep 2
/usr/local/bin/appcenter-cli start p115assistant
sleep 5
/usr/local/bin/appcenter-cli status p115assistant 2>/dev/null || pgrep -af 'p115assistant.*main.js' | head
```

> 这是 `hotfix.js:260-268` 里真机验证过的同一条路径（`appcenter-cli` 无 `restart`，必须 `stop; sleep 2; start`）。
> **必须重启**：node 已经把旧 `server.js` load 进内存，覆盖文件不会让 `require` 缓存失效——不重启等于没投递。

---

## 5. 重启后：必须立刻做的三件事

### 5.1 只读存档 config（**唯一可点对点比对的依据**）

背景：token 刷新会**静默回写** `config`，且**不写日志**。所以"投递后有没有被无关写入篡改"只能靠这份静态存档比对。

```bash
mkdir -p "$BAK/after"
cp -a "$DATA_DIR/p115assistant_config.json" "$BAK/after/p115assistant_config.json"
sha256sum "$DATA_DIR/p115assistant_config.json" | tee "$BAK/after/p115assistant_config.sha256"
stat -c 'size=%s mtime=%y' "$DATA_DIR/p115assistant_config.json" | tee -a "$BAK/after/p115assistant_config.sha256"
```

要点：**用 `cp`（只读拷贝）**，不要 `jq … > file`、不要 `sed -i`，不要在这个目录里做任何写操作。

### 5.2 确认进程真的换了代码

```bash
# 功能版本徽标/接口：应返回 1.6.4（读的是 current.json，§5.3 写完再看）
# 直接证据：跑一轮同步，看日志里有没有新行为（侧车不再逐媒体重复 stat）
grep -c 'STRM 同步开始' "$DATA_DIR/logs/"* 2>/dev/null || echo "日志路径以现场为准"
```

### 5.3 写 `patches/current.json`（顺序：**先重启 → 再写**，避免被进程内缓存读到半截）

```bash
mkdir -p "$DATA_DIR/patches"
cat > "$DATA_DIR/patches/current.json" <<EOF
{
  "version": "1.6.4",
  "applied_at": "$(date -u +%Y-%m-%dT%H:%M:%SZ)",
  "files": ["server/server.js"],
  "source": "manual-install"
}
EOF
cat "$DATA_DIR/patches/current.json"
```

字段口径（与热更自身一致）：`files` 只写**本次实际替换的**相对路径；`source` 是手工投递的附加标记（热更自身不写这个字段，写了也无害，属于既有约定，见 `generated/115pan-deploy-prep.md` §7.2）。**没有 sha256 字段**——校验和只存在于 `runtime-manifest.json`。

写完刷新界面，左下角应显示 `v1.6.4`。

---

## 6. 回滚

### 6.1 什么时候回滚（判红条件，任一条成立就停）

- `scrapes_errors` 比 1.6.3 基线**上升**；
- `errors` 上升（基线见 §7.4）；
- `Strm/` 下**侧车文件数减少**（封面/简介/字幕少了）；
- 完整同步耗时**变长**；
- 日志出现 `[STRM] 写入失败` 或进程反复重启。

### 6.2 回滚步骤（两条路，任选，都必须重启）

```bash
# 路径 A：用 §4.1 的备份（最快，推荐）
BAK=$(cat /tmp/115-bak-dir.txt)
cp -a "$BAK/server/server.js" "$APP_DIR/server/server.js"
chown root:root "$APP_DIR/server/server.js"; chmod 744 "$APP_DIR/server/server.js"
sha256sum "$APP_DIR/server/server.js"      # 期望回到 801d29f8…（= 1.6.3）

# 路径 B：反向打补丁（在仓库工作树里做，用于再造一份 1.6.3 文件）
APPSRC=/path/to/fnos-apps/apps/p115assistant        # 仓库里的应用目录
cd "$APPSRC"
patch -R -p1 < /path/to/115pan-perf-fix.patch
node --check fnos/app/server/server.js && sha256sum fnos/app/server/server.js   # 801d29f8…

# 两种路都必须：还原 current.json 的版本号，否则徽标继续显示 1.6.4（与实际不符）
cat > "$DATA_DIR/patches/current.json" <<EOF
{ "version": "1.6.3", "applied_at": "$(date -u +%Y-%m-%dT%H:%M:%SZ)", "files": ["server/server.js"], "source": "manual-rollback" }
EOF

# 重启（同样必须）
/usr/local/bin/appcenter-cli stop p115assistant; sleep 2
/usr/local/bin/appcenter-cli start p115assistant
```

### 6.3 **回滚后还要处理远端清单**

回滚到 1.6.3 后，如果远端 `main` 已经被发布成 1.6.4，那么 `checkHotfix` 又会认为 `has_update: true`（安装目录 1.6.3 ≠ 远端 1.6.4），**点「立即更新」会把 1.6.4 又拉回来**。所以：**远端清单与线上实际版本必须配套**——回滚时把远端 `main` 的 `runtime-manifest.json`/`server.js` 一起退回 1.6.3（或至少在清单里把 `version` 与两个文件哈希退回），否则回滚是一次性的。

---

## 7. 性能修复的验证信号（照着看，别凭感觉）

### 7.1 一句话对照

| 指标 | 1.6.3 实测 | 1.6.4 期望 |
| --- | --- | --- |
| 完整同步耗时 | **78 分钟**（范围 51–84） | 稳态 **6–9 分钟**（`generated/115pan-perf-fix.md` §4 的模型；见 §7.3 的前提） |
| `scrapes_skipped`（每轮） | **≈ 79,811** | **接近 0**（降幅 ≈ 同目录媒体数） |
| `scrapes`（每轮） | 392（16 分钟窗口） | **与改前持平**（该下的还下一次） |
| `scrapes_errors` | — | **不上升**；同一坏侧车每轮只出现一次 |
| `errors` | **1**（`06:50:22` 那条旧取链失败） | **仍是 1**（本补丁不碰写循环计数） |

读数（`get`/`post` 助手见执行卡 §0；`SOCK=/vol1/@appdata/p115assistant/app.sock`）：

```bash
get strm_job | jq '.data.job | {state,added,updated,removed,skipped,errors,
                                scrapes,scrapes_skipped,scrapes_errors,
                                subtitles,subtitles_skipped,subtitles_errors}'
```

### 7.2 `scrapes_skipped` 是主判据，但要会读

- **改前的 79,811 不是"79,811 个侧车"，是"侧车被反复确认的次数"**：同一个目录里 200 个媒体文件 × 40 个侧车 = 8,000 次，其中 7,960 次是纯重复。
- 改后这个数应该塌到"每个侧车一次"的量级。**塌下来 = 生效**。
- 若它**没有下降**：说明这次同步走的是另一条路径（例如 `strm_copy_sidecar` 关闭 → 整个侧车块不执行），或补丁没生效（回去核 §4.2 的 sha256）。

### 7.3 耗时判据有个前提，别搞错（重要）

耗时 = `T_scan(≈3min，固定) + T_write + T_cleanup(≈1min) + M × 1.2s`，其中 **`M` = 本轮真正需要下载的侧车数**，`1.2s/个` 是 `download_link` **1 QPS** 的硬地板（本补丁不动 QPS）。

- **稳态轮**（侧车本地都在，`M`≈0）→ 6–9 分钟；
- **首轮回填**（`M` 几百到上千）→ `6–9 分钟 + M×1.2s`，**到不了 10 分钟，且任何算法都到不了**；
- 所以请按这个顺序看：**先看 `scrapes_skipped` 塌没塌（算法生效），再看 `scrapes` 是多少（`M`），最后才看时钟。**

`scrapes` 的读法（写死在这里，别猜）：

| 现象 | 结论 | 动作 |
| --- | --- | --- |
| 每轮都是几百以上、且**不下降** | 侧车**落地逻辑**有缺陷（下不下来 / 尺寸校验不通过 / 每轮重下），**不是**性能问题 | 单独开单查 `downloadFile` 的 `expectedSize` 校验与 115 返回大小；**不要**去抬 QPS |
| 首轮几百，之后接近 0 | **一次性回填**，正常 | 无需动作，记一笔"首轮多花 M×1.2s" |

### 7.4 `errors` 基线：必须是 1，不能被负缓存吃掉

- `errors`（写循环失败数）与 `scrapes_errors`（侧车失败数）是**两个计数器**，本补丁只影响后者：
  - `errors`：不碰、不改口径 → **基线仍是 1**（`06:50:22` 那条旧取链失败）。若变成 0 或 >1，说明别的东西变了，停。
  - `scrapes_errors`：负缓存让"同一个侧车在同一轮里只失败一次"（改前是"失败一次 × 同目录媒体数"）。因此这个数**下降是预期**，但它下降的是**重复计数**，不是漏记。
- 反过来看日志：改前一个坏侧车会在同一轮里刷出几百行 `[STRM] 刮削下载失败 xxx.jpg`；改后同一轮**只出现一次**。这条日志是负缓存生效最直接的肉眼证据。

### 7.5 落盘抽验（"和 1.6.3 逐字节一致"的现场复核）

改动前后各做一次，比 `diff` 必须为空（只允许"新增"不允许"消失/变化"）：

```bash
STRM_OUT=/vol1/1000/媒体库/Strm          # 以现场映射输出目录为准
snap() {
  cd "$STRM_OUT" || return 1
  find . -type f \( -name '*.jpg' -o -name '*.png' -o -name '*.webp' -o -name '*.nfo' \
                -o -name '*.srt' -o -name '*.ass' -o -name '*.ssa' -o -name '*.sup' -o -name '*.vtt' \) \
    -print0 | sort -z | xargs -0 -r sha256sum
}
snap > /tmp/sidecars-before.txt        # 投递前跑一次
# ……投递 + 重启 + 跑一轮完整同步……
snap > /tmp/sidecars-after.txt
diff /tmp/sidecars-before.txt /tmp/sidecars-after.txt | grep '^<' && echo "❌ 有文件消失或内容变化 → 回滚" || echo "✅ 无消失/无变化（新增行是补下载的新侧车，正常）"
```

只想抽验三个目录也行（`diff` 口径同上），但**必须抽验**——这是"语义不变"唯一的一手证据，别只看计数器。

---

## 8. 关于那条测试失败：`delete-intent` 的 `T6 _processTombstone`

跑 `node --test tests/delete-intent.test.js` 会看到 **18 pass / 1 fail**，失败项是：

```
T6 _processTombstone：先写台账再清墓碑/账本；台账写失败则全部保留
Expected values to be strictly equal: 'guard_blocked' vs 'deleted'
```

**这是已知存量失败，不是本次引入的。** 证据：把 `server.js` 换回 1.6.3 原件（`801d29f8…/261381`）跑同一用例，结果**同样是 18 pass / 1 fail**。根因在 1.6.3 新增的输出根守卫（`_rootIdentities` / 根目录身份基线）——测试夹具里没有建立根身份，守卫按设计把动作降级成 `guard_blocked`。本补丁只碰侧车（`_runStrmMapping` 写循环 + `_copySidecarFile`），与墓碑/守卫无交集。

**看到这条红不要停手**，但请把这条（含"1.6.3 原件同样 18/1"这句）抄进部署记录，避免下一个人重复调查。

其余 6 个套件全绿：`config-whitelist 5/0`、`d13-e1-e2 10/0`、`resolve-failure-visibility 6/0`、`shadow-integration 5/0`、`shadow-unit 19/0`、`state-machine 9/0`。

---

## 9. 部署记录（照抄填）

| 项 | 值 |
| --- | --- |
| 投递时间（本地/UTC） | |
| 投递前 `server.js` sha256 | `801d29f8…`（应然） / 实测： |
| 投递后 `server.js` sha256 | `79773127…`（应然） / 实测： |
| `sha256sum -c checksums.txt` | 16/16 OK？ |
| 备份目录 | `<DATA_DIR>/patches/backup/manual-…` |
| config 存档 sha256 | |
| `current.json` 写入后徽标 | `v1.6.4`？ |
| 远端 `main` 是否已同步发布 | 是 / 否（**否 = 还没闭环，别点「立即更新」**） |
| 首轮同步：耗时 / `scrapes` / `scrapes_skipped` / `scrapes_errors` / `errors` | |
| 稳态轮同步：耗时 / 同上 | |
| 落盘抽验 `diff` | 空 / 有新增 N 条 |
| 回滚？ | 否 / 是（原因：） |
