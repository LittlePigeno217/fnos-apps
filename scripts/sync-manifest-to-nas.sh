#!/bin/bash
# 一键同步热更清单（runtime-manifest.json）到 NAS 真机。
# 修复「代码已升版本、但安装根 manifest 没同步 → 设置页关于显示旧版本」的问题。
#
# 用法:
#   ./scripts/sync-manifest-to-nas.sh [app]     默认 p115assistant
#   ./scripts/sync-manifest-to-nas.sh checkin
#
# 流程:
#   1. 校验仓库清单新鲜（gen_runtime_manifest.py --check），防止同步过期清单
#   2. 备份真机旧 manifest（真机 .bak + 本地 WorkSpace/Nas/<app>/Backups/<TS>）
#   3. scp 新 manifest 到真机安装根，两端 sha256 核对
#   4. 真机自检：按清单校验全部文件 sha + 打印实际 build_label
#   5. 不重启：_buildInfo() 每次请求实时读 manifest，覆盖即生效
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; NC='\033[0m'
info()  { echo -e "${GREEN}[INFO]${NC} $1"; }
warn()  { echo -e "${YELLOW}[WARN]${NC} $1"; }
error() { echo -e "${RED}[ERROR]${NC} $1" >&2; exit 1; }

SLUG="${1:-p115assistant}"
SSH_ALIAS="${NAS_SSH_ALIAS:-nas}"
INSTALL_ROOT="/vol1/@appcenter/${SLUG}"
NODE="/vol1/@appcenter/nodejs_v24/bin/node"
LOCAL_MANIFEST="${REPO_ROOT}/apps/${SLUG}/runtime-manifest.json"
REMOTE_MANIFEST="${INSTALL_ROOT}/runtime-manifest.json"
TS="$(date +%Y%m%d_%H%M%S)"

usage() {
  cat <<'EOF'
用法: ./scripts/sync-manifest-to-nas.sh [app]
  app  应用 slug（默认 p115assistant，如 checkin）
环境变量: NAS_SSH_ALIAS  SSH 别名（默认 nas）
EOF
}
[ "${1:-}" = "-h" ] || [ "${1:-}" = "--help" ] && { usage; exit 0; }

[ -f "$LOCAL_MANIFEST" ] || error "本地清单不存在: $LOCAL_MANIFEST"
command -v python3 >/dev/null || error "需要 python3"

# 1. 校验仓库清单新鲜
info "校验仓库清单与 VERSION/源码一致 ..."
python3 "${SCRIPT_DIR}/gen_runtime_manifest.py" --app "$SLUG" --check || \
  error "仓库清单过期，请先运行: python3 scripts/gen_runtime_manifest.py --app ${SLUG} $(cat "${REPO_ROOT}/apps/${SLUG}/VERSION")"

VERSION="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["version"])' "$LOCAL_MANIFEST")"
COMMIT="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("commit",""))' "$LOCAL_MANIFEST")"
info "目标版本: v${VERSION} · ${COMMIT}"

# 连通性 + 安装根存在
ssh "$SSH_ALIAS" "test -f '$REMOTE_MANIFEST'" || error "真机清单不可读: $REMOTE_MANIFEST（检查 SSH 别名/安装路径）"

# 2. 备份
BACKUP_DIR="${HOME}/WorkSpace/Nas/${SLUG}/Backups/${TS}"
mkdir -p "$BACKUP_DIR"
ssh "$SSH_ALIAS" "cp -p '$REMOTE_MANIFEST' '${REMOTE_MANIFEST}.bak-before-sync-${TS}'"
scp -q "${SSH_ALIAS}:${REMOTE_MANIFEST}" "${BACKUP_DIR}/runtime-manifest.json.OLD" || \
  scp -q "${SSH_ALIAS}:${REMOTE_MANIFEST}" "${BACKUP_DIR}/runtime-manifest.json.OLD"
info "旧清单已备份: 真机 .bak-before-sync-${TS} + ${BACKUP_DIR}"

# 3. 覆盖 + sha 核对
scp -q "$LOCAL_MANIFEST" "${SSH_ALIAS}:${REMOTE_MANIFEST}"
ssh "$SSH_ALIAS" "chmod 644 '$REMOTE_MANIFEST'"
LOCAL_SHA="$(sha256sum "$LOCAL_MANIFEST" | cut -c1-16)"
REMOTE_SHA="$(ssh "$SSH_ALIAS" "sha256sum '$REMOTE_MANIFEST' | cut -c1-16")"
[ "$LOCAL_SHA" = "$REMOTE_SHA" ] || error "manifest sha 不一致: 本地=$LOCAL_SHA 真机=$REMOTE_SHA"
info "manifest 已同步，sha=${LOCAL_SHA}（两端一致）"

# 4. 真机自检（一个临时 node 脚本：校验全部文件 + 打印 build_label）
VERIFY="/tmp/_p115_sync_verify_${TS}.js"
cat > "${BACKUP_DIR}/_verify.js" <<'EOS'
const fs = require("fs"), crypto = require("crypto"), path = require("path");
const root = process.argv[2];
const mf = JSON.parse(fs.readFileSync(path.join(root, "runtime-manifest.json"), "utf8"));
let bad = [];
for (const [rel, info] of Object.entries(mf.files || {})) {
  let actual = "MISSING";
  try { actual = crypto.createHash("sha256").update(fs.readFileSync(path.join(root, rel))).digest("hex"); } catch (e) {}
  if (actual !== info.sha256) bad.push(rel + "(清单=" + info.sha256.slice(0, 12) + ",真机=" + actual.slice(0, 12) + ")");
}
const commit = String(mf.commit || "").trim(), version = String(mf.version || "").trim();
const label = commit ? (version ? ("v" + version + " · " + commit) : commit) : "";
console.log("BUILD_LABEL=" + label);
console.log("TOTAL_BAD=" + bad.length);
bad.forEach((b) => console.log("MISMATCH|" + b));
EOS
scp -q "${BACKUP_DIR}/_verify.js" "${SSH_ALIAS}:${VERIFY}"
VERIFY_OUT="$(ssh "$SSH_ALIAS" "${NODE} '${VERIFY}' '${INSTALL_ROOT}'")"
ssh "$SSH_ALIAS" "rm -f '$VERIFY'" || true
echo "$VERIFY_OUT"

BUILD_LABEL="$(echo "$VERIFY_OUT" | sed -n 's/^BUILD_LABEL=//p')"
TOTAL_BAD="$(echo "$VERIFY_OUT" | sed -n 's/^TOTAL_BAD=//p')"
if [ "$BUILD_LABEL" != "v${VERSION} · ${COMMIT}" ]; then
  warn "真机 build_label 与目标不一致: $BUILD_LABEL"
fi
if [ "${TOTAL_BAD:-0}" != "0" ]; then
  warn "有 ${TOTAL_BAD} 个代码文件与清单不一致（需单独 scp 并重启），详见上面 MISMATCH 行"
else
  info "全部文件校验一致 ✓"
fi

info "完成。真机关于页版本应为: ${BUILD_LABEL}。manifest 实时生效，无需重启；若有 MISMATCH 代码文件则需另行部署+重启。"
