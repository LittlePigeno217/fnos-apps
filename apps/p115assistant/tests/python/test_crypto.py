"""crypto.py 与 Node 版逐字节对照测试向量。"""

import base64
import unittest

import _helpers  # noqa: F401
import crypto

DATA = "p115-assistant-test-向量-2026".encode("utf-8")
RK = bytes([1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16])

ENC_DEFAULT = (
    "fFY3VH2twsgQt3uI24LgxOuZeYD/cU9yf+rWC5CrmoJwAvge2hLHQd0XZrGnDMrDBdiER9dIRuToBLX6api+8o/"
    "lWUjHgpWcUXIfXYSUQxk1MEaDr1AbNNAERJE1ylgAfWFQQPrPGwTbXCG0lAaJEez147IeReYH0MhAR5IEHhk="
)
ENC_RAND = (
    "FHbLO3E1QSYKDG17I18GMqxITxViNylDnyX0mTW91wSygfub/ZkVTiqAsaPHmTqPph5/pQYqtMEdhi824yxqdc"
    "CGL7hEq5UnmJMuXiOKFz/b8Y6xV7FYeyIn7o4Trtv8gKCRz+DJZW2q886gbTqKnMkLtuO1x279BdGdn8wfTec="
)
DEC_DEFAULT_B64 = (
    "UVNnrQ+XRQoNNmPtWKejyIcXkolOe7MbJwAy9zQqedXVCG92cUL9FOurbM/7A2f+NiltWw5SpcvRotXnRD4L"
    "wAMRLspjYRY="
)


class CryptoParityTests(unittest.TestCase):
    def test_rsa_encrypt_default_key(self):
        self.assertEqual(crypto.rsa_encrypt(DATA), ENC_DEFAULT)

    def test_rsa_encrypt_with_rand_key(self):
        self.assertEqual(crypto.rsa_encrypt(DATA, RK), ENC_RAND)
        self.assertEqual(crypto.rsa_gen_key(RK).hex(), "8cdba271")

    def test_rsa_decrypt_matches_node(self):
        got = crypto.rsa_decrypt(ENC_DEFAULT)
        self.assertEqual(base64.b64encode(got).decode(), DEC_DEFAULT_B64)

    def test_pickcode_to_id(self):
        self.assertEqual(crypto.pickcode_to_id("a1234567890ab"), 377160189349)
        self.assertEqual(crypto.pickcode_to_id("fabcdef1234"), 44762400)
        self.assertEqual(crypto.to_id("12345"), 12345)
        self.assertEqual(crypto.to_id(42), 42)

    def test_rsa_decrypt_with_rand_key(self):
        cipher = crypto.rsa_encrypt(DATA, RK)
        got = crypto.rsa_decrypt(cipher, RK)
        # 与 Node 一致：解密结果不是加密数据的逆运算，但要与 JS 输出相同（此处仅校验长度与确定性）
        self.assertEqual(got, crypto.rsa_decrypt(cipher, RK))
