# BUGS.md

> 当前状态（2026-12-31）：74 / 74 全部关闭，无未解决项。按日期倒序记录，历史条目与结论保留作证据，勾选不再代表新近处理。

## 2026-12-23 teaching 发现页匿名分类验收

- [x] 发现页暴露需登录的分类、CLI main/内容标签多选/年份与排序入口；匿名请求未携带筛选参数，账号发现页仍使用登录目录。已改为 `/api/tags-anon` 只读白名单，DiscoverView 仅渲染白名单。
- [x] `c2=158` 返回 HTTP 200 / 40 个影片链接，但影片序列与默认完全一致，属于被忽略的无效筛选；不可纳入白名单。无码 302、FC2 登录弹窗；未探测的内容标签与目录分类全部剔除。
- [x] 发现页匿名列表使用多源合并后本地切片，无法按已验证 JavDB 参数和源站页码抓取；需增加白名单校验与只读分类接口。已改为源站翻页 + 完整组合白名单 + `_gate.py` 闸门。

发现问题的标记登记（只标记不修复，待排查阶段结束统一处理）。

## 2026-12-20 全量单测发现（非本轮详情页提速改动引入）

- [x] `test_tag_search.TagListTests.test_tag_list_keeps_only_theme_groups`：断言 `data["source"] == "web"`，实得 `builtin`。根因是题材标签改造后实现遍历 `dt.tag-category > strong + a[href^="/tags?"]`，测试 mock 仍是旧结构（直接 select 返回 a）。已更新测试 mock 适配新结构，`test_tag_search` 14 项全绿。
- [x] `test_actor_page_total`：import 阶段 bs4 缺失报错，Hermes venv 环境固有，非代码回归。2026-12-31 复跑：无 bs4 时自动 skip（1 skipped），不再报错。

## 2026-12-20 真机反馈（已修并发布 1.3.1）

- [x] 搜索页打不开：海报统一改动误删 `SearchView.vue` 里 `ptResults`/`searchToken`/`searched` 等 7 个变量定义但引用还在，setup 运行时 ReferenceError 崩溃，页面只剩静态标题。已恢复定义，真机验证搜索出 21 张结果卡。
- [x] 海报标题悬停提示不显示：`.poster-overlay { pointer-events:none }` 吞掉了浮层内原生 `title`。已给 `.poster-title`/`.poster-sub`/`.poster-spec`/`.ps-chip` 恢复 `pointer-events:auto`，真机验证 title 属性可命中、显示完整翻译标题。

## 2026-12-24 teaching 节流阶段 1/3 缺口核对

- [x] 阶段 1：子额度、慢启动、保守模式及排队拒绝在 CLI/网页/刮削中被转成通用失败或详情成功空壳，丢失 reason/left_sec；需要请求级统一 429 信封，并隔离并发请求上下文。
- [x] 阶段 3：当前工作树无匿名目录路由；账号发现页缺分类仍回源列表，且月份脏组被本地合成；需要恢复已验证白名单双轨与静态 CLI 快照，缺失/损坏停账号列表并提供显式切换。
- [x] 离线验收发现：缺快照分支导入网页客户端会要求本机 bs4；目录降级必须完全本地且不依赖网页解析库。旧 detail/img 使用 run_in_executor 不传 ContextVar，需改用 to_thread 保留请求拒绝上下文。
- [x] 全量测试首轮 636 项：旧 test_img_etag_checked_before_fetch 用 `imgproxy.fetch(` 定位，改成 to_thread 后不再匹配；同步为真实调用形式，保留 304 必须先于取图的验收要求。

- [x] 离线测试夹具：`patch.dict(sys.modules)` 在作用域结束会移除新导入的刮削模块；已把 bs4 桩作用域覆盖完整 HTTP 请求，生产代码仍沿用正常导入，无动态加载绕路。

## 2026-12-25 teaching 标题翻译全链路实施验收

本轮执行先登记失败/遗漏，结束标记后统一修复，再重跑原复现步骤。

