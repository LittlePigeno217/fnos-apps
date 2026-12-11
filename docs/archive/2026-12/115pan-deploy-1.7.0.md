# 115 网盘助手 1.7.0 部署单（UI 换色 · A 档 · 只动颜色不动结构）

> **只改一个文件**：`fnos/app/ui/index.html`（21 hunk `+90/−71`（含"接线修正"））。`server/*` 与 `main.js` **一行没动**。
> **这版只换颜色**：布局（侧栏 216px、圆角 12/8、间距 `--pad-x:16px`、三个响应式断点）**一处没碰**，有测试 U5 锁着。
> 交付物：`generated/115pan-fix-1.7.0.patch`（正/反向已验证）、`generated/115pan-1.7.0-checksums.txt`、`tests/ui-tokens.test.js`（5 条）。

---

## 0. 这版做了什么

| # | 改点 |
| --- | --- |
| 1 | **归并**：`:root` 之外 29 处硬编码色值 → 收进 **12 个新令牌**（值 = 原值，渲染不变） |
| 2 | **换值**：`:root` 令牌换成 Momo/AntD 色系；**文字/填充双轨**（填充用 Momo 原值，文字用深阶） |
| 3 | **还两处历史欠账**：占位符对比度 2.55 → **4.54**；页底次要文字 4.43 → **6.26** |
| 4 | 保持 7 个"身份色"硬编码不动：品牌角标 `#E8451C`、日志三圆点、三个历史类型标签 |

**双轨清单（关键）**：

| 语义 | 填充/图标（Momo 原值） | 文字（深阶，≥4.5） |
| --- | --- | --- |
| 主色 | `--accent #1677FF`、`--accent-strong #4096FF` | `--accent-text #0958D9`（6.16） |
| 成功 | `--ok #52C41A` | `--ok-text #237804`（5.59） |
| 警告 | `--warn #D48806` | `--warn-text #8C5A00`（5.87） |
| 危险/错误 | `--danger #FF4D4F` | `--err #CF1322`（5.57） |
| 主按钮·默认 | 底 `--accent-deep #0958D9`（白字 **6.16**） | — |
| 主按钮·hover | 底 `--accent-strong #1268E8`（白字 **5.03**） | 比默认亮一档、但仍合规 |
| 主按钮·active | 底 `--accent-active #0847B0`（白字 **8.27**） | 比默认深一档，方向正确 |

---

## 1. 文件清单与门禁

| # | 相对路径 | 期望 sha256 | 期望 size |
| --- | --- | --- | --- |
| 1 | `www/index.html` | `35f509920c8bc11c3ceaacbf2904a385b9265ee0755c96f667baa92d368eced5` | `218910` |

**门禁（1.6.15 的 UI 锚点）**：

| 文件 | 1.6.15 期望值 |
| --- | --- |
| `www/index.html` | `216c221e5663a296b77fac54a89fd48c18318501e3f4f4458ebd1f97b53658a0` / `216919` |
| `server/server.js`（不应变） | `52c0418052f05285036c6710f1ed8ca54a6989a56d1880ae1c96fcf4b4ab68a3` / `318850` |
| `server/limiter.js`（不应变） | `7518c4d49c72b195227c04f3dabd2e4eec216fc5b3d4e1aaf0bd38d17c91aff6` / `6943` |

> ⚠️ **本版 `UI 是否应改动：是`** —— 这是第一版"故意改 UI"的部署。所以**不要**再用"`index.html` 必须还是 `216c221e`"这条检查，改用 §5 的新锚点。

### 1.1 助手

```bash
SOCK=/vol1/@appcenter/p115assistant/app.sock
APP_DIR=/vol1/@appcenter/p115assistant
DATA_DIR=/vol1/@appdata/p115assistant
EVID=/vol1/p115-test-evidence/deploy-1.7.0
mkdir -p "$EVID"
post(){ local a="$1"; local b="${2:-}"; if [ -z "$b" ]; then b='{}'; fi
  curl -s -X POST --unix-socket "$SOCK" "http://localhost/api/$a" \
       -H 'Content-Type: application/json' -H 'X-Trim-Userid: ops-cli' --data-raw "$b"; }
get(){ curl -s --unix-socket "$SOCK" "http://localhost/api/$1" -H 'X-Trim-Userid: ops-cli'; }
```

---

## 2. 前置校验

