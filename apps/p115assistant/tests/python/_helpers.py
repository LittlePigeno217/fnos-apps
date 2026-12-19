"""测试共用：把 server 目录加入 sys.path。"""

import os
import sys

SERVER_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "fnos", "app", "server",
)
if SERVER_DIR not in sys.path:
    sys.path.insert(0, SERVER_DIR)
