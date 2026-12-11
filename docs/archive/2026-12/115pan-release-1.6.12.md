# 1.6.12 推送清单（给用户照着推）

> **先说一个必须纠正的事实**：远端 `main` 上现在是 **1.5.0**，不是 1.6.3。
> 证据（都是刚从 GitHub 拉的，不是记忆）：
> - `apps/p115assistant/runtime-manifest.json` 里 `"version": "1.5.0"`，`generated_at: 2026-11-30T19:19:00Z`
> - 那份清单只有 **14 个文件**，**没有** `server/intent-ledger.js` 和 `server/shadow.js`
> - `apps/p115assistant/VERSION` 内容是 `1.5.0`
> - 本地 `origin/main` 引用也停在 `66b75e8 …1.5.0`，本地 HEAD 是 `a088059 …1.6.1`
>
> 也就是说：**1.6.0 / 1.6.1 提交了没推**，1.6.2–1.6.12 连提交都没有（都在工作区）。
> 这不影响下面的清单（清单是按"远端真实内容 vs 本地"逐文件比出来的），但你要知道**这次推的跨度是 1.5.0 → 1.6.12**。

---

## 1. 要推的文件：9 个

| # | 文件（仓库路径） | 远端现在 | 本地（要推的） | 说明 |
| --- | --- | --- | --- | --- |
| 1 | `apps/p115assistant/fnos/app/server/server.js` | 191555 / `19bb1636…` | **308443** / `be76d4fd49c5ec6722e82cbf84322e373ddd6fefdbeeba9449fe90d15bd75435` | 1.6.4–1.6.12 主体 |
| 2 | `apps/p115assistant/fnos/app/server/store.js` | 15494 / `30b69d47…` | **18777** / `3374b62f5ace4965ba65ff9b60a01e3f53fe9c1c6d39379166466d6d91f97cfe` | #16 解密不再双重加密 |
| 3 | `apps/p115assistant/fnos/app/server/intent-ledger.js` | **远端没有** | **12747** / `ffed35659e9e6809f9f1fb9d22cdb7141d658659b900e8c732dbbb97f8d800ab` | 新增（1.6.0 台账 + 1.6.12 透传） |
| 4 | `apps/p115assistant/fnos/app/server/shadow.js` | **远端没有** | **24619** / `d6c8de16518a5e0de1e85a49a747a9030b4b969e402e4be52e10186df83a0c0c` | 新增（1.6.0 影子账本） |
| 5 | `apps/p115assistant/fnos/app/server/main.js` | 34013 / `011e0ffd…` | **33344** / `e382de94010bed46a47c02a039add90bddce4c2306d5ed3c6b2538a9acc2dd39` | 路由表（含 1.6.8 的 `strm_cleanup_force`） |
| 6 | `apps/p115assistant/fnos/app/server/client.js` | 90144 / `2a9a2936…` | **92187** / `dac0bb271613d718bfd0b5c0087d4d20e3977d14688521d07f3a30528ec69f43` | 1.6.4 改过 |
| 7 | `apps/p115assistant/fnos/app/ui/index.html` | 196478 / `8ab279eb…` | **216919** / `216c221e5663a296b77fac54a89fd48c18318501e3f4f4458ebd1f97b53658a0` | UI（1.6.x 累积） |
| 8 | `apps/p115assistant/VERSION` | `1.5.0`（6 字节） | **`1.6.12`**（7 字节） / `c78ca8f1b076f283fee2c19d022a7cca6c7b4ee2d99f5431fff8362052152e95` | 顺手推；**不影响"检查更新"**（它不在清单里） |
| 9 | `apps/p115assistant/runtime-manifest.json` | 1.5.0 / 14 条 | **2288** / `63658781f9952660845412d21cb6853485488b3bf8ef2160084d5173906eaa83` | **必须推**：里面是 1.6.12 + 16 条记录 |

> `runtime-manifest.json` 我核对过：**16 条记录与本地文件逐一匹配（mismatch: []）**。

---