- [x] 共享归一化 fixture 对零宽字符原文的番号提取期望错误；两端提取均为空，清洗为「日本語」，已统一期望。
- [x] 新增 quick 夹具的 Mock 专用缓存/get_stale 分支未配置；改为明确的真实值/None 分支。
- [x] /detail/quick 专用内存缓存命中提前返回，未补最新译文；现与 raw/落盘分支统一只读 hydration。
- [x] quick 已加工数据只有 title_zh 无 title 时被置空；无后端新译文保留原中文，原始无缓存影片仍按 title/origin_title 回退。
- [x] test_detail_loading_pipeline 旧源码断言仍为 formattedZh || title；随 P0-3 更新为 formattedZh || formattedCachedZh || title。
- [x] 新增 only-title_zh 用例用了已缓存番号却期望旧译文；改为未缓存番号核对保留原中文，缓存命中优先后端最新译文。
- [x] batch 新用例错误断言现有返回结构包含 cache_only 标记；不改 API 契约，改核对 ok/error/上游次数和缓存命中。

最终复验：后端全量 727 tests / OK (skipped=1)，前端 53/53，构建成功；本轮登记均已核验解决。

## 2026-12-25 teaching 前端优化第 1 批

按权威报告先登记五项问题，首轮新增回归测试确认页面鉴权、退出清缓存、storage 降级及假名统一均未满足，标记结束后只处理本批。

- [x] TR-3：详情翻译配置未监听设置变更事件；需清空本地缓存、重取配置并在卸载时移除监听。
- [x] TR-7 / UX-1：自动翻译失败无可见重试入口，手动按钮未复用 6 秒冷却；需正常字号错误提示和按钮。
- [x] RB-1：新鲜页面缓存绕过鉴权、旧缓存吞掉 401/403；clearToken 未清持久与内存页面。
- [x] RB-2：storage 禁用、写入失败或属性访问失败会抛裸 DOMException；需内存令牌降级并避免旧值复活。
- [x] CQ-2：App.openDetail 未复用 hasKana，中文中的「・」「ー」与海报口径不一致。
- [x] 首轮测试夹具：模板生成的 withModifiers 属于 runtime-dom，runtime-core 不导出；需修正标题模板夹具依赖，不改生产依赖。
- [x] 新增假名测试误把 freshModule 返回容器当模块，导致 hasKana 不是函数；应从返回值 mod 中获取真实导出。
- [x] 真实挂载测试触发既有 dlRevision=null 桩的 Vue watch 警告；仅将前端测试桩改为 ref，生产下载逻辑不动。

最终复验：前端 66/66、构建成功、Python 727 项 OK (skipped=1)；上述五项与测试夹具问题均已核验解决。范围外 3671 文件指纹一致，版本 1.3.2，未修改后端、提交、推送或部署。

## 2026-12-25 teaching 设置页系统页 UI 实施验收

- [x] 逐项复核发现缓存占用百分比颜色仍为 tx-3，已按 §5.5 改为 tx-2，新增断言与全量复验通过。
- [x] 新增 7 项源码契约实施前均失败，属于预期红灯；实施后 7 项通过。
- [x] 浏览器隔离夹具首轮导入未带 Vite 查询参数的 Vue，产生双运行时、挂载生命周期未运行；使用组件实际导入路径后复验 6 区块正常，非生产代码问题。
- [x] 浏览器锚点精确复核发现 nav-body 的 12px 顶部内边距导致标题被遮挡 4px；补计内容起点后，非底部受限锚点间距为 8px，6 锚点均无遮挡，新增真实脚本测试与全量复验通过。
- [x] 收尾误执行当前版本清单生成，超出本轮仅前端范围；版本仍为 1.3.2，清单生成时间和 UI 条目被更新。原始条目缺少可核验副本，内存重建尝试失败后已停止，尚未准确还原。未提交、推送或部署，需后续核对。2026-12-31 核对：当前功能版本 1.4.5，双清单已多次重生成并通过 `--check`，该记录已过期。

## 2026-12-27 全仓回归测试完备性盘点

