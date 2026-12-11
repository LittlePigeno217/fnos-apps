# 路径写法约定

> 适用：`docs/`、`generated/` 下所有 p115assistant / fnos-apps 文档
> 生效：2026-12-10 起新写的文档必须遵守；既有文档不逐篇回改，靠头部声明消歧（理由见 §4）

---

## 1. 五类路径，五种写法

| 类型 | 写法 | 示例 | 什么时候用 |
| --- | --- | --- | --- |
| **源码** | 相对 fnos-apps 仓库根，写全 | `apps/p115assistant/fnos/app/server/server.js` | 讲代码、函数、行号、改动点 |
| **源码（简写）** | 头部声明源码根后，可省到 `server/…` | `server/server.js` | 同一篇文档内反复引用，且头部已声明 |
| **部署** | 绝对路径，前缀 `[部署]` | `[部署] /vol1/@appcenter/p115assistant/server/server.js` | 运维步骤、排障、看线上文件 |
| **数据** | 绝对路径，前缀 `[数据]` | `[数据] /vol1/@appdata/p115assistant/strm_delete_intents.json` | 讲运行态文件、台账、日志 |
| **脚本** | 相对 fnos-apps 仓库根 | `scripts/gen_runtime_manifest.py` | 构建、热更、发布命令 |
| **文档互引** | 相对 `docs/` 根 | `docs/architecture.md` | 文档之间链接 |

### 1.1 禁止的写法

| 反例 | 问题 |
| --- | --- |
| `ui/index.html` 不声明前缀 | 源码里是 `fnos/app/ui/index.html`，部署后是 `www/index.html`，读者不知道指哪个 |
| `fnos/app/server/server.js` | 缺 `apps/p115assistant/`，多应用仓库里无法唯一定位 |
| `www/index.html` 不带"部署"说明 | 源码仓库没有 `www/`，会被当成源码路径去找 |
| `/vol1/@appcenter/...` 混在源码段落里 | 绝对路径只应出现在运维语境 |
| `server.js:1234` 不带文件名前缀 | 同名文件多（`client.js`、`store.js`），行号会漂移 |

### 1.2 行号引用规则

行号只在**同一次交付内**有效。写法：

```
apps/p115assistant/fnos/app/server/server.js:6054（`_upsertStrmRecord`）
```

必须带函数名。版本升级后行号会漂移，函数名不会。

---

## 2. 文档头部约定（复制这三行）

新文档在标题下方、正文之前加：

```markdown
> 路径约定：源码根 `apps/p115assistant/fnos/app/`；部署 `/vol1/@appcenter/p115assistant/`；数据 `/vol1/@appdata/p115assistant/`；脚本根 `scripts/`。
> 本文 `server/…`、`ui/…` 均相对源码根；`www/…` 为部署后路径。
```

如果文档只讲源码，第二行可省；只讲运维，第一行改成：

```markdown
> 路径约定：本文全部为部署/数据绝对路径，源码对应关系见 `docs/architecture.md`。
```

---

## 3. 示例

### 3.1 讲代码改动（源码路径）

```markdown
改动点：`apps/p115assistant/fnos/app/server/server.js` 的 `_upsertStrmRecord()`。
部署后对应 `[部署] /vol1/@appcenter/p115assistant/server/server.js`。
```

### 3.2 运维步骤（部署 + 数据）

```markdown
1. 备份 `[数据] /vol1/@appdata/p115assistant/p115assistant_strm_records.json`。
2. 覆盖 `[部署] /vol1/@appcenter/p115assistant/server/server.js`。
3. 重启后看 `[数据] /vol1/@appdata/p115assistant/app.log`。
```

### 3.3 构建命令（脚本路径）

```bash
# 在 fnos-apps 仓库根执行
python3 scripts/gen_runtime_manifest.py --bump
bash scripts/update.sh
```

### 3.4 文档互引

```markdown
结构权威说明见 [`docs/architecture.md`](architecture.md)。
```

---

## 4. 为什么不逐篇改

**结论：改头部声明，不改正文。**

1. **61 篇里 39 篇只是省略前缀**（`server/…`、`ui/…`），语义可以从上下文推断；加一行头部声明就能消歧，逐篇改是纯体力活。
2. **历史文档改了就失真**。部署单、验证卡、缺陷记录是当时的执行证据，把路径改成今天的写法，等于篡改记录，复盘时会得出错误结论（"当时明明是这么写的，为什么跑不通"）。
3. **批量替换会误伤**。文档里有示例代码、JSON 片段、日志摘录，正则替换 `server.js` 会连日志内容一起改。61 篇逐篇人工审核的成本远高于收益。
4. **真正需要精确路径的文档本来就少**：README、architecture、operations、部署单——这几篇要么重写、要么归档，不在"逐篇改"的范围里。
5. **规范靠新文档落地**，比靠旧文档回改更可持续。旧文档加一行"路径约定见 `docs/path-convention.md`"即可。

### 4.1 什么情况下必须逐篇改

| 情况 | 处理 |
| --- | --- |
| 文档是现行规范（README / architecture / operations） | **必须改**，且改完纳入评审 |
| 路径出现在可直接复制执行的命令块里 | **必须改**，否则照抄会失败 |
| 文档要归档 | 只做"路径体检"，只改命令块，正文不动 |
| 其余历史记录 | 加头部声明即可 |

### 4.2 如果将来要批量改，安全做法

1. 只匹配行内代码（`` ` `` 包裹）与代码块，不碰普通正文。
2. 白名单替换：`ui/index.html` → `fnos/app/ui/index.html`；`www/index.html` → `[部署] www/index.html`。
3. 每篇改完 `git diff` 人工过一遍，重点看日志摘录与 JSON 示例有没有被误改。
4. 先在一篇上试，确认 diff 干净再批量。

---

## 5. 与现有文档的关系

| 文档 | 处理 |
| --- | --- |
| `docs/README.md` | 已加"路径约定"入口，指向本文 |
| `docs/architecture.md` | 重写时按本文规范 |
| `generated/115pan-handover.md` | 重写时按本文规范 |
| 其余 54 篇 `generated/115pan-*.md` | 不逐篇改；归档时保留原样 |
| 本次三份设计稿（`retransfer-reverse-delete-design.md` 等） | 已用"源码/部署"混写，重排版时按本文统一 |
