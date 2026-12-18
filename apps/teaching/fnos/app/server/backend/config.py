"""配置读取（环境变量 + 文件）。"""

import os
import secrets
from pathlib import Path
from typing import Any, Dict, List

BASE_DIR = Path(__file__).resolve().parent.parent
# fnOS 运行时：主线程在导入 backend 前设置 TEACHING_DATA_DIR（指向 /vol1/@appdata/teaching）。
# 原版独立服务的 DATA_DIR 环境变量继续兼容；两者都没有时回落到原逻辑。
DATA_DIR = Path(
    os.environ.get("TEACHING_DATA_DIR")
    or os.environ.get("DATA_DIR")
    or str(BASE_DIR / "data")
)
DATA_DIR.mkdir(parents=True, exist_ok=True)

# 数据库
DB_PATH = str(DATA_DIR / "teaching.db")

from .services.cache import image_root as _image_root

# 图片缓存跟随应用内设置的缓存目录（runtime 启动时会再按规则刷新一次）。
# 测试环境没设任何数据目录环境变量时，沿用 BASE_DIR/data 避免误写 /app/data。
if os.environ.get("CACHE_ROOT") or os.environ.get("TEACHING_DATA_DIR") or os.environ.get("DATA_DIR"):
    IMAGE_DIR = _image_root()
else:
    IMAGE_DIR = DATA_DIR / "images"
IMAGE_DIR.mkdir(parents=True, exist_ok=True)

# 认证 token（服务自己的登录）
AUTH_TOKEN = os.environ.get("AUTH_TOKEN", "")

# qBittorrent（可选）
#
# ⚠️ 2026-12-12 新增：让 compose 能直接配好下载器。
# 这组变量的真实作用见 services/downloader_sync.py ——
# 启动时若 QB_HOST 有值，会把它们**同步进** data/teaching.db 的
# downloaders 表（密码经 secretbox 加密）。表才是运行时的唯一来源。
#
# 留空 QB_HOST = 不动数据库，沿用界面里配的下载器（老行为）。
QB_HOST = os.environ.get("QB_HOST", "")
QB_USERNAME = os.environ.get("QB_USERNAME", "")
QB_PASSWORD = os.environ.get("QB_PASSWORD", "")
QB_NAME = os.environ.get("QB_NAME", "QB")

# 代理（可选）
HTTP_PROXY = os.environ.get("HTTP_PROXY_URL", "")

# 服务
HOST = os.environ.get("HOST", "0.0.0.0")
PORT = int(os.environ.get("PORT", "8000"))
LOG_LEVEL = os.environ.get("LOG_LEVEL", "INFO")

# 版本
#
# ⚠️ 2026-12-09 加构建时间戳。
# 原来固定 "1.0.0"，用户没法判断自己看的是新版还是缓存旧版
# （排查「刮削面板看不到归档方式」时就卡在这）。
# 现在版本号形如 1.0.0+20261209-1930，改完刷新页面看一眼「关于」就知道。
_BUILD_STAMP = os.environ.get("BUILD_STAMP", "")
# fnOS 功能版本以 server/version.py 为唯一来源，避免「关于/设置」页长期显示
# 原版独立服务的 1.0.0 固定值；测试环境没把 server/ 放进 sys.path 时回退原值。
try:
    from version import VERSION as _APP_VERSION
except Exception:  # pragma: no cover - 仅离线导入兜底
    _APP_VERSION = "1.0.0"
VERSION = _APP_VERSION + (f"+{_BUILD_STAMP}" if _BUILD_STAMP else "")


def token_file_path() -> Path:
    """token 文件位置：优先 DATA_DIR/auth_token（fnOS 主入口生成），兼容原 auth_token.txt。"""
    primary = DATA_DIR / "auth_token"
    if primary.exists():
        return primary
    legacy = DATA_DIR / "auth_token.txt"
    if legacy.exists():
        return legacy
    return primary


def ensure_auth_token() -> str:
    """
    确保有认证 token。没有则生成并落盘。

    token 存 DATA_DIR/auth_token（兼容旧 auth_token.txt），权限 600。
    """
    global AUTH_TOKEN
    if AUTH_TOKEN:
        return AUTH_TOKEN

    token_file = token_file_path()
    if token_file.exists():
        try:
            AUTH_TOKEN = token_file.read_text().strip()
            if AUTH_TOKEN:
                return AUTH_TOKEN
        except Exception:
            pass

    AUTH_TOKEN = secrets.token_urlsafe(32)
    try:
        token_file.parent.mkdir(parents=True, exist_ok=True)
        token_file.write_text(AUTH_TOKEN)
        os.chmod(token_file, 0o600)
    except Exception:
        pass
    return AUTH_TOKEN