## 2. 不用推的文件：9 个（内容与远端逐字节相同）

| 文件 | 大小 |
| --- | --- |
| `server/crypto.js` | 9885 |
| `server/hotfix.js` | 13475 |
| `server/limiter.js` | 5820 |
| `server/notify.js` | 2716 |
| `server/qrcode-encoder.js` | 17497 |
| `server/records.js` | 5086 |
| `server/update.js` | 2946 |
| `www/qrcode.js` | 56694 |
| `www/trimjs-web-app.js` | 37931 |

推了也是空提交，不用管。

---

## 3. 怎么推（一次性、一个 commit）

```bash
cd ~/fnos-apps          # ← 换成你的仓库目录

# 1) 先确认远端没有别人的新提交（重要：如果 fetch 后发现 origin/main 有你不认识的提交，先停下来看）
git fetch origin
git log --oneline origin/main -3

# 2) 只加这 9 个文件（**不要** git add -A：工作区还有 7 个未跟踪的测试文件，会一起进去）
git add apps/p115assistant/VERSION \
        apps/p115assistant/runtime-manifest.json \
        apps/p115assistant/fnos/app/server/server.js \
        apps/p115assistant/fnos/app/server/store.js \
        apps/p115assistant/fnos/app/server/intent-ledger.js \
        apps/p115assistant/fnos/app/server/shadow.js \
        apps/p115assistant/fnos/app/server/main.js \
        apps/p115assistant/fnos/app/server/client.js \
        apps/p115assistant/fnos/app/ui/index.html

# 3) 确认暂存内容就是这 9 个
git status --short

# 4) 提交
git commit -m "p115assistant 1.6.12：清理安全阀 + 侧车连带清理 + 固定名目录空才删 + #16 解密不回损 + #17 孤儿记录 + #18 过期意图转终态"

# 5) 推送（会一并带上一直没推的 1.6.0/1.6.1 共 7 个提交）
git push origin main
```

**关于推送顺序（你在需求里担心的那个窗口）——可以放心，原因在 §5。**
但仍建议：**一次 commit、一次 push**，不要拆成"先代码后清单"。git 提交是原子的，唯一的不确定是 GitHub 的 CDN 缓存（几分钟）。

---

## 4. 推完怎么验（4 条，从硬到软）

**① 远端版本变了**

```bash
curl -s "https://raw.githubusercontent.com/LittlePigeno217/fnos-apps/main/apps/p115assistant/runtime-manifest.json?t=$(date +%s)" | jq -r '.version, (.files|length)'
#   期望：1.6.12  和  16
```

**② 远端 9 个文件的哈希 = 本地**

```bash
BASE="https://raw.githubusercontent.com/LittlePigeno217/fnos-apps/main/apps/p115assistant"
for rel in fnos/app/server/server.js fnos/app/server/store.js fnos/app/server/intent-ledger.js \
           fnos/app/server/shadow.js fnos/app/server/main.js fnos/app/server/client.js \
           fnos/app/ui/index.html VERSION; do
  printf '%-42s %s\n' "$rel" "$(curl -fsSL "$BASE/$rel?t=$(date +%s)" | sha256sum | cut -c1-16)"
done
#   期望（前 16 位）：
#     server.js         be76d4fd49c5ec67
#     store.js          3374b62f5ace4965
#     intent-ledger.js  ffed35659e9e6809
#     shadow.js         d6c8de16518a5e0d
#     main.js           e382de94010bed46
#     client.js         dac0bb271613d718
#     index.html        216c221e5663a296
#     VERSION           c78ca8f1b076f283
```

**③ 应用内「检查更新」**（最直接）

```bash
# NAS 上（经由应用 socket）
curl -s --unix-socket /vol1/@appcenter/p115assistant/app.sock \
     http://localhost/api/check_hotfix -H 'X-Trim-Userid: ops-cli' | jq '{version, has_update, changed}'
```

要知道两件事，别被"还显示有更新"吓到：