```bash
CK=/path/to/115pan-1.7.0-checksums.txt

sha256sum "$APP_DIR/www/index.html" "$APP_DIR/server/server.js" "$APP_DIR/server/limiter.js" | tee "$EVID/pre-sha.txt"
#   期望：216c221e… / 216919、52c04180… / 318850、7518c4d4… / 6943

cd "$APP_DIR" && sha256sum -c "$CK" 2>&1 | grep -vE '^www/index\.html' | grep -v ': OK$'
#   期望：无输出（其余 15 个文件都不动）

get strm_job | jq -c '.data.job | {state}'        # 期望：空闲
```

---

## 3. 备份 + 投递 + 校验

```bash
TS=$(date +%Y%m%d-%H%M%S); BAK="$DATA_DIR/patches/backup/manual-170-$TS"; mkdir -p "$BAK/www"
cp -a "$APP_DIR/www/index.html" "$BAK/www/index.html"
cp -a "$DATA_DIR/patches/current.json" "$BAK/current.json" 2>/dev/null || echo "current.json 缺失（正常）"
sha256sum "$BAK/www/index.html" | tee "$BAK/SOURCE.sha256"
echo "$BAK" | tee /tmp/115-bak-170.txt

cp -a /path/to/index.html "$APP_DIR/www/index.html"
chown root:root "$APP_DIR/www/index.html"
chmod 744 "$APP_DIR/www/index.html"

sha256sum "$APP_DIR/www/index.html"          # 期望 35f50992… / 218910
cd "$APP_DIR" && sha256sum -c "$CK" 2>&1 | grep -c ': OK$'    # 期望 16
```

> 静态页面不需要 `node --check`；但可以快速自检一下有没有把 HTML 写坏：
> `grep -c '<style' "$APP_DIR/www/index.html"` 期望 `1`，`grep -c '</html>' ...` 期望 `1`。

---

## 4. 重启（只为清缓存；HTML 也可以不重启，但统一走一遍）

```bash
docker run --rm --entrypoint sh \
  -v /run/trim_app_cgi:/run/trim_app_cgi \
  -v /run/com.trim.app.center.sock:/run/com.trim.app.center.sock \
  -v /run/com.trim.app.center.web.sock:/run/com.trim.app.center.web.sock \
  -v /usr/trim/bin:/usr/trim/bin:ro -v /etc/trim:/etc/trim:ro \
  postgres:18.6 -c '/usr/trim/bin/appcenter-cli stop p115assistant; sleep 2; /usr/trim/bin/appcenter-cli start p115assistant'

sleep 60
sha256sum "$APP_DIR/www/index.html"      # 期望仍是 35f50992…

cat > "$DATA_DIR/patches/current.json" <<EOF
{ "version": "1.7.0", "applied_at": "$(date -u +%Y-%m-%dT%H:%M:%SZ)", "files": ["www/index.html"], "source": "manual-install" }
EOF

get get_config | jq -r '.data.function_version'    # 1.7.0
```

---

## 5. 验收（4 步，前两步不用浏览器）

### 5.1 归并完整性（⚠️ 这一步不过就回滚）

```bash
# :root 之外应当只剩 7 个身份色；出现别的 hex 就说明有漏归并的地方
python3 - "$APP_DIR/www/index.html" <<'PY'
import re,sys
lines=open(sys.argv[1],encoding='utf-8').read().split('\n')
st=next(i for i,l in enumerate(lines) if '<style' in l)
en=next(i for i,l in enumerate(lines) if '</style>' in l)
start=next(i for i,l in enumerate(lines[st:en],st) if ':root' in l)
depth=0; end=start
for i in range(start,en):
    depth+=lines[i].count('{')-lines[i].count('}')
    if depth<=0: end=i; break
found=[(i+1,h.lower()) for i in range(st,en) if not(start<=i<=end) for h in re.findall(r'#[0-9a-fA-F]{3,8}\b',lines[i])]
identity={'#e8451c','#e5544a','#ddae45','#4ca968','#7a5af8','#b25c1b','#7a8794'}
strays=[x for x in found if x[1] not in identity]
print(':root 行区间', start+1, '-', end+1)
print('身份色', len([x for x in found if x[1] in identity]), '处；未归并', len(strays), '处', strays)
raise SystemExit(1 if strays else 0)
PY
# 期望：身份色 7 处；未归并 0 处；退出码 0
```

### 5.2 对比度复算（**按实际用色算**，23 处全部 ≥4.5）

> 1.7.0 首版的教训：之前是"按令牌值算"（令牌本身合规），但代码里**该用深色的地方用了浅色**（链接用 `--accent-strong`、主按钮默认用 `--accent`）。
> 现在改成**把令牌代进真实规则**再算，并且**半透明底先混合再算**（如 `--accent-soft` 叠在侧栏/卡片上）。

