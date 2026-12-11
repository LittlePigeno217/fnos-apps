# `_browseCache` 相关两个缺陷 —— 代码级定位与修复方案

> **先纠正两处前提，否则方案会打偏**
>
> **① 同步不读 `_browseCache`。** `Server._browseCache` 只有**一个**消费者：`diskList()`（UI/接口浏览目录）。同步走的是 `client.getDirList()` → 115 Open API，**每一轮都真请求**，代码里还专门写了注释：
> `server.js:4656`：`// 1) 递归收集 115 目录树中的媒体文件（**不依赖 cache，直接走 getDirList**）`，`4671`：`await client.getDirList(current.cid)`。
> 所以"给 `_browseCache` 加 TTL"**不会**改变同步行为；反过来，"同步前强制刷新缓存"在这份代码里是**空操作**。
>
> **② 事故的直接机制不是缓存死锁本身，而是 `diskMkdir` 的空 cid 兜底。** `server.js:2876`：
> `await this._getClient().createChildDir(String(data.cid || "0"), name);`
> **`cid` 为空/取不到时静默变成 `"0"`（云端根目录）**，而 `name` 校验只挡了 `/`。缓存没刷新只是让脚本"拿不到 cid"，`|| "0"` 才是把它变成"在用户根目录建目录"的那一步。这条要单独修，优先级高于缓存。

> 本文只出方案：**没改代码、没碰 NAS**。行号基于 1.6.5（`e74b3daa…` / 268622）。

---

## 1. 缺陷 A：`_browseCache` 无 TTL（只影响浏览视图）

### 1.1 代码定位

| 位置 | 内容 |
| --- | --- |
| `server.js:2264` | `this._browseCache = new Map();`（进程内，`cid → items[]`） |
| `server.js:2816-2820` | `diskList()`：**命中即原样返回**（`JSON.parse(JSON.stringify(...))`），不看时间 |
| `server.js:2844` | `diskList()`：未命中时查询云端后写缓存 |
| `server.js:2449-2451` | `_invalidateBrowseCache(){ this._browseCache.clear(); }` —— **全量清空**，没有按 cid 失效，也没有 TTL |

**唯一消费者**：`diskList`（`server.js:2813-2850`，路由 `main.js:58` 的 `disk_list`）。同步、反向删除、上传、影子账本都不经过它。

### 1.2 缓存失效点（成功的写操作 + 登录态变化）

| 行 | 触发 | 是否失效 |
| --- | --- | --- |
| `2783` | `checkLogin()` 发现 `status===2`（登录态刷新） | ✅ |
| `2804` | `logout()` | ✅ |
| `2881` | `diskMkdir` **成功** | ✅ |
| `2897` | `diskRename` **成功** | ✅ |
| `2918` | `diskDelete` **成功** | ✅ |

### 1.3 完全**不**失效缓存的写路径（缺陷 A 的真正缺口）

| 行 | 场景 | 后果 |
| --- | --- | --- |
| `3845-3846` | 上传：`client.ensureRemoteDir(parentCloudPath)` + `client.uploadFile(...)` | 上传成功后，`disk_list` **看不到新文件/新目录**，直到某次 mkdir/rename/delete 或 TTL |
| `2100` | 反向删除：`client.deleteFile(deleteIds)`（媒体 + 侧车） | 云端已进回收站，UI 仍显示 |
| `2152`/`2159` | 反向删除后的空目录清理：`deleteFile([parentCid])` / `deleteFile([ancestorCid])` | 同上 |

也就是说：**即使用户全程只用本应用**，只要发生的是"上传"或"反向删除"，浏览列表照样陈旧。

### 1.4 产品结论（按代码，不按现象推断）

- "在网页/App 里删掉媒体 → 本地 `.strm` 不清" 这条**不能归因到 `_browseCache`**：下一次 `strm_sync` 会直读 115 API。
- 历史上"删了不清"更可能是两个别的原因：① 1.6.3 的整树同步**从未跑完**（78 分钟级，取消在写阶段），`walkRemove` 从没执行；② 115 **服务端**目录列表/回收站索引有延迟（见 §5 的 30 秒判定实验）。
- 因此：**给 TTL 只解决"浏览界面陈旧"，不解决"删了不清"**。这两件事要分开立项，否则又是一次打偏。

