# p115assistant STRM 播放链（权威）

> 路径约定：源码根 `apps/p115assistant/fnos/app/`；部署 `/vol1/@appcenter/p115assistant/`；数据 `/vol1/@appdata/p115assistant/`；脚本根 `scripts/`。
> 本文 `server/…`、`ui/…` 均相对源码根；`www/…` 为部署后路径。
>
> 适用版本：以 `apps/p115assistant/VERSION` 为准。改动播放相关代码/配置前必读。
> 上一版停在 1.4.6（2026-10-08），本版补 2.0.x 的增量生成、302 缓存与验签细节。

---

## 1. 端到端链路（唯一生效模式：redirect）

```
115 云端文件
   │ (1) 应用生成 .strm（手动同步 / 上传后自动 / 配置变更后自动）
   ▼
本地 .strm（内容见 §2）
   │ (2) 播放器打开
   │     · 飞牛影视：服务端 ffmpeg 读本机 .strm，请求内嵌 URL
   │     · 外部播放器：直接请求内嵌 URL
   ▼
GET http://<base>:<relay_port>/api/v1/plugin/P115LiteAssistant/redirect?pickcode=…&file_name=…&expires=…&sign=…
   │ (3) 应用：HMAC 验签（timingSafeEqual）+ TTL 校验 + 匿名取链
   ▼
(4) 调 115 getDownloadUrl → 拿 CDN 直链（带 URL 缓存 + 并发去重 + 重试）
   ▼
302 Location: https://*.115cdn.net/…
   │ (5) 播放器跟随 302，直连 CDN 拉流（HEAD / Range / 完整 GET）
   ▼
播放
```

关键点：

- 中转端口 `relay_port` 默认 **3667**，本机匿名监听，绕开 fnOS 网关认证。
- 302 目标恒为 115 CDN 公网直链；应用不代理视频流（`stream` 模式未生效，见 §5）。
- 播放链与用户所在网络无关：飞牛影视由 NAS 侧发起；外部播放器需要能到达 `base`。

---

## 2. .strm 内容格式

```
http://<base>:<relay_port>/api/v1/plugin/P115LiteAssistant/redirect?pickcode=<pickcode>&file_name=<name>&expires=<unix秒>&sign=<hmac>
```

| 参数 | 来源 | 说明 |
| --- | --- | --- |
| `base` | `strm_base_url` | 支持裸 host 或带 `http(s)://`；**只取 hostname，scheme 恒为 http** |
| `relay_port` | `relay_port` | 默认 3667；保存时校验 1–65535，留空回落默认 |
| `pickcode` | 115 文件标识 | 生成时取自云端 |
| `expires` | `_redirectSignExpires()` | 「今天结束 + 7 天」的日界时间戳，同一天生成稳定 |
| `sign` | `buildRedirectSignature` | v2：`p115liteassistant:v2:{pickcode小写}:{expires}`，HMAC-SHA256；**只依赖 pickcode + expires，不依赖 base** |

### 2.1 两条容易踩的性质

1. **base 是生成时写死的**：改 `strm_base_url` 只影响之后新生成的文件；存量 `.strm` 不会自动更新。当前增量同步进一步强化了这一点——目录 `uet` 没变的整支跳过，连"重写一遍"的机会都没有。
2. **sign 与 base 无关**：批量修正存量 `.strm` 里的 base/host 不会破坏验签，pickcode/expires/sign 原样保留即可。

### 2.2 内容"仍可用"的判定（`_strmContentFresh`）

同步不会每天都重写全部文件，判据是：基址一致 + pickcode 一致 + `expires` 距今 > 3 天（`STRM_FRESHNESS_MIN_SECONDS`）。

原因：`expires` 每天漂移，只比字符串会导致每天全量重写——既慢，又会把用户删掉的 `.strm` 复活。

---

## 3. 302 端点行为

| 环节 | 实现 | 说明 |
| --- | --- | --- |
| 验签 | `verifyRedirectSignature` | v2 带 `expires`：校验签名 + 过期即拒；v1 无 `expires` 仍兼容（迁移期保留） |
| 比较方式 | `crypto.timingSafeEqual` | 防时序侧信道 |
| 取链缓存 | `_redirectUrlCache` | key = `pickcode|ua`，上限 2048，超限裁最旧 |
| 并发去重 | `_redirectInflight` | 同一 key 共享一次取链（singleflight） |
| 缓存 TTL | `_redirectUrlTtlMs` | 从直链 `t` 参数算剩余寿命 − 300s 安全窗口；无 `t` 兜底 15 分钟 |
| 重试 | `_fetchRedirectUrlWithRetry` | 最多 3 次、退避 1/2 秒；**限流/认证类错误不重试**（重试只会加剧限流） |
| 失败返回 | 502 | 取链失败给 502，不泄露内部错误细节 |

**为什么要缓存**：115 直链的完整 GET（无 Range）同一 URL 只允许成功一次，二次必 403。缓存 + 按 UA 分桶能显著减少首播 403。

---

## 4. 生成与更新机制