| 处 | 实际组合 | 比值 |
| --- | --- | --- |
| 链接 / 卡片 | `#0958D9` on `#FFFFFF` | **6.16** ✅ |
| 链接 / 页底 | `#0958D9` on `#F2F2F2` | **5.50** ✅ |
| 主按钮·默认（白字） | `#FFFFFF` on `#0958D9` | **6.16** ✅ |
| 主按钮·hover（白字） | `#FFFFFF` on `#1268E8` | **5.03** ✅ |
| 主按钮·active（白字） | `#FFFFFF` on `#0847B0` | **8.27** ✅ |
| 导航选中·文字（accent-soft 叠侧栏） | `#0958D9` on `#DCE6F3` | **4.89** ✅ |
| 导航选中·图标（同上） | `#0958D9` on `#DCE6F3` | **4.89** ✅ |
| 账户头像字（accent-soft 叠卡片） | `#0958D9` on `#E8F1FF` | **5.41** ✅ |
| 子标签选中（同上） | `#0958D9` on `#E8F1FF` | **5.41** ✅ |
| 二维码方式选中（同上） | `#0958D9` on `#E8F1FF` | **5.41** ✅ |
| 概览图标（同上） | `#0958D9` on `#E8F1FF` | **5.41** ✅ |
| 行内状态 ok（ok-glow 叠卡片） | `#237804` on `#EAF8E4` | **5.07** ✅ |
| 行内状态 err（danger 10% 叠卡片） | `#CF1322` on `#FFEDED` | **4.93** ✅ |
| 日志提示符 / 面板底 | `#0958D9` on `#FAFAFA` | **5.90** ✅ |
| 占位符 / 卡片 | `#767676` on `#FFFFFF` | **4.54** ✅（原 2.55） |
| 错误文字 / 卡片 | `#CF1322` on `#FFFFFF` | **5.57** ✅ |
| 警告文字 / 卡片 | `#8C5A00` on `#FFFFFF` | **5.87** ✅ |
| 成功文字 / 卡片 | `#237804` on `#FFFFFF` | **5.59** ✅ |
| 次要文字 / 页底 | `#595959` on `#F2F2F2` | **6.26** ✅（原 4.43） |
| 正文 / 页底 | `#1F1F1F` on `#F2F2F2` | **14.72** ✅ |
| 日志时间戳 / 面板底 | `#595959` on `#FAFAFA` | **6.71** ✅ |
| 日志错误级 / 面板底 | `#CF1322` on `#FAFAFA` | **5.34** ✅ |
| 日志警告级 / 面板底 | `#8C5A00` on `#FAFAFA` | **5.62** ✅ |

### 5.3 浏览器里看一眼（并排比对）

```bash
# 本地直接起静态服务（接口会 404，页面显示空数据，但配色/组件都在）
cd /path/to/fnos/app/ui && python3 -m http.server 8080
```

打开 `http://127.0.0.1:8080/index.html`，与 Momo 截图（`docs/screenshots/overview-light.png`）并排看四点：
1. 页面底是不是 `#F2F2F2` 那种"浅灰而不是冷白"；
2. **侧栏与页面同色**（靠 1px 描边分隔）——这是本次观感变化最大的一处；
3. 主按钮/链接是 AntD 蓝，但**链接文字比按钮略深**（双轨的正常表现）；
4. 日志面板底色变 `#FAFAFA`，分级色更接近 AntD。

### 5.4 功能回归（5 分钟）

6 个标签页各点一遍 → 上传队列能出队 → 日志能滚动 → 二维码弹窗能开 → 设置能保存。

---

## 6. 回滚

**判红**：5.1 出现未归并的 hex；5.2 有任一 <4.5；页面白屏/样式错乱（`<style>` 块被写坏）。

```bash
BAK=$(cat /tmp/115-bak-170.txt)
docker run --rm --entrypoint /usr/trim/bin/appcenter-cli \
  -v /run/trim_app_cgi:/run/trim_app_cgi -v /run/com.trim.app.center.sock:/run/com.trim.app.center.sock \
  -v /run/com.trim.app.center.web.sock:/run/com.trim.app.center.web.sock \
  -v /usr/trim/bin:/usr/trim/bin:ro -v /etc/trim:/etc/trim:ro \
  postgres:18.6 stop p115assistant
cp -a "$BAK/www/index.html" "$APP_DIR/www/index.html"
chown root:root "$APP_DIR/www/index.html"; chmod 744 "$APP_DIR/www/index.html"
sha256sum "$APP_DIR/www/index.html"      # 回到 216c221e… / 216919
docker run --rm --entrypoint sh \
  -v /run/trim_app_cgi:/run/trim_app_cgi -v /run/com.trim.app.center.sock:/run/com.trim.app.center.sock \
  -v /run/com.trim.app.center.web.sock:/run/com.trim.app.center.web.sock \
  -v /usr/trim/bin:/usr/trim/bin:ro -v /etc/trim:/etc/trim:ro \
  postgres:18.6 -c '/usr/trim/bin/appcenter-cli start p115assistant'
```