---

## 2. 缺陷 B：三个写操作"失败不失效缓存"（引发事故）

### 2.1 三个 handler 的失败路径（**全部**缺 `_invalidateBrowseCache()`）

`diskMkdir`（`2868-2883`）：

```js
    try {
      await this._getClient().createChildDir(String(data.cid || "0"), name);   // 2876
    } catch (err) {
      console.error(`新建目录失败：${err.message}`);
      return error(`新建目录失败: ${err.message}`);                            // ← 直接返回，不刷缓存
    }
    this._invalidateBrowseCache();                                             // 2881 仅成功路径
```

`diskRename`（`2885-2899`）、`diskDelete`（`2901-2922`）**完全同构**：`catch { return error(...) }` 之后才 `_invalidateBrowseCache()`（`2897` / `2918`）。

### 2.2 死锁链路（现场就是这样）

```
网页端已建好 p9sub
  → 脚本 disk_list(测试触发链) 命中进程内旧快照（不含 p9sub）
  → 取 P9CID = ""（空）
  → 脚本 disk_mkdir {cid:"", name:"deepA"}
  → String("" || "0") = "0" → 在【云端根】建目录（成功，且缓存被刷）
  → 或者：disk_mkdir {cid:"<已有目录的 cid>", name:"deepA"} 已存在 → 抛错
  → catch 直接 return → 缓存仍陈旧
  → 下次 disk_list 还是旧快照 → 还是取不到 cid → 再建还是失败  ← 死锁
```

**两个独立缺陷叠加**：缓存陈旧（A）+ 失败不刷（B）+ 空 cid 静默落根（C）。**其中 C 是最危险的那个**——A/B 只会让人拿不到数据，C 会**写用户真实目录**。

### 2.3 C 的影响面（`cid || "0"` 的兜底不止一处）

| 行 | 位置 | 空 cid 后果 |
| --- | --- | --- |
| `2876` | `diskMkdir` | **在云端根建目录**（已实际发生） |
| `2815` / `2854` | `diskList` | 列根目录（只读，无害但会误导） |
| `401` / `3751` | 上传/STRM 的 `mapping.target_cid \|\| "0"` | 映射配置缺 target 时**上传/生成落到根** |
| `2045` | 反向删除 `source_cid` 兜底 | 云端坐标从根开始解析 → 可能 `absent`（不删，安全）或误判 |
| `3052` | `saveUploadMapping` 的 `target_cid` 兜底 | 保存映射时静默写成 `"0"` |

> 正确的兜底应该是**拒绝**，不是 `"0"`。尤其 `2876`：`diskMkdir` 是写操作，空 cid 应当 `return error("缺少父目录 cid")`。

---

## 3. 问题 1：是不是所有写操作都有这个问题？

**一个都不例外**，而且还漏了 5 条根本不刷缓存的路径。

| 写操作 | 存在？ | 失败时失效缓存？ | 成功时失效？ | 备注 |
| --- | --- | --- | --- | --- |
| `diskMkdir` | ✅ `2868` | ❌ | ✅ `2881` | 空 cid → 根（C） |
| `diskRename` | ✅ `2885` | ❌ | ✅ `2897` | — |
| `diskDelete` | ✅ `2901` | ❌ | ✅ `2918` | 空 ids 已被拒 ✓ |
| `moveFile` | ❌ **不存在** | — | — | 应用没有移动接口 |
| `copyFile` | ❌ **不存在** | — | — | 同上（"多端播放"是另建目录+复制，走 `createPlaybackCopy`） |
| 上传（`ensureRemoteDir`+`uploadFile`） | ✅ `3845-3846` | — | ❌ | 上传后浏览列表看不到新文件 |
| 反向删除 `deleteFile` | ✅ `2100` | — | ❌ | 云端已删，UI 仍显示 |
| 反向删除清空目录 | ✅ `2152`/`2159` | — | ❌ | 同上 |
| `strmOnce` / `uploadOnce` | 走各自 worker | — | 不涉及浏览 | — |