```
strmSync
  ├─ 手动触发：全量
  ├─ 配置变更：2s 防抖，全量
  └─ 上传后：5s 防抖，全量兜底
       ↓
  遍历云端目录（strm_dir_state 决定是否下钻）
       ↓
  与本地 .strm 比对（_strmContentFresh）
       ↓
  写 / 跳过 / 清理失效
```

- **增量**：`strm_incremental` 开启时，云端目录 `uet` 未变且未到深扫周期 → 整支跳过。
- **深扫兜底**：`strm_deep_scan_minutes`（默认 1440 分钟）强制下钻，防 `uet` 失灵。
- **清理失效**：过三道安全阀（绝对数 10 / 比例 2% / 连续三轮变异系数），再写删除意图。
- **删除意图一票否决**：用户删掉的 `.strm` 不会被同步重建（`_projectionBlocked`）。

---

## 5. 播放模式：只有 redirect 生效

| 键 | 值 | 状态 |
| --- | --- | --- |
| `strm_play_mode` | `redirect`（默认） | **生效**：302 直链 |
| `strm_play_mode` | `stream` | **预留，未生效**：全仓无读取点；`/stream` 路由只能靠手工 URL 访问；界面无选项 |

`stream` 模式的历史：1.4.1 引入本地流代理（3668 https），1.4.6 整体回退；当前代码里仍保留 `/stream` 路由与 `streamProxy` 实现，但**没有任何生成路径会写入 stream 地址**。`HTTPS_STREAM_PORT = 3668` 只是保留常量，端口不监听。

**不要根据 `strm_play_mode` 判断线上播放行为**——判断依据是 `.strm` 文件里实际写的 URL。

---

## 6. 事故记录（2026-10-08，2276 个存量 strm 被污染）

### 现象

全部存量 `.strm` 变成 `http://nas.example.com:8080/...`（应为 `http://10.10.10.3:3667/...`），302 到不可达域名，全部播放失败。

### 根因链

1. 验证「strm_base_url 支持完整 URL」时，脚本用 `save_config` 把配置临时改成测试域名。
2. 脚本中途崩溃（NAS 上 python3 权限问题），**还原步骤未执行**。
3. 期间触发了一次全量重生成，存量 2276 个文件按错误 base 全部重写。
4. 复核只检查了配置值，**没抽查存量文件前缀**，污染未及时发现。

### 教训（当前仍适用，且更严重）

- 改 `strm_base_url` = 一次潜在的全量改写；**增量模式下更隐蔽**——只有"变化"的文件会被重写，存量错误 base 可能长期潜伏。
- 验证脚本必须自带失败兜底（`trap` 还原），不能依赖人工收尾。
- 还原后必须抽查存量前缀，而不是只看配置值。

---

## 7. 操作规范

| 规则 | 内容 |
| --- | --- |
| R1 | 改 `strm_base_url` / `relay_port` 前记录基线：`grep -rl "<当前base>" <媒体库>/Strm/ | wc -l`，并备份配置 |
| R2 | 验证期间暂停自动同步（改配置会触发 2s 防抖同步），验证完立即还原 |
| R3 | 还原后抽查：`grep -rl "<测试域名>" <媒体库>/Strm/ | wc -l` 必须为 0 |
| R4 | 验证脚本必须 `trap` 兜底还原，且可重复执行 |
| R5 | 媒体库属用户数据，批量写入（含 `sed` 替换）必须显式授权并先备份清单 |
| R6 | `strm_status.base_url` 只表示"下次生成用的地址"，**不代表存量已一致** |
| R7 | 播放相关热更的验收清单必须含"存量前缀核验"一项 |
| R8 | 不要用 `strm_play_mode` 推断行为；看 `.strm` 实际内容 |

---

## 8. 排障清单

| 现象 | 先查 | 常见原因 |
| --- | --- | --- |
| 全部不能播 | `.strm` 里的 base 与 `relay_port` | 配置被临时改过、端口被占 |
| 部分不能播 | 对应文件是否被增量跳过 | 云端 `uet` 未变但文件被换（等深扫或手动全量） |
| 首次播放 403 | 302 是否命中缓存 | 直链完整 GET 单次有效；重试一次或等缓存刷新 |
| 302 后 404 | 115 返回的直链是否过期 | 缓存 TTL 计算异常，或系统时间偏差 |
| 验签失败 | `expires` 是否过期 | 系统时间不对，或文件是很久以前生成的（v2 TTL 7 天） |
| 外网不能播 | base 是否为内网 IP | 需要反代，见 `docs/p115assistant-strm-remote-guide.md` |

---

## 9. 相关文件

- 生成：`server/server.js` 的 `_runStrmMapping`、`_maybeAutoStrmForFile`、`_strmContentFresh`
- 验签与 302：`server/server.js` 的 `verifyRedirectSignature`、`redirectTarget`、`_redirectUrlTtlMs`
- 路由：`server/main.js` 的 `/redirect`、`/stream` 分支
- 配置：`server/store.js` 的 `strm_base_url`、`relay_port`、`strm_play_mode`
- 前端：`ui/index.html`（部署为 `www/index.html`）
- 相邻文档：`docs/p115assistant-strm-remote-guide.md`（外网反代）、`docs/architecture.md` §8（运行时架构）
