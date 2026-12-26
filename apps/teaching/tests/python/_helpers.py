"""测试共用：把 server 目录加入 sys.path，提供临时目录与本地 mock HTTP 服务。"""

from __future__ import annotations

import http.server
import os
import sys
import tempfile
import threading
import unittest
from unittest import mock

SERVER_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "fnos", "app", "server")
if SERVER_DIR not in sys.path:
    sys.path.insert(0, SERVER_DIR)


class TempDirMixin(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="teaching-test-")
        self.tmp = self._tmp.name
        self._risk_env = mock.patch.dict(os.environ, {
            'TEACHING_DATA_DIR': self.tmp, 'DATA_DIR': self.tmp,
            'CACHE_ROOT': os.path.join(self.tmp, 'cache'), 'JAVDB_RISK_TEST_MODE': '1',
        })
        self._risk_env.start()
        super().setUp()

    def tearDown(self):
        self._risk_env.stop()
        self._tmp.cleanup()
        super().tearDown()


class _QuietHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_args):  # 静音
        pass


def serve_static_map(routes: dict[str, bytes]):
    """启动本地 HTTP 服务，把 路径 → 字节 映射返回；返回 (base_url, shutdown)。"""

    class Handler(_QuietHandler):
        def do_GET(self):  # noqa: N802
            path = self.path.split("?", 1)[0]
            body = routes.get(path)
            if body is None:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def shutdown():
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    return f"http://127.0.0.1:{server.server_address[1]}", shutdown
