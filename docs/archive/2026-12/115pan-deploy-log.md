# p115assistant 1.6.1 热更部署记录

时间：2026-12-02 13:56 – 15:25（+08:00）
执行：Ops（SSH `nas` = LittlePigeno@10.10.10.3:65322）

## 结果

**部署成功，1.6.1 已生效并验证通过。**

## 阶段 1｜备份

| 项 | 值 |
|---|---|
| 备份包 | `/vol1/1000/p115-backup-20261202-135623.tar.gz` |
| 大小 | 6,784,381 B（386 条目） |
| sha256 | `33d32bd73daa1fca9364f826bea208cb67d54264fcb28621dc7bb562eb1928f8` |
| config 单存 | `/vol1/1000/p115-config-backup-20261202-135623.json`（3,470 B） |

部署前指纹：191,555 / 34,013 / 15,494。

## 阶段 2｜暂存

`/vol1/1000/hotfix-tmp-20261202-135623/`，16 文件 sha256 与 `runtime-manifest.json` **16/16 对上**。
（产物目录内无 `checksums.txt`，改用 manifest 的 sha256 作校验源。）

## 阶段 3｜投递

- 回滚备份：`patches/backup/manual-20261202-135623/`（server 11 + www 3 = 14，另含 `current.json.bak`、`config.json.bak`）
- 16 文件覆盖完成；`patches/current.json` 写 `version=1.6.1`，`files` 6 项（4 变更 + 2 新增）

## 阶段 4｜投递后校验

| 文件 | 字节 |
|---|---|
| server/server.js | 238,473 ✅ |
| server/intent-ledger.js | 12,403 ✅ |
| server/shadow.js | 24,619 ✅ |

16/16 sha256 通过；5 个关键文件 `node --check` 通过；6 个相对 require 依赖齐全。

## 阶段 5｜配置

`strm_intent_max_entries = 5000` 写入，键数 31 → 32，JSON 合法。
`strm_reverse_delete` / `upload_generate_strm` / `strm_incremental` 未动。

## 阶段 6｜重启

- 受限免密 sudo 到位后，`sudo -n /usr/trim/bin/appcenter-cli status p115assistant` → `running`（不再 panic）
- `stop` → `[Info]Application [p115assistant] stop success`，status = stopped
- `start` → `Launching complete`，status = running
- 新 pid **1661027**（旧 65194 已退出）
- pid 文件 mtime **2026-12-02 15:24:02**（原为 Dec 1 04:11）

## 阶段 6.5｜属主修正

16 个文件（server 13 + www 3）统一 `root:root` + `744`。
`server/ledger.js`（9 月遗留，无人引用）保持原样未动。

## 阶段 7｜生效验证

| 项 | 结果 |
|---|---|
| `intents.resolve_failures` | **接口实读存在**（非静态）：`{"total":0,"by_reason":{},"last_at":0,"recent":[]}` |
| `intents.max_entries` | **5000**（配置生效） |
| `intents.ledger` | `strm_delete_intents.json` 106 B，15:24 新建 |
| HTTP | `/api/status` 200；根路径 404（无根路由，正常）；3667 监听 |
| 重启后 ERROR | **0**（基线 1 条为历史累积） |
| FileWatcher | 15:24:02 启动 |
| snapshot mtime | 15:24:32 → 15:24:42，**10 秒精确跳动**，2,388,338 B |
| tombstones | 2 B（空对象），随 snapshot 同步写入 |
| `strm_delete_status` | `running=true`，`snapshot_count=3003`，`interval_s=10` |

## 回滚方式（未使用）

```bash
cp -a /vol1/@appdata/p115assistant/patches/backup/manual-20261202-135623/server/*.js /vol1/@appcenter/p115assistant/server/
cp -a /vol1/@appdata/p115assistant/patches/backup/manual-20261202-135623/www/* /vol1/@appcenter/p115assistant/www/
cp -a /vol1/@appdata/p115assistant/patches/backup/manual-20261202-135623/current.json.bak /vol1/@appdata/p115assistant/patches/current.json
sudo -n /usr/trim/bin/appcenter-cli stop p115assistant
sudo -n /usr/trim/bin/appcenter-cli start p115assistant
```

回滚后指纹应为 191,555 / 34,013 / 15,494。新增的 `intent-ledger.js` / `shadow.js` 留着无害（旧代码不 require）。

## 备注

- 无 sudo 与受限免密 sudo 两次勘察中确认：该账号原有 `(ALL:ALL) ALL`（需密码）+ 一批 NOPASSWD 命令（docker / mv / cp / chown / chmod / rsync / find / stat / getfacl / setfacl）
- 该 NOPASSWD 组合等价于完整 root（`find -exec` 或 `cp` 覆盖 sudoers 即可提权），建议后续收敛
