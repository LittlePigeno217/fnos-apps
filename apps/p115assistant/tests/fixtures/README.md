# NAS 影子实例验证夹具（p115assistant）

两个文件配合使用，**不联网、不改生产文件、零第三方依赖**：

| 文件 | 作用 |
| --- | --- |
| `hook.js` | `node --require` 的 preload 钩子，把 `client.js` 的对外上游方法换成脚本化假实现 |
| `mock115.js` | 纯内存 mock 上游，按环境变量产出“正常 / 限流 / 第 N 次后限流”三种场景 |

`hook.js` 只在**显式 preload 且 `P115_MOCK_MODE` 非空**时生效；不 preload 时
同名模块根本不会被加载，行为与平时完全一致。注入的异常是 `client.js` 自己导出的
`U115AccessLimitError`（真类），不是同名假货。

## 1. 场景与环境变量

| `P115_MOCK_MODE` | 行为 |
| --- | --- |
| `ok`（默认） | 目录列表返回 2 个 `lab-*.mkv`，上传/建目录成功 |
| `limit` | 每次调用抛 `U115AccessLimitError("已达到当前访问上限")` |
| `429` | 每次调用抛 429 文案的 `U115AccessLimitError` |
| `limit_after` | 前 N 次成功，第 N+1 次起限流；N 由 `P115_MOCK_AFTER_N` 指定（默认 1，按方法各自计数） |

`P115_MOCK_LAYER` 选择注入层（默认 `methods`）：

| 值 | 行为 |
| --- | --- |
| `methods`（默认） | 直接替换 `getDirList` 等 5 个对外方法，P0 用例用 |
| `http` | 只替换最底层 `_httpJson`，真实 client 的鉴权、分页、429 重试、共享限流状态全部生效；P1 接线用例用 |

可选 `P115_CLIENT_PATH=<abs>` 覆盖 `client.js` 路径（默认按夹具位置
`tests/fixtures/hook.js` → `../../fnos/app/server/client.js` 解析）。

## 2. 开发机用法

```bash
cd apps/p115assistant

# 正常场景：目录列表 2 个文件
node -e 'const c=require("./fnos/app/server/client");
  new c.U115Client({}).getDirList("0").then(x=>console.log(x.length))' \
  # 不带 preload 时走真实网络，仅用于确认“未注入”

# preload + 限流
NODE_OPTIONS="--require $PWD/tests/fixtures/hook.js" P115_MOCK_MODE=limit \
node -e 'const c=require("./fnos/app/server/client");
  new c.U115Client({}).getDirList("0").then(()=>console.log("no-error")).catch(e=>
    console.log(e instanceof c.U115AccessLimitError, e.message))'
# 预期：true 已达到当前访问上限

# 第 2 次起限流
NODE_OPTIONS="--require $PWD/tests/fixtures/hook.js" \
P115_MOCK_MODE=limit_after P115_MOCK_AFTER_N=1 \
node -e 'const c=require("./fnos/app/server/client"); const cl=new c.U115Client({});
  (async()=>{for(let i=0;i<2;i++){try{const x=await cl.getDirList("0");
    console.log("ok",x.length)}catch(e){console.log("limit",e.message)}}})()'
# 预期：ok 2 / limit 已达到当前访问上限
```

自检（3 场景 + 无 preload 对照）：

```bash
node --test tests/fixtures/selftest.test.js
```

## 3. NAS 影子目录用法

生产目录一个字节不动；把应用**复制**到 `/tmp` 下的影子目录再注入：

```bash
LAB=/tmp/p115lab
mkdir -p "$LAB/data" "$LAB/media/src" "$LAB/media/out"
cp -a /usr/trim/www/apps/p115assistant "$LAB/app"   # 只复制，不改原件

NODE_OPTIONS="--require $LAB/app/tests/fixtures/hook.js" \
P115_MOCK_MODE=limit \
TRIM_APPDEST="$LAB/app" TRIM_PKGVAR="$LAB/data" \
node "$LAB/app/server/main.js" --data "$LAB/data" --log "$LAB/app.log" &
```

`--require` 只作用于这一个进程，生产进程不知道夹具存在。用完删掉 `$LAB` 即可。

## 4. 该断言哪些字段

| 现象 | 字段 / 日志 | 修好的判据 |
| --- | --- | --- |
| A 风控中止上传 | 历史条目 `type=upload` 的 `ok`、`detail` | `ok:false`，`detail` 含「风控冷却中止（本轮未完成）」 |
| B 同步撞限流 | `strm` 任务 `job.state`、`errors`、历史 `ok` | `state:"error"`、`errors≥1`、历史 `ok:false` |
| C 冷却期同步 | 日志 WARN | 出现「未发起…延后补跑一次」，冷却结束后确有 1 次补跑 |
| D 取消上传不连坐同步 | STRM 本轮 `added`/`removed` | 扫描照常写 `.strm`，旧 `.strm` 不被误清（`removed=0`） |
| 注入是否生效 | `upload_status` 的 `risk.limited` | 限流后 `limited:true`，复位后 70s 内自动转 `false` |

> **先证注入再谈现象**：如果报错是 `ECONNREFUSED`/超时而不是
> `U115AccessLimitError`，说明注入无效，本轮结论作废，不要往下看。

## 5. 局限

- 只替换 `getDirList` / `ensureRemoteDir` / `uploadFile` / `getItem` /
  `getItemById` 五个对外方法；底层 HTTP、上传分片、取链等仍走真实实现。
  验证 A/B/C/D 足够，但**不能**用来验真实上传带宽/分片重试。
- mock 的目录项是 Open 形状 `{n,pc,s,fid}`（无 `fc`，按文件处理）；不覆盖
  多层目录、秒传、风控渐变等复杂场景。
- 计数按方法各自累计；多映射并发时“第 N 次”是全局口径，需自行设大 N 或分进程。
- 仅用于本地/影子实例，**禁止**指向真实账号或真实 115 域名。
