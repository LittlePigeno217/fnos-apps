#!/usr/bin/env bash
# 真机端到端回归：旧客户端 1.3.8 -> 主清单 1.3.9 过渡 -> latest 1.4.3
# 用法：bash apps/teaching/tests/real_device/hotfix_chain_regression.sh [nas-host]
# 前置：本机可 ssh <host>；NAS 上 teaching 处于 1.4.3 且 GitHub 主清单为 1.3.9 过渡清单。
set -euo pipefail

HOST="${1:-nas}"
APP_DIR="/vol1/@appcenter/teaching"
DATA_DIR="/vol1/@appdata/teaching"
SOCK="$APP_DIR/app.sock"
HDRS='-H "x-trim-userid: 1000" -H "x-trim-isadmin: true"'
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
LEGACY_REF="${LEGACY_REF:-b08bba4}"
BACKUP_ROOT="${BACKUP_ROOT:-$HOME/WorkSpace/Nas/teaching/Backups}"
TS="$(date +%Y%m%d-%H%M%S)"
BACKUP="$BACKUP_ROOT/$TS"
mkdir -p "$BACKUP"

API() { ssh "$HOST" "curl -s --unix-socket '$SOCK' $HDRS 'http://localhost$1'"; }
API_POST() { ssh "$HOST" "curl -s -X POST --unix-socket '$SOCK' $HDRS -H 'Content-Type: application/json' 'http://localhost$1' -d '{}'" || true; }
wait_health() {
  for _ in $(seq 1 20); do
    if API '/api/health' 2>/dev/null | python3 -c 'import json,sys; json.load(sys.stdin)' 2>/dev/null; then
      return 0
    fi
    sleep 2
  done
  echo "健康检查超时" >&2
  return 1
}
REMOTE() { ssh "$HOST" "$1"; }
PULL() { REMOTE "cat '$2'" > "$BACKUP/$1"; }
PUSH() { REMOTE "cat > '$2'" < "$1"; }

status=0
cleanup() {
  if [ "$status" -ne 0 ]; then
    echo "== 回归失败，正在恢复 $BACKUP ==" >&2
    PUSH "$BACKUP/hotfix.py" "$APP_DIR/server/hotfix.py" || true
    PUSH "$BACKUP/version.py" "$APP_DIR/server/version.py" || true
    PUSH "$BACKUP/runtime-manifest.json" "$DATA_DIR/runtime-manifest.json" || true
    PUSH "$BACKUP/hotfix-restart.json" "$DATA_DIR/hotfix-restart.json" || true
    if [ -f "$BACKUP/javdb" ]; then
      PUSH "$BACKUP/javdb" "$APP_DIR/server/bin/javdb" || true
    fi
    REMOTE "printf '{\"state\":\"pending\",\"version\":\"1.4.3\"}\n' > '$DATA_DIR/hotfix-restart.json'; curl -s -X POST --unix-socket '$SOCK' $HDRS -H 'Content-Type: application/json' 'http://localhost/api/update/restart' -d '{}'" >/dev/null || true
    wait_health || true
  fi
}
trap 'status=$?; cleanup' EXIT

echo "== 0. 备份 NAS 当前运行文件到 $BACKUP =="
PULL hotfix.py "$APP_DIR/server/hotfix.py"
PULL version.py "$APP_DIR/server/version.py"
PULL runtime-manifest.json "$DATA_DIR/runtime-manifest.json"
PULL hotfix-restart.json "$DATA_DIR/hotfix-restart.json"
PULL javdb "$APP_DIR/server/bin/javdb"
(cd "$BACKUP" && sha256sum hotfix.py version.py runtime-manifest.json hotfix-restart.json javdb > SHA256SUMS)
REMOTE "sha256sum '$APP_DIR/server/hotfix.py' '$APP_DIR/server/version.py' '$DATA_DIR/runtime-manifest.json' '$DATA_DIR/hotfix-restart.json' '$APP_DIR/server/bin/javdb'" \
  | awk '{print $1"  "$2}' > "$BACKUP/NAS-SHA256SUMS"
echo "备份完成，SHA-256 已记录"

echo "== 1. 构造 1.3.8 旧客户端（并移走 18MB CLI 以强制第二阶段下载）=="
git -C "$REPO" show "$LEGACY_REF:apps/teaching/fnos/app/server/hotfix.py" > "$BACKUP/stage-hotfix.py"
git -C "$REPO" show "$LEGACY_REF:apps/teaching/fnos/app/server/version.py" > "$BACKUP/stage-version.py"
git -C "$REPO" show "$LEGACY_REF:apps/teaching/runtime-manifest.json" > "$BACKUP/stage-manifest.json"
PUSH "$BACKUP/stage-hotfix.py" "$APP_DIR/server/hotfix.py"
PUSH "$BACKUP/stage-version.py" "$APP_DIR/server/version.py"
PUSH "$BACKUP/stage-manifest.json" "$DATA_DIR/runtime-manifest.json"
REMOTE "rm -f '$APP_DIR/server/bin/javdb'; printf '{\"state\":\"pending\",\"version\":\"1.3.8\"}\n' > '$DATA_DIR/hotfix-restart.json'"
API_POST '/api/update/restart' >/dev/null
sleep 3
wait_health >/dev/null
API '/api/update/check' | python3 -c '
import json,sys
d=json.load(sys.stdin)["data"]
assert d["current_version"]=="1.3.8" and d["remote_version"]=="1.3.9" and not d["up_to_date"], d
print("1.3.8 识别主清单 1.3.9，变更文件:", [i["rel"] for i in d["changed"]])'

echo "== 2. 第一次应用：1.3.8 -> 1.3.9 过渡清单（旧客户端 8MB 上限）=="
API_POST '/api/update/apply'
sleep 3
wait_health >/dev/null
API '/api/update/check' | python3 -c '
import json,sys
d=json.load(sys.stdin)["data"]
assert d["current_version"]=="1.4.3" and d["remote_version"]=="1.4.3" and not d["up_to_date"], d
assert [i["rel"] for i in d["changed"]]==["server/bin/javdb"], d
print("过渡完成：版本自愈 1.4.3，待下载 latest 大文件:", d["changed"])'

echo "== 3. 第二次应用：1.3.9 过渡 -> latest 1.4.3（18MB CLI）=="
API_POST '/api/update/apply'
sleep 3
wait_health >/dev/null
API '/api/health' | python3 -c '
import json,sys
d=json.load(sys.stdin)["data"]
assert d["version"]=="1.4.3" and d["applied_version"]=="1.4.3", d
print("健康检查通过:", d["version"])'
API '/api/update/check' | python3 -c '
import json,sys
d=json.load(sys.stdin)["data"]
assert d["up_to_date"] and d["changed"]==[] and d["remote_version"]=="1.4.3", d
print("latest 已一致:", d["current_version"])'
REMOTE "sha256sum '$APP_DIR/server/bin/javdb' '$APP_DIR/server/hotfix.py' '$APP_DIR/server/version.py'; cat '$DATA_DIR/runtime-manifest.json'" \
  | python3 -c '
import json,sys
lines=sys.stdin.read().strip().splitlines()
hashes=dict((p, h) for h,p in (l.split() for l in lines[:3]))
manifest=json.loads("\n".join(lines[3:]))
assert manifest["version"]=="1.4.3", manifest["version"]
for rel,sha in hashes.items():
    suffix=rel.split("/teaching/",1)[1]
    assert manifest["files"][suffix]["sha256"]==sha, suffix
print("全部关键文件 SHA-256 与 latest 清单一致")'
echo "== 真机双阶段热更回归通过 =="