- [x] p115assistant `test_main_http.py::HttpContractTests::test_contract_matrix_exact`：根因是契约文件过期——restart_app/fnos_inspect/fnos_repair 三个 action（commit 69be0ec/c6ce81c 已上线）未同步进契约。已补齐 3 个 action；两处硬编码长度断言改为与契约自身长度比对（`test_main_http.py`、`test_actions_contract.py`）。
- [x] p115assistant `test_regression_fixes.py::HotfixGuardTests::test_restart_app_detects_trim_bin_candidate`：根因是测试过时——实现候选收敛为 `/usr/local/bin`、`/usr/bin`（不再含 `/usr/trim/bin`），测试仍 mock 旧路径。已改为 mock 现候选 `/usr/local/bin/appcenter-cli`。
- [x] teaching 后端 API 触达缺口：新增 `tests/python/test_api_surface.py`（32 用例），TestClient 全链路覆盖订阅管理/分类增删改、下载操作/资源目录、任务队列读+操作、PT 一键下载/磁力、JavDB 实体/列表/资产/图搜、演员榜、tag-search、detail/quick、翻译配置/测试/批量、代理读/测试、站点管理/适配器、刮削测试/忘记、缓存清理、下载器管理、ui-version、accessible-dirs、update/applied-notes、update/restart。断言口径：正常路径 success+data 结构；缺参/不存在 key 为 400 bad_request 或 fail 信封，绝不 500。
- [x] teaching 前端组件测试缺口：新增 `frontend/tests/views-smoke.test.mjs`（10 用例），覆盖 SubsView（useSubs.load 状态链路/卡片分类/specOf 优先级）、DownloadsView（load/pause/resume/askRemove→doRemove 确认流/clearDeleted）、ListsView（load/switchTab 幂等）、ActorsView（loadFavs/toggleFav 双向/loadWorks）。setup 全链路执行真实 script setup（API 与组合式夹具注入），前端全量 98/98 绿。

## 2026-12-27 二次盘点：API 触达终核与 checkin 模块缺口

- [x] teaching API 触达终核：第一批 test_api_surface.py 后仍余 11 个端点未触达（rankings、javdb lists show/search/related、javdb/captcha、tasks/acquire/download、subs/auto、memory、logs、config-source），已并入 test_api_surface.py 补齐至 42 用例；show/search 缺参为 400 bad_request 语义，related 缺参 400 或网络降级信封均合法。teaching 后端终态 874 passed。
- [x] checkin 服务模块测试缺口：新增 `tests/server-modules.test.js`（16 用例，行为测试非文本断言）——secret.js SecretBox（加解密往返/enc:v1 五段格式/GCM 篡改检出/密钥文件首用生成与复用）、store-crypto.js（凭据键识别/遍历/encryptForDisk→decryptInPlace 全往返/原对象不动/密文不二次加密/keyPathFor 同级 -keys 目录）、httpc.js 纯函数（cleanText/extractFormhash/parseJson/maskProxyUrl 凭据脱敏/proxyFromEnv）、update.js（classifyCliError 全分支/CURRENT_VERSION 契约）、hotfix.js（sha256File 已知向量+缺失抛错）。update/hotfix 的网络与子进程分支由 NAS 真机验收承担，不在单测范围。checkin 全量 45/45 绿。

## 2026-12-27 三次盘点：跨功能搭配链路

- [x] p115assistant「STRM 同步→延迟兜底刷飞牛影视元数据」链路（fnos_meta 546 行，唯一零测试模块）：新增 `tests/python/test_fnos_meta_chain.py`（10 用例）——auto_sync_bg roots 去重保序/空入参/repair 异常不崩、read_nfo 真实 NFO 解析（标准/UTF-8 BOM/缺文件/坏 XML 降级）、_pu 参数串化与 _hu md5 签名稳定性、server_strm_run 调用点契约（同步后非阻塞调度 + 异常吞掉）。repair→飞牛 API 网络分支由真机验收承担。p115 全量 121 passed。
- [x] teaching 17 条跨功能链路复检全绿：订阅→检查→自动选种→推送、订阅→入库门禁跳过/新命中过滤、下载→归档→入库→门禁（mark_archived→media_item→_terminal_numbers）、归档→转存 Strm→仍入库、刮削→命名→翻译、搜索→详情→翻译→磁力、媒体库 TTL→后台刷新、缓存清理→状态失效、手动关联覆盖、风险节流→429 信封、热更清单 sha、缓存根迁移、演员榜本地日更、imgproxy SSRF/ETag、配置加密回读脱敏——均有真实串联测试，无只测单点的裸链。
- [x] checkin 跨链：登录→二维码→存储（qrcode_encoder 与 node 基准比对已有）、限流→通知、热更→重启均已覆盖。

