"""审计 P2 低风险修复回归（后端 B 组）：图片代理白名单加固。

全部离线，不访问外网。凭据均为虚构值。
"""

import unittest
from unittest import mock

from _helpers import TempDirMixin  # noqa: F401 - 先把 server 目录加入 sys.path

from backend.services import imgproxy


class ImgproxyWhitelistTests(unittest.TestCase):
    """P2-3：标签边界 + 通用域路径前缀 + 解析 IP 拒绝。"""

    def test_label_boundary_blocks_suffix_confusion(self):
        # evilraw.githubusercontent.com 不得冒充白名单域
        self.assertFalse(imgproxy._host_matches(
            "evilraw.githubusercontent.com", "raw.githubusercontent.com"))
        self.assertTrue(imgproxy._host_matches(
            "x.raw.githubusercontent.com", "raw.githubusercontent.com"))
        self.assertTrue(imgproxy._host_matches(
            "raw.githubusercontent.com", "raw.githubusercontent.com"))

    def test_generic_host_path_prefix_enforced(self):
        # 本仓库图片路径放行
        self.assertTrue(imgproxy.is_allowed(
            "https://raw.githubusercontent.com/LittlePigeno217/fnos-apps/main/a.jpg"))
        # 任意仓库 / 非图片扩展名拒绝
        self.assertFalse(imgproxy.is_allowed(
            "https://raw.githubusercontent.com/evil/other/secret.txt"))
        self.assertFalse(imgproxy.is_allowed(
            "https://raw.githubusercontent.com/LittlePigeno217/fnos-apps/main/x.exe"))
        # ../ 穿越前缀拒绝
        self.assertFalse(imgproxy.is_allowed(
            "https://raw.githubusercontent.com/LittlePigeno217/fnos-apps/../../evil/a.jpg"))

    def test_unknown_generic_host_rejects_all_paths(self):
        # 未列入的通用域一律拒绝
        self.assertFalse(imgproxy.is_allowed("https://evil-cdn.example.com/a.jpg"))

    def test_resolve_rejects_only_non_literal_private(self):
        # 字面 IP 跳过 DNS 校验（交回白名单），避免破坏本地测试/内网图床
        self.assertFalse(imgproxy._resolve_rejects("127.0.0.1"))
        self.assertFalse(imgproxy._resolve_rejects("10.0.0.5"))
        # 域名解析到私网 → 拒绝
        with mock.patch.object(imgproxy.socket, "getaddrinfo", return_value=[
            (2, 1, 6, "", ("127.0.0.1", 80)),
        ]):
            self.assertTrue(imgproxy._resolve_rejects("evil.example.com"))
        # 域名解析到公网 → 放行
        with mock.patch.object(imgproxy.socket, "getaddrinfo", return_value=[
            (2, 1, 6, "", ("8.8.8.8", 80)),
        ]):
            self.assertFalse(imgproxy._resolve_rejects("good.example.com"))
        # 解析失败 → 放行（让 urllib 自己报错，不误伤）
        with mock.patch.object(imgproxy.socket, "getaddrinfo", side_effect=OSError("dns down")):
            self.assertFalse(imgproxy._resolve_rejects("down.example.com"))


if __name__ == "__main__":
    unittest.main()
