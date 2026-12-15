"""qBittorrent WebUI API 客户端（最小实现）。

设计要点：
- 只依赖 httpx；会话 cookie 存内存，不落盘。
- 密码只出现在登录请求体里，任何异常/错误文案都不带密码。
- 所有方法返回 (结果, 提示)，不向上抛异常，方便路由层直接映射。
"""

from __future__ import annotations

import httpx

USER_AGENT = "avhelper/1.0"
DEFAULT_TIMEOUT = 15


class QBClient:
    """qBittorrent WebUI 客户端。"""

    def __init__(self, host: str, username: str = "", password: str = "", timeout: int = 15):
        self.host = str(host or "").rstrip("/")
        self.username = username or ""
        self.password = password or ""
        self.timeout = timeout or DEFAULT_TIMEOUT
        self._client = httpx.Client(
            base_url=self.host,
            timeout=self.timeout,
            follow_redirects=False,
            headers={"User-Agent": USER_AGENT, "Referer": self.host or ""},
        )

    # ── 基础 ──────────────────────────────────────────────────────────────

    def _url(self, path: str) -> str:
        return f"/api/v2/{path.lstrip('/')}"

    def _error(self, exc: Exception) -> str:
        # 只暴露异常类型，避免把含密码的 URL/文本带出来
        return f"请求异常：{type(exc).__name__}"

    def close(self) -> None:
        try:
            self._client.close()
        except Exception:  # noqa: BLE001
            pass

    # ── 业务 ──────────────────────────────────────────────────────────────

    def login(self):
        """登录，成功后会话 cookie 由 httpx.Client 自动保存。返回 (ok, message)。"""
        if not self.host:
            return False, "未配置下载器地址"
        if not self.username:
            return True, "未配置账号，跳过登录"
        try:
            resp = self._client.post(
                self._url("auth/login"),
                data={"username": self.username, "password": self.password},
            )
        except Exception as exc:  # noqa: BLE001
            return False, f"登录失败：{self._error(exc)}"
        if resp.status_code >= 400:
            return False, f"登录失败：HTTP {resp.status_code}"
        text = resp.text or ""
        if "Fails" in text:
            return False, "登录失败：账号或密码错误"
        if "banned" in text.lower():
            return False, "登录失败：IP 已被临时封禁"
        return True, "登录成功"

    def add_url(self, url: str, save_path: str | None = None, category: str | None = None):
        """用 URL（磁力/直链）添加种子，返回 (ok, message, torrent_hash)。

        参数必须放 form body，拼在 query 上 qB 会返回 Fails.
        """
        if not str(url or "").strip():
            return False, "下载地址为空", ""
        fields = {"urls": str(url).strip()}
        if save_path:
            fields["savepath"] = str(save_path)
        if category:
            fields["category"] = str(category)
        try:
            resp = self._client.post(self._url("torrents/add"), data=fields)
        except Exception as exc:  # noqa: BLE001
            return False, self._error(exc), ""
        if resp.status_code >= 400:
            return False, f"添加失败：HTTP {resp.status_code}", ""
        text = (resp.text or "").strip()
        if "Fails" in text:
            return False, "qB 拒绝：种子可能已存在或格式错误", ""
        torrent_hash = ""
        # 新版 qB 返回 JSON（{"added_torrent_ids": [...]}），老版返回 "Ok."
        try:
            data = resp.json()
        except Exception:  # noqa: BLE001
            data = None
        if isinstance(data, dict):
            ids = data.get("added_torrent_ids") or data.get("added_torrent_id")
            if isinstance(ids, list) and ids:
                torrent_hash = str(ids[0])
            elif isinstance(ids, str):
                torrent_hash = ids
        return True, "已提交下载", torrent_hash

    def tasks(self) -> list[dict]:
        """取种子列表，映射成统一结构；失败返回空列表。"""
        try:
            resp = self._client.get(self._url("torrents/info"))
        except Exception:  # noqa: BLE001
            return []
        if resp.status_code >= 400:
            return []
        try:
            rows = resp.json()
        except Exception:  # noqa: BLE001
            return []
        if not isinstance(rows, list):
            return []
        out = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            try:
                progress = float(row.get("progress") or 0.0)
            except (TypeError, ValueError):
                progress = 0.0
            out.append(
                {
                    "hash": str(row.get("hash") or ""),
                    "name": str(row.get("name") or ""),
                    "state": str(row.get("state") or ""),
                    "progress": progress,
                    "size": int(row.get("size") or 0),
                    "downloaded": int(row.get("downloaded") or 0),
                    "save_path": str(row.get("save_path") or ""),
                }
            )
        return out