## 2026-12-27 订阅/下载状态角标顺序核查

- [x] 真机数据核验：当前 5 个订阅全部「已下载+已入库」，卡片墙角标显示「已入库」正确；PosterStatus 渲染顺序（已入库 > 已订阅+未入库双签）与 specOf/statusLabel 优先级一致，无渲染顺序错误。
- [x] 口径缺口 1（订阅墙 deleted 态）：specOf 已补 `deleted → 「↺ 曾下载」` 分支（与 dlState.js 口径对齐），views-smoke 全矩阵断言同步更新，前端 99/99 绿。
- [x] 口径缺口 2（空占位卡已下载不显示）：specOf 的 empty 分支改为 `empty && !downloaded` 才显示 statusText，downloaded=true 显式标「已下载」（占位卡无 dl_state，直接看 downloaded 标志）。
- [x] 口径缺口 3（仅入库未下载的分区归属）：SubsView 分组抽为 `isDone = downloaded || in_library`（终态语义：已下载或已入库都算完成），仅入库未下载的卡归「已完成」区，角标与分区一致。views-smoke 分区断言同步更新。
- [x] 回归锚点：views-smoke.test.mjs specOf 用例扩为全矩阵（11 断言），把三处缺口以 ⚠️ 注释钉住——修复后改断言即可。

## 2026-12-27 订阅规则「免费优先」不遵守（促销 50% 被自动下载）

- [x] 根因：「免费优先」预设带 ANY 兜底行，FREE token 只认 0% 完全免费（scoring.is_free：download_factor==0），促销 50%（dvf=0.5）非 FREE 落 ANY 兜底档照样自动入队。rule_schema=2 下 onlyFree 硬门禁关闭，全靠规则行表达。
- [x] 修复（用户拍板方案 B）：「免费优先」预设去掉 ANY 兜底行（前后端 rule_defaults/meta.js 同步）→ 没有免费种就不自动下载，等下个检查周期；手动点资源推送不走规则门禁，不受影响。RulePanel 兜底卡改为可选（不再强制追加），加删除按钮，文案说明删兜底的后果。新增回归测试 test_free_preset_no_any_promo_falls_through（促销 50% 不命中任何档位）。
- [x] 用户存量规则（db kv rule 仍是带 ANY 的旧预设展开）需在设置页重新点一次「免费优先」预设并保存，或下次热更后手动编辑规则行删掉「其余都保留」兜底卡。2026-12-31 核对：NAS `/vol1/@appdata/p115assistant` 已无「其余都保留」或 rule 配置文件，主配置也无 `rule` 字段，该项已过期。

## 2026-12-27 四次盘点：海报「已入库」口径与网盘媒体库错位

- [x] 根因：媒体库关联的 folder provider 扫描授权目录（/vol1/1000 整树），本地盘残留（data - other 顶层散落的 mp4）文件真实存在就被判「已入库」；但用户的网盘媒体库（p115assistant STRM 映射 → /vol1/1000/媒体库/Strm，飞牛影视扫此根）只有其中 5 部，34 部仅存在于本地盘。消费端（飞牛影视/网盘）看不到却标已入库。
- [x] 修复（用户拍板「以网盘媒体库为准」）：library_link 新增 media_roots 配置（网盘媒体库根）；media_roots 非空时扫描根与入库判定收窄——授权目录/显式媒体目录只保留落在根下的部分，folder 缓存行 path 不在根下判未入库（已转存网盘 Strm 根有对应的仍算）。设置页媒体库面板新增「网盘媒体库根」编辑 UI。新增回归 test_media_roots_narrows_in_library_scope。
- [x] 真机：media_roots=/vol1/1000/媒体库/Strm 配置后刷新，39 部中 6 部（Strm 根确有）保持已入库，33 部改未入库，与磁盘/Strm 实况完全一致。发布 1.3.7。

## 2026-12-28 JUY-996 刮削翻译链路跟踪（nfo 拒答标题与归档链路断点）