**结论**：`_invalidateBrowseCache()` 的调用是"**成功才刷、且只覆盖 3/8 条路径**"。任何失败、任何上传、任何反向删除，都会让缓存越积越旧。

---

## 4. 问题 2：三条修法的代价

### 4.1 量化基线

- 同步：`dirsScanned=745`、`filesFound=9819`、实测 **12 分 58 秒**；
- 目录请求限速 `directory_qps = 4`（`limiter.js` balanced）→ 745 个目录 ≈ **186 秒（3.1 分钟）**；
- 秒传去重：`client.uploadFile()`（`client.js:1073-1105`）用 `/open/upload/init` + **文件 SHA1 / preid** 判断，**不查目录列表**（`grep getDirList` 在上传路径零命中）→ 与 `_browseCache` 无关。

### 4.2 方案 a：给 `_browseCache` 加 TTL（建议 60–120 秒）

| 维度 | 影响 |
| --- | --- |
| 115 压力 | 每次过期后每个被浏览的 cid **多 1 个目录请求**（`directory_qps=4`）。用户浏览 10 个目录 = 10 请求 ≈ 2.5 秒摊平，可忽略 |
| 同步耗时 | **0**（同步不读这个缓存） |
| 秒传去重 | **0**（走 SHA1 init） |
| 实现 | `Map<cid,{items,at}>` + 命中时判 `Date.now()-at < TTL`；约 6 行 |
| 副作用 | 用户连续翻同一目录会多几次请求；无数据风险 |

### 4.3 方案 b：同步开始前强制刷新

| 维度 | 影响 |
| --- | --- |
| **在本代码里** | **空操作** —— 同步本来就不读 `_browseCache`（`server.js:4656` 注释明说）。清缓存对同步零影响 |
| 若理解成"把 745 个目录重新列一遍做二次确认" | +745 请求 ÷ 4 QPS ≈ **+186 秒**，同步 **13 分钟 → 约 16 分钟**；且 walkRemove 已有 5 秒 grace + W1（分页不完整即整轮放弃）两道防线，收益不成比例 |
| 若理解成"同步前在 UI 侧清缓存" | 只改善浏览界面，与同步无关 |

**结论**：b 不是"代价大"，是**在这个代码结构里没意义**；真要做"二次确认"是另一个题目（且要先证明 115 侧延迟确实存在，见 §5）。

### 4.4 方案 c：只在 UI 写"请用本应用删除"

| 维度 | 影响 |
| --- | --- |
| 成本 | 0（文案） |
| 有效范围 | 只覆盖"用户以为删了本地"，覆盖不了"浏览列表陈旧"（上传/反向删除后一样陈旧） |
| 风险 | 若 115 侧延迟不存在，这句提示其实**不成立**（网页删完下次同步就能看到），会误导用户 |

---

## 5. 先花 30 秒定性：115 侧到底有没有延迟

这一步决定 b 要不要做，也决定 c 的文案怎么写。**零风险、只读**：

```bash
DATA_DIR=/vol1/@appdata/p115assistant
D=$DATA_DIR
# 前提：有个只读的隔离映射（如 p8-iso），且 strm_reverse_delete=false

# ① 记录当前该映射的 filesFound
post strm_sync '{"mapping_id":"p8-iso"}' >/dev/null
for i in $(seq 30); do get strm_job | jq -e '(.data.job==null) or (.data.job.state=="done")' >/dev/null && break; sleep 3; done
get strm_job | jq '.data.job | {state, dirsScanned, filesFound}'

# ② 在 115 网页端删掉 测试触发链/ 下的一个 p8 测试文件，立刻再跑两次（间隔 20s）
post strm_sync '{"mapping_id":"p8-iso"}' >/dev/null; sleep 3
get strm_job | jq '.data.job | {dirsScanned, filesFound, removed}'
sleep 20
post strm_sync '{"mapping_id":"p8-iso"}' >/dev/null; sleep 3
get strm_job | jq '.data.job | {dirsScanned, filesFound, removed}'
```

判读：

