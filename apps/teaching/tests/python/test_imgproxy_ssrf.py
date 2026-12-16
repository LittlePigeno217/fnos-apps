"""图片代理 SSRF 防护：重定向必须逐跳过白名单，最终 host 也要复核。

全部离线：只在 127.0.0.1 / 127.0.0.2 起本地 HTTP 服务，不访问外网。
"""

import http.server
import os
import tempfile
import threading
import unittest
from unittest import mock

from _helpers import TempDirMixin  # noqa: F401 - 先把 server 目录加入 sys.path

from backend.services import imgproxy

#: 足够大的 PNG（魔数正确 → is_plain_image 为真，不会被 unwrap 当 XOR 包装）
PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + bytes(range(256)) * 8


class _QuietHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_args):  # 静音
        pass


def _serve(host: str, routes: dict):
    """起临时 HTTP 服务。routes: path → (status, headers, body)。"""

    class Handler(_QuietHandler):
        def do_GET(self):  # noqa: N802
            path = self.path.split("?", 1)[0]
            status, headers, body = routes.get(path, (404, {}, b""))
            self.send_response(status)
            for k, v in headers.items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = http.server.ThreadingHTTPServer((host, 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def shutdown():
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    return f"http://{host}:{server.server_address[1]}", shutdown


class ImgproxySsrfTests(TempDirMixin):
    def setUp(self):
        super().setUp()
        # 应用数据 / 缓存都落到临时目录，不碰真实数据
        env = {
            "TEACHING_DATA": self.tmp,
            "TEACHING_DATA_DIR": self.tmp,
            "CACHE_ROOT": self.tmp,
        }
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)

        # 只在本测试内放开 127.0.0.1，结束后恢复，避免污染全局白名单
        imgproxy.ALLOWED_HOSTS.add("127.0.0.1")
        self.addCleanup(imgproxy.ALLOWED_HOSTS.discard, "127.0.0.1")

        # 内存缓存清空，避免用例间串味
        imgproxy._cache.clear()
        self.addCleanup(imgproxy._cache.clear)

        self._shutdowns = []

    def tearDown(self):
        for fn in self._shutdowns:
            fn()
        super().tearDown()

    def _serve(self, host, routes):
        base, shutdown = _serve(host, routes)
        self._shutdowns.append(shutdown)
        return base

    def test_redirect_to_non_whitelisted_host_blocked(self):
        # 重定向目标用 127.0.0.2（不在白名单），并记录是否真的被请求过
        target_hits = []

        class HitHandler(_QuietHandler):
            def do_GET(self):  # noqa: N802
                target_hits.append(self.path)
                body = b"SECRET-BODY"
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        target = http.server.ThreadingHTTPServer(("127.0.0.2", 0), HitHandler)
        t = threading.Thread(target=target.serve_forever, daemon=True)
        t.start()

        def stop_target():
            target.shutdown()
            target.server_close()
            t.join(timeout=5)

        self._shutdowns.append(stop_target)
        target_url = f"http://127.0.0.2:{target.server_address[1]}/secret"

        base = self._serve("127.0.0.1", {
            "/redir": (302, {"Location": target_url}, b""),
        })

        data, ctype, err = imgproxy.fetch(f"{base}/redir")

        self.assertIsNone(data)
        self.assertEqual(ctype, "")
        self.assertIn("403", err)
        # 关键断言：重定向目标一次都没被请求，最终 body 没被读到
        self.assertEqual(target_hits, [])

    def test_redirect_within_whitelist_allowed(self):
        base = self._serve("127.0.0.1", {
            "/redir": (302, {"Location": "/image.png"}, b""),
            "/image.png": (200, {"Content-Type": "image/png"}, PNG_BYTES),
        })

        data, ctype, err = imgproxy.fetch(f"{base}/redir")

        self.assertEqual(err, "")
        self.assertEqual(ctype, "image/png")
        self.assertEqual(data, PNG_BYTES)


if __name__ == "__main__":
    unittest.main()