- [x] 根因 1（飞牛显示「抱歉，系统检测…敏感内容」）：Strm 目录 6+2 部 nfo 的 <title> 写入了旧版翻译的拒答文本——翻译缓存 v1/v2 修复前的坏行已被清理重译，但 p115 复制进 Strm 的 sidecar nfo 是坏版本定格副本，不会自愈。已用缓存里的正常译文重写 8 部 nfo（备份 Backups/20261228-0300/），全网盘媒体库拒答残留清零。另发现并修复 _lookup_cache 同版本主键命中不过 _refusal_reason 的防线缺口：scrape._translate 拿到译文后二次校验拒答，命中丢弃并告警（1.3.8 已热更）。
- [x] 根因 2（链路断点）：scrape conf archive=False（归档开关关闭）→ monitor 只刮不归档，JUY-996 文件留在 data - other（qB 保存位置），而 p115 upload 只监听 link/link - other → 不上传不生成 Strm。已开启 archive=True + archive_dir=link - other/成人库 + naming_template={actor}/{code}（对齐网盘既有结构）。JUY-996 手动移入 link - other/成人库/神宮寺ナオ/JUY-996 后 p15 自动上传并生成 JUY-996.strm（nfo 标题正确中文、无拒答）+ 补 poster.jpg。
- [x] 链路核查结论：下载→归档(hardlink)→p115 监听上传→115 网盘→Strm 生成→删除硬链接→飞牛影视扫 Strm 根，配置闭环无断点（archive 开关曾关闭是本次唯一断因）；海报缺失为 javbus 封面 URL 不在 imgproxy 白名单所致（单例，已手动补）。
- [x] 观察项：新归档命名 {actor}/{code} 与网盘已有条目结构一致；后续新下载完成自动归档→上传→Strm 全自动，无需手动干预。2026-12-31 用户确认收口，关闭观察项。

## 2026-12-28 飞牛条目元数据写回（fnos_repair 首次实战）

- [x] DASS-681/IPX-570 等报「无法加载」实为飞牛 FirstScan 条目元数据定格：nfo 修复后旧条目不会自动更新。经 p115assistant fnos_repair（POST /api/fnos_repair，root=/vol1/1000/媒体库/Strm/成人库，write=true）将本地 nfo 标题/简介与海报写回 11 个飞牛条目（备份 /vol1/@appdata/p115assistant/fnos_meta_backups/20261228-085331.json），inspect 复核 12 条标题全部为正常中文。
- [x] 经验：repair 先 upload_image 再 save_edit_detail，海报上传失败会连累标题不写——临时移走海报文件可单独写标题；JUY-996 的竖版海报（mllsh covers 大图、缩放后均一样）被飞牛 image/temp/upload 以 code=-4 拒绝（内容审核疑似），横版 fanart 可正常上传，暂以 fanart 顶海报位。
- [x] 观察项：JUY-996 竖版海报待飞牛接口放行后重跑 fnos_repair only_missing=true 即可补上。2026-12-31 用户确认海报问题已没问题，关闭本观察项。

## 2026-12-28 飞牛影视元数据兜底漏触发（上传后自动生成 STRM 链路）

- [x] 根因：`fnos_meta.auto_sync_bg` 只在 STRM 同步任务有 added/updated>0 时调度；而实际走「上传后自动生成 STRM」（upload_generate_strm=true），strm 由上传链路直接写，随后 STRM 同步每次都是 `[跳过]`，兜底从未运行，新片全靠飞牛首扫恰好读到本地 nfo，首扫错位就定格旧资料。
- [x] 修复：`server_misc._maybeAutoStrmForFile` 在生成 STRM 后延迟 45s 后台调 `auto_sync_bg([outDir])`（只扫本目录、幂等）；`fnos_meta.auto_sync_bg` 增加 retries/retry_delay，库里尚未扫到该条目时延后重试（默认 60s×2），避免过早兜底落空。
- [x] 验证：p115 回归 123 passed（新增 2 条链路契约+重试用例）；NAS 运行文件备份 Backups/20261228-0930/ 并 SHA-256 校验一致，restart_app 重启后 running、fnos_inspect 正常。新钩子在下一部新片上传时生效。

## 2026-12-28 SAME-061 实测：上传后自动 STRM 缺 sidecar（飞牛无海报/刮削）