| 现象 | 结论 |
| --- | --- |
| 第一次 `filesFound` 就少 1，且 `removed>=1` | **没有 115 侧延迟** → 缺陷 A 只影响浏览界面；c 的文案不能写"网页删除不会同步" |
| 第一次还是旧值、第二次才对 | **有 115 侧延迟**（秒级~分钟级）→ 在文档里写明"等 1 分钟再同步"，**不要**加二次确认 |

---

## 6. 问题 3：推荐

**做 a + 缺陷 B 的失败路径 + 补齐 5 条遗漏 + 文案 c（弱化版）；不做 b。**

具体四件事（合计约 15–20 行，全部在 `server.js`）：

1. **`_browseCache` 加 TTL（60–120 秒）**：`Map<cid,{items,at}>`，命中时判过期。**这是唯一能自动收敛"上传/反向删除后列表陈旧"的低成本办法**（否则每条写路径都要记得刷）。
2. **三个 handler 的失败路径也刷**：把 `this._invalidateBrowseCache()` 移到 `try/finally`（或 catch 里 `return error` 之前调用一次）。理由：失败也可能改变了云端状态（超时但实际成功、重复名创建失败前已建了一半等），且它是**解锁死锁的关键**——失败一次后下一次 `disk_list` 必须是新鲜的。
3. **补刷遗漏的写路径**：上传成功后（`3846` 之后）、反向删除成功后（`2100`/`2152`/`2159` 之后）各加一次；或干脆只依赖 1 的 TTL（更省心，代价是 ≤TTL 的陈旧窗口）。
4. **顺带修 C（独立且优先）**：`diskMkdir` 的 `String(data.cid || "0")` → **拒绝空 cid**（`if (!String(data.cid||"").trim()) return error("缺少父目录 cid");`）。同一处理适用于 `401`/`3751`/`3052` 三处 `target_cid || "0"`：**映射缺 target 时应当拒绝，而不是落到根**。

**为什么不做 b**：同步不读该缓存（`server.js:4656` 注释 + `client.getDirList` 无缓存），b 对同步无效；若改成"745 目录二次 listing"，代价 +3.1 分钟且收益未被证实（§5 可能根本没有延迟）。

**文案 c 怎么写**：只写确定的东西 ——「浏览列表有缓存，改动后稍等或点刷新」；**不要**写「网页删除不会同步到本地」，那句话取决于 §5 的实验结论。

---

## 7. 问题 4：和 1.6.4 / 1.6.5 的关系 —— **长期存在，不是最近引入**

```bash
REPO=${REPO:-/path/to/fnos-apps}          # 本地仓库根（含 apps/p115assistant）
F=apps/p115assistant/fnos/app/server/server.js
git -C "$REPO" log --oneline -S'_browseCache'           -- "$F"   # ce2dbd4
git -C "$REPO" log --oneline -S'_invalidateBrowseCache' -- "$F"   # ce2dbd4
git -C "$REPO" log --oneline -S'String(data.cid || "0")' -- "$F"  # ce2dbd4
```

三条都指向 **`ce2dbd4`（initial scaffold：从 MoviePilot 插件迁移 p115assistant）** —— 也就是**这个应用的第一版就有**。

旁证：1.5.0 的回滚副本与 1.6.1 的热更副本里，`_browseCache`/`_invalidateBrowseCache` 各有 **11 处**引用，与当前 1.6.5 结构一致。

1.6.4 的性能补丁只动 `_runStrmMapping` 写循环与 `_copySidecarFile`；1.6.5 只动 `walkRemove`/`_tick` 的自清理豁免。**两者都不碰 `diskList`/`diskMkdir`/缓存**。

> 附带说明：1.6.4 让"完整同步第一次真的跑完"，**因此**才第一次让人看到"网页删了本地没清"这类现象（以前同步根本跑不到 `walkRemove`）。这是"暴露"而不是"引入"。

---

## 8. 问题 5：优先级（把四条待修项一起排）

