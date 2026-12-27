"""AV 订阅优先级规则引擎：token 白名单、首条命中、legacy 等价、接口 400。"""

import os
import unittest

from _helpers import TempDirMixin  # noqa: F401 - 先把 server 目录加入 sys.path
from backend.core import rule_defaults, rule_engine
from backend.core.rule_engine import RuleEngine, RuleValidationError, validate_rules


class SyntaxTests(unittest.TestCase):
    def test_alias_and_normalize(self):
        self.assertEqual(
            validate_rules(["免费 & 中字", "!ai", "任意"]),
            ["FREE & CNSUB", "!AI", "ANY"],
        )

    def test_reject_dangerous_or_unknown_tokens(self):
        for bad in (
            ["DOLBY"],
            ["FREE & 4K & 1080P"],
            ["PT & BT"],
            ["FREE & !FREE"],
            ["ANY & FREE"],
            ["!ANY"],
            ["FREE | CNSUB"],
            ["(FREE)"],
            ["FREE & FREE"],
        ):
            with self.assertRaises(RuleValidationError, msg=str(bad)):
                validate_rules(bad)

    def test_limits(self):
        with self.assertRaises(RuleValidationError):
            validate_rules(["FREE"] * 31)
        with self.assertRaises(RuleValidationError):
            validate_rules(["FREE" * 60])

    def test_seed_token(self):
        engine = RuleEngine(["FREE & SEED", "FREE", "ANY"])
        self.assertEqual(engine.first_match({"FREE": True, "SEED": True}), (0, "FREE & SEED"))
        self.assertEqual(engine.first_match({"FREE": True, "SEED": False}), (1, "FREE"))
        self.assertEqual(validate_rules(["做种多"]), ["SEED"])
        self.assertIn("SEED", rule_engine.TOKEN_WHITELIST)

    def test_no_eval(self):
        with open(rule_engine.__file__, encoding="utf-8") as fh:
            src = fh.read()
        self.assertNotIn("eval(", src)
        self.assertNotIn("exec(", src)


class EngineTests(unittest.TestCase):
    def test_first_match_highest_priority(self):
        engine = RuleEngine(["FREE & 1080P", "FREE", "ANY"])
        self.assertEqual(engine.first_match({"FREE": True, "1080P": True}), (0, "FREE & 1080P"))
        self.assertEqual(engine.first_match({"FREE": True}), (1, "FREE"))
        self.assertEqual(engine.first_match({}), (2, "ANY"))

    def test_no_fallback_filters_unmatched(self):
        engine = RuleEngine(["FREE"])
        self.assertIsNone(engine.first_match({"FREE": False}))

    def test_negation(self):
        engine = RuleEngine(["FREE & !AI", "ANY"])
        self.assertEqual(engine.first_match({"FREE": True, "AI": False}), (0, "FREE & !AI"))
        self.assertEqual(engine.first_match({"FREE": True, "AI": True}), (1, "ANY"))