- [x] 根因：`_maybeAutoStrmForFile` 上传后只写 .strm，随后 `upload_delete_source` 删掉本地归档硬链接及 sidecar；STRM 同步从 115 网盘回拉 sidecar 时，增量剪枝按父目录 uet 未变跳过新目录（日志「目录 扫 1/跳 6 文件 0、侧车下载 0 次」），导致本地 Strm 目录只有 .strm，飞牛首扫定格成「SAME-061.strm」、无海报无资料。
- [x] 修复：`server_misc._copyAutoStrmSidecars` 在生成 STRM 后、删源前就近复制同目录本地 sidecar（nfo/海报/字幕，受 strm_copy_sidecar 与 upload_include_sidecars 开关控制，幂等+越界防护）；随后再调 fnos_meta.auto_sync_bg 延迟兜底写回飞牛。新增 `test_upload_auto_strm_sidecars.py` 4 用例，p115 回归 127 passed。
- [x] SAME-061 补救与验证：全量 STRM 同步（mode=full, confirm_full=true, force_cleanup 未开）补齐 115 侧车；fnos_repair 写回飞牛条目（title+poster），inspect 复核标题为中文「SAME-061 如果你输了…」、posters 非空。部署前备份 Backups/20261228-1230/ 并校验 SHA-256，restart_app 后 running。

## 2026-12-28 飞牛影视媒体库不实时更新（补自动触发扫描）

- [x] 根因：飞牛影视不会实时感知 Strm 目录新增文件，需显式调用官方 `POST /v/api/v1/mdb/scan/{guid}` 才会入库；此前链路只写本地 strm+sidecar 并兜底写元数据，没有触发飞牛扫描，新片要等手动扫描。
- [x] 验证（PoC 真机）：用 fnos_meta 的 authx 签名 `GET /v/api/v1/mdb/list` 取到 6 个媒体库（成人库 guid 81434723…、dir_list=/vol1/1000/媒体库/Strm/成人库/）；`POST /v/api/v1/mdb/scan/{guid}` 带 `{"dir_list":[".../SAME-061/"]}` 返回 `code:0, data:true`。
- [x] 修复：`fnos_meta.scan_dirs(paths)` 按最长 dir_list 前缀匹配媒体库、按 guid 分组精确扫描受影响子目录（忽略 -14 Task duplicate）；`auto_sync_bg` 每轮先 scan_dirs 再等 5s 落库后 repair，库里尚无条目时延后重试。新增 3 条回归用例，p115 全量 129 passed。
- [x] 部署：备份 Backups/20261228-1245/ 并校验 SHA-256，restart_app 后 running。

## 2026-12-30 成人库 8 个 STRM NFO 拒答标题复发（115 云端坏侧车回灌）

- [x] 现象：8 个 NFO（IPX-850 / IPZZ-003 / PRED-769-C / JUL-665 / JUR-699 / IPX-570 / DASS-891 / DASS-681）`<title>` 又变为「抱歉，系统检测到您当前输入的信息存在敏感内容…」，mtime 2026-12-28 12:24；本地 bad 副本大小与 115 云端侧车逐一吻合。
- [x] 根因：12/28 全量 STRM 同步时 `_copySidecarFile` 仅按本地 size==云端 size 跳过，本地修复后 size 不同 → 从 115 云端重新下载旧拒答 NFO 覆盖本地；teaching 侧翻译缓存（10492 行）与 1.4.2 `_read_existing_nfo_zh` 均无拒答行，新刮削不会再产生拒答标题。
- [x] 修复：先备份 8 个坏 NFO 到 `WorkSpace/Nas/teaching/Backups/20261230-0300-refusal-repair/`（含 SHA256SUMS.bad），用 `20261228-0300/*.nfo.fixed` 修复本地 8 个 NFO；经用户确认后删除 115 云端 8 个对应坏侧车 NFO（`disk_delete` 返回已删除 8 项，云路径复查为空）；`fnos_repair` 写回飞牛影视，dry-run 13 条全部 `same`。
- [x] 验证：全 Strm 本地 NFO 拒答标题数 0；云端 8 个坏侧车路径 0；飞牛条目 dry-run `changed=0 failed=0`。
- [x] 后续加固：`server_strm_run._copySidecarFile` 下载 .nfo 后校验 `<title>` 拒答特征，命中则保留本地好版本并丢弃云端副本；部署见 `WorkSpace/Nas/p115assistant/Backups/20261230-0415-refusal-guard/`，新增 `test_strm_sidecar_refusal.py` 5 用例通过。