---

## 7. 测试结果（本地已跑）

```
node --test tests/ui-tokens.test.js           6 pass / 0 fail
  U1 归并完成：:root 之外只剩 7 个身份色（其余全走令牌）
  U2 归并等价：12 个新令牌的"第 1 步值" == 被替换的原字面量；#2E6BE6/#157F4C 两处重复硬编码已改 var()
  U3 令牌完整性：60+ 个 var(--x) 全部有定义
  U4 **按实际用色**算对比度：23 处（含半透明叠层）全部达标；**每处还校验"该规则真的用了那个令牌"**（接线错了就报"接线不对"）
  U5 布局未动：216px 侧栏 / --radius 12/8 / --pad-x 16 / 三个断点 / sticky 侧栏 全部原样
  U6 **填充令牌不得用于 color**（--accent/--accent-strong/--ok/--warn/--danger 只能出现在 background/border/accent-color）

【变异验证】把 `a { color: var(--accent-text) }` 改回 `--accent-strong` 后重跑：U4 与 U6 **同时失败**；还原后 6/0。
            这就是首版漏检的那类问题，现在两头都有网。

全量回归（16 套件）：cleanup-guard 14/0、config-whitelist 5/0、d13 10/0、delete-intent 18/1（存量 T6）、
fix-1611 8/0、fix-1612 10/0、fixed-scrape-cleanup 10/0、p0-cid-cache 11/0、resolve-failure 6/0、
shadow-integration 5/0、shadow-unit 19/0、sidecar-cleanup 12/0、state-machine 9/0、
timing-1613 12/0、ui-tokens 6/0、watcher-inode 7/0
```

**结构未改的证据**（本地跑过）：把两个版本的"颜色表达式"（hex / rgb(a) / var(--x)）统一替换成占位符再 diff，16 处差异**全部**是 `C → V`（字面量变令牌），**没有一处**是 `grid/display/padding/margin/width/font-size/border-radius/@media` 之类的结构差异。

---

## 8. 审计锚点（本版起换新规则）

| 项 | 旧规则 | 新规则 |
| --- | --- | --- |
| 当前锚点 | `216c221e…`（1.0.x–1.6.15） | **`35f50992…`（1.7.0 起）** |
| 验证方式 | "`index.html` 必须还是 216c221e" | **"等于本版部署单声明的锚点"**，每版明确写 `UI 是否应改动：是/否` |
| 只改后端的版本 | 靠锚点不变 | **加一条更硬的**：`grep -c '^+++ .*ui/index.html' generated/115pan-fix-*.patch` 期望 **0** |
| 改 UI 的版本（如本版） | — | 上面那条检查**跳过**，改用 §5.1/§5.2 的归并与对比度检查 |

`runtime-manifest.json` 里 `www/index.html` 的哈希已更新为 `35f50992…`，`sha256sum -c` 会自动核对。

---

## 9. 明确没做的（按你要求）

| 项 | 状态 |
| --- | --- |
| 侧栏 216 → 200px | ❌ 没动 |
| 内容区 `max-width: 1480px` | ❌ 没动 |
| 按钮圆角 8 → 6px | ❌ 没动 |
| 字号阶梯收敛（10 档 → 4 档） | ❌ 没动 |
| 暗色主题 | ❌ 没做（Momo 有两套，我们加需要第二套令牌 + 跟随宿主，另排一版） |
| 顶栏"同步状态条"（正在扫 X/745） | 📝 已记进待办：**那是功能增强，不混进配色** |

---

## 10. 部署记录

| 项 | 值 |
| --- | --- |
| 投递时间 | |
| 投递前 sha256（index.html） | 实测： |
| 投递后 sha256 | 应然 `35f50992…` / `218910` / 实测： |
| `sha256sum -c` 16/16 | |
| 5.1 归并检查（身份色 7 / 未归并 0） | |
| 5.2 对比度 11 组全过 | |
| 5.3 浏览器观感（四点） | |
| 5.4 功能回归 | |
| 新锚点已登记 `35f50992…` | |
| 回滚？ | 否 / 是（原因：） |