| 排名 | 项 | 为什么 |
| --- | --- | --- |
| **P0** | **`diskMkdir` 空 cid 落根（C）+ 失败不刷缓存（B）** | **已经真实发生**：在用户云端根目录建了 2 个空目录。属于"写用户真实数据"，且 `cid\|\|"0"` 的兜底在上传/映射路径还有 3 处同型风险。修复成本约 5 行 |
| **P1** | 加密字段解密失败 → 保留密文被再加密（`115pan-config-recrypto.md` §5.1） | 触发概率低（要密钥漂移：换数据目录路径/secret 文件丢），但**不可逆**（双重加密 + `tokens` 被清空）。修复成本约 6 行，属于"防雷" |
| **P2** | 孤儿 records（`115pan-orphan-records-defect.md`） | 会**周期性复现**、永久堵死同名投影重建、`intents` 无界增长；但可手工清（停机 + jq），且有明确规避动作。修复成本约 6+2 行 |
| **P3** | `_browseCache` 无 TTL（A） | 只影响浏览视图陈旧，不写数据、不影响同步。修复成本约 6 行，可跟 P0 一起发 |

一句话：**P0 是因为它已经写脏了用户的根目录**；P1 是因为不可逆；P2 是因为会反复咬人；P3 是体验。

---

## 9. 修复方案草案（**未实施**，等排期）

### 9.1 P0：失败也刷缓存 + 拒绝空 cid

```diff
   async diskMkdir(payload) {
     const name = String(data.name || "").trim();
     if (!name) return error("目录名不能为空");
+    const parentCid = String(data.cid || "").trim();
+    if (!parentCid) return error("缺少父目录 cid（不允许默认建到根目录）");
     ...
     try {
-      await this._getClient().createChildDir(String(data.cid || "0"), name);
+      await this._getClient().createChildDir(parentCid, name);
     } catch (err) {
+      this._invalidateBrowseCache();          // 失败也刷：否则"已存在→失败→列表仍旧→再失败"死锁
       console.error(`新建目录失败：${err.message}`);
       return error(`新建目录失败: ${err.message}`);
     }
     this._invalidateBrowseCache();
```

`diskRename` / `diskDelete` 的 `catch` 同样各加一行（三个 handler 同构）。

### 9.2 P3：`_browseCache` 加 TTL

```diff
-    this._browseCache = new Map();              // cid -> items
+    this._browseCache = new Map();              // cid -> { items, at }
+const BROWSE_CACHE_TTL_MS = 90 * 1000;
...
-      if (this._browseCache.has(target)) {
-        return ok({ cid: target, items: JSON.parse(JSON.stringify(this._browseCache.get(target))) });
+      const hit = this._browseCache.get(target);
+      if (hit && Date.now() - hit.at < BROWSE_CACHE_TTL_MS) {
+        return ok({ cid: target, items: JSON.parse(JSON.stringify(hit.items)) });
       }
...
-      this._browseCache.set(target, JSON.parse(JSON.stringify(items)));
+      this._browseCache.set(target, { items: JSON.parse(JSON.stringify(items)), at: Date.now() });
```

（`_invalidateBrowseCache()` 保持 `clear()`；`TTL` 建议做成模块常量，不新增配置键，避免再动配置白名单。）

### 9.3 验证方式（不需要 NAS 也能做一半）

1. 单测：`diskMkdir` 空 cid 必须返回 `success:false`；`createChildDir` 抛错时缓存被清（用一个假 client 断言 `_browseCache.size===0`）。
2. 单测：`diskList` 连续两次调用只打一次 API；把 `at` 改成过期后再调用必须重查。
3. 真机：`disk_mkdir` 对已存在目录 → 失败后立刻 `disk_list` 必须能看到该目录（这就是死锁解锁的直接验收）。

---

## 10. 一句话总结

`_browseCache` 只服务 `disk_list`，**同步根本不读它**（`server.js:4656` 有作者自己的注释为证），所以"加 TTL / 同步前刷新"救不了"网页删了本地不清"；真正引发事故的是 `diskMkdir` 的 `String(data.cid || "0")` 把空 cid 变成云端根 + 失败路径不刷缓存造成的死锁。推荐 **P0（失败也刷 + 拒绝空 cid，5 行）+ P3（TTL 90 秒，6 行）** 一起发，**不做 b**；优先级上它排在"防双加密"和"孤儿 records"之前，因为它是唯一**已经写脏用户数据**的一条。