class DefaultsTests(unittest.TestCase):
    def test_default_is_free_first(self):
        self.assertEqual(rule_defaults.DEFAULT_RULE["rule_schema"], 2)
        self.assertEqual(rule_defaults.DEFAULT_RULE["priority"]["rules"], ["FREE & SEED", "FREE"])
        self.assertEqual(rule_defaults.RULE_PRESETS["free"], ["FREE & SEED", "FREE"])
        self.assertEqual(rule_defaults.RULE_PRESETS["1080p"][0], "FREE & SEED & 1080P")
        self.assertEqual(rule_defaults.RULE_PRESETS["av"][0], "FREE & SEED & UNCENSORED")

    def test_free_preset_no_any_promo_falls_through(self):
        """「免费优先」预设去掉 ANY 兜底后：促销 50%（非 FREE）全不命中 → None。

        用户报障：选了免费优先，促销 50% 的资源也会被自动下载——
        根因是旧预设带 ANY 兜底行，非免费种落兜底档照样入队。
        """
        from backend.core import rule_defaults, scoring, rule_engine

        rules = rule_defaults.RULE_PRESETS["free"]
        engine = rule_engine.RuleEngine(rules)
        # 促销 50%：download_factor=0.5，不是 FREE
        row = {"title": "TEST-001 1080p", "seeders": 50,
               "promotion": {"download_factor": 0.5, "discount": "50%"}}
        parsed = {"resolution": "1080p"}
        attrs = engine.attributes(row, parsed)
        self.assertFalse(attrs["FREE"], "促销 50% 不是免费")
        self.assertIsNone(engine.first_match(attrs), "无 ANY 兜底时促销种不命中任何档位")
        # 对照：完全免费种命中 FREE 档
        free_row = {"title": "TEST-001 1080p", "seeders": 50,
                    "promotion": {"download_factor": 0.0, "discount": "FREE"}}
        attrs_free = engine.attributes(free_row, parsed)
        self.assertTrue(attrs_free["FREE"])
        self.assertIsNotNone(engine.first_match(attrs_free))
        # scoring.is_free 对 50% 促销返回 False（口径不因本修复而变）
        self.assertFalse(scoring.is_free(row))
        self.assertTrue(scoring.is_free(free_row))

    def test_legacy_bt_terms_stripped(self):
        raw = {"rule_schema": 2, "priority": {"rules": ["FREE & BT", "!BT", "BT", "ANY"]}}
        self.assertEqual(
            rule_defaults.normalize_rule(raw)["priority"]["rules"],
            ["FREE", "ANY"],
        )

    def test_legacy_derivation(self):
        self.assertEqual(rule_defaults.normalize_rule({"onlyFree": True})["priority"]["rules"], ["FREE"])
        self.assertEqual(rule_defaults.normalize_rule({"mustCnsub": True})["priority"]["rules"], ["CNSUB"])
        self.assertEqual(
            rule_defaults.normalize_rule({"onlyFree": True, "mustCnsub": True})["priority"]["rules"],
            ["FREE & CNSUB"],
        )
        self.assertEqual(rule_defaults.normalize_rule({})["priority"]["rules"], ["FREE & SEED", "FREE"])

    def test_v2_validation(self):
        raw = {"rule_schema": 2, "priority": {"rules": ["免费", "任意"]}}
        self.assertEqual(rule_defaults.normalize_rule(raw)["priority"]["rules"], ["FREE", "ANY"])
        with self.assertRaises(RuleValidationError):
            rule_defaults.normalize_rule({"rule_schema": 2, "priority": {"rules": ["DOLBY"]}})


class ApiTests(TempDirMixin):
    def setUp(self):
        super().setUp()
        from fastapi.testclient import TestClient
        import main
        self.client = TestClient(main.create_app(self.tmp, self.tmp))
        self.prefix = "/app/teaching"
        with open(os.path.join(self.tmp, "auth_token"), encoding="utf-8") as fh:
            token = fh.read().strip()
        self.client.headers.update({"Authorization": f"Bearer {token}"})

    def test_bad_rule_returns_400_and_keeps_old(self):
        good = self.client.post(
            f"{self.prefix}/api/rule",
            headers={"X-Teaching-UI": "1"},
            json={"rule": {"priority": {"rules": ["FREE", "ANY"]}}},
        )
        self.assertEqual(good.status_code, 200)
        bad = self.client.post(
            f"{self.prefix}/api/rule",
            headers={"X-Teaching-UI": "1"},
            json={"rule": {"priority": {"rules": ["DOLBY"]}}},
        )
        self.assertEqual(bad.status_code, 400)
        self.assertIn("errors", bad.json())
        after = self.client.get(f"{self.prefix}/api/rule")
        self.assertEqual(after.json()["data"]["priority"]["rules"], ["FREE", "ANY"])


if __name__ == "__main__":
    unittest.main()