- **NAS 现在还是 1.6.10** → 推完之后这里应该是 **`has_update: true`**，`changed` 里至少含
  `server/server.js`、`server/store.js`、`server/intent-ledger.js` —— **这是对的**：远端比本地新，这正是"可以升级"。
- **NAS 升到 1.6.12 之后** → 再查应该变成 **`has_update: false`**（本地与远端完全一致）。

所以：**`has_update: false` 是"NAS 也升完"之后的标准，不是"推完"的标准。**

**④ 应用内点一次「应用更新」（可选，但很划算）**

推完之后，「应用更新」这条路从"会把你降级"变成"会把你升级到 1.6.12"：
系统会逐个下载并按清单里的 SHA-256 校验，写之前先备份到
`/vol1/@appdata/p115assistant/patches/backup/<时间戳>/`。

> 走这条路等于替你做一次 1.6.12 部署（只会动 `server.js`/`store.js`/`intent-ledger.js` 三个文件，其余哈希本来就一致）。
> 想更稳妥就还是按 `115pan-deploy-1.6.12.md` 手工投三个文件，两者结果一样。

---

## 5. 你担心的"顺序窗口"——实际上比想象的安全

`hotfix.js` 的 `applyHotfix()` 是**逐文件下载后先校验 SHA-256，再落盘**的；校验不过会重试一次，仍不过就抛错并且**不写这个文件**：

```js
if (sha256Hex(buf) !== String(info.sha256 || "")) { ...重试一次... }
if (sha256Hex(buf) !== String(info.sha256 || "")) throw new Error("SHA-256 校验失败：" + rel + "（CDN 缓存未同步，请稍后重试）");
```

所以：

| 中间态 | 会怎样 |
| --- | --- |
| 清单新、文件旧（CDN 还没跟上） | 下载下来哈希不符 → **报错不写**，不会写进错内容 |
| 清单旧、文件新 | 同样哈希不符 → **报错不写** |
| 完全一致 | 正常更新 |

**唯一要避免的是"更新到一半失败"**：如果它写完第一个文件就抛错，会留下**部分更新**（每个写进去的文件都是对的，但可能新旧混着）。处理办法：**再点一次「应用更新」直到 `has_update: false`**，或者干脆按部署单手工投三个文件。

**真正危险的是"现在"（还没推的时候）**：远端清单是 1.5.0，谁点「应用更新」都会把 NAS 上的 1.6.10 **降级成 1.5.0**（清单和文件都是老的，哈希校验会通过）。**所以推这一下很有价值——它把这个口子关上。**

---

## 6. 万一推错了怎么退

### 6.1 首选：修好了再推一次（fix forward）

改了哪个文件就重新 `git add` + 新 commit + push。**不要**为了"回到干净状态"去 revert——revert 会把远端退回 1.5.0，等于**重新打开降级口子**。

### 6.2 必须整体撤回时

```bash
git revert --no-edit REV_ME   # ← 换成那次提交的 sha
git push origin main
```

撤完远端回到 1.5.0（清单 + 文件都回到老版本）。
**撤完必须做一件事**：确认没人点「应用更新」，否则会把 NAS 降级到 1.5.0。

### 6.3 已经有人点了更新、NAS 被写坏

- **先看备份**：`/vol1/@appdata/p115assistant/patches/backup/<时间戳>/` 里有被覆盖前的原文件，可以拷回去；
- 或者直接按 `generated/115pan-deploy-1.6.12.md` 重新投三个文件（那份单子的门禁和校验都是现成的）；
- 恢复后 `node --check` 三个文件 + 重启，再看 `function_version`。

---

## 7. 一句话总结

**推 9 个文件、一个 commit、一次 push；推完先看远端 `version == 1.6.12` 且 8 个哈希对得上；NAS 升到 1.6.12 之后「检查更新」应变成 `has_update: false`。**
现在这个状态（远端 1.5.0）比"远端 1.6.3"更危险——任何一次「应用更新」都会把 NAS 拉回 1.5.0，所以**这一推优先级最高**。
