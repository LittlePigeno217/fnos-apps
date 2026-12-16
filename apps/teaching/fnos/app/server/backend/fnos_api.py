"""飞牛开放网关 API 调用封装（后端专用）。

通过 Unix Socket 调 POST /api/v1/trimapp，读取环境变量 TRIM_API_TOKEN 鉴权。
⚠️ token 只在后端读取，绝不返回前端；每次调用都重新读环境变量（重注册/重装后会变）。
仅用于查询当前用户已授权给本应用的目录（trim.file.getUserAccessibleFolders）。
"""

import http.client
import json
import logging
import socket
from typing import List

logger = logging.getLogger(__name__)

_GATEWAY_SOCKET = "/var/run/trim_open_gateway_apiscope.socket"
_APP_NAME = "teaching"
_REQ = "trim.file.getUserAccessibleFolders"


class _UnixSocketConnection(http.client.HTTPConnection):
    """让 http.client 走 unix socket 而非 TCP。"""

    def __init__(self, sock_path: str, timeout: float):
        super().__init__("localhost", timeout=timeout)
        self._sock_path = sock_path

    def connect(self):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(self.timeout)
        s.connect(self._sock_path)
        self.sock = s


def get_user_accessible_folders(uid: int) -> List[str]:
    """查询当前用户授权给本应用的目录路径列表。

    :param uid: 当前用户 UID（来自网关注入的 x-trim-userid）。
    :return: 已授权目录路径字符串列表；失败返回空列表（不抛异常，前端可提示手动填写）。
    """
    token = ""
    try:
        import os

        token = (os.environ.get("TRIM_API_TOKEN") or "").strip()
    except Exception:  # noqa: BLE001
        pass
    if not token:
        logger.warning("[fnos_api] 缺少 TRIM_API_TOKEN，无法查询授权目录")
        return []

    body = json.dumps(
        {
            "reqId": "1",
            "req": _REQ,
            "appName": _APP_NAME,
            "data": {"uid": int(uid)},
        }
    )
    try:
        conn = _UnixSocketConnection(_GATEWAY_SOCKET, timeout=4.0)
        conn.request(
            "POST",
            "/api/v1/trimapp",
            body=body,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {token}",
                "Content-Length": str(len(body.encode("utf-8"))),
            },
        )
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8", "replace")
        conn.close()
        obj = json.loads(raw)
        if obj.get("code") != 0:
            logger.warning("[fnos_api] 网关返回错误：code=%s msg=%s", obj.get("code"), obj.get("msg"))
            return []
        paths = (obj.get("data") or {}).get("paths") or []
        return [str(p) for p in paths if p]
    except Exception as e:  # noqa: BLE001
        logger.warning("[fnos_api] 查询授权目录失败：%s", e)
        return []
