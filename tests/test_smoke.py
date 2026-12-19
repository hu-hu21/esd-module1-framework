# -*- coding: utf-8 -*-
"""模块一框架冒烟测试（只依赖标准库 + requirements.txt 运行时依赖）

运行：
    python -m unittest discover -s tests -v
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT / ".deps", ROOT):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from app.config import ConfigError, _check_model_family, check_delivery_guard, load_config
from common_components.components import (
    CitationChecker, CrossBoundInterceptor, LackInfoFormatter, LackItem, LogLedger,
)
from knowledge_base.kb import DOMAINS, DocMeta, KnowledgeBase, MetadataError
from rules.criteria_cards import _parse_card, load_cards


class ConfigTests(unittest.TestCase):
    def test_default_config_has_two_roles(self):
        cfg = load_config()
        self.assertEqual(cfg["project"], "esd-module1-framework")
        self.assertEqual(sorted(cfg["agents"]), ["agent-geology", "agent-mining"])
        self.assertEqual(cfg["agents"]["agent-geology"]["allowed_kbs"],
                         ["K0", "K1", "K2", "K4", "K5"])
        self.assertEqual(cfg["agents"]["agent-mining"]["allowed_kbs"],
                         ["K0", "K1", "K3", "K4", "K5"])
        check_delivery_guard(cfg)

    def test_non_qwen_model_is_rejected(self):
        with self.assertRaises(ConfigError):
            _check_model_family({"llm": {"provider": "ollama", "model": "deepseek-r1:8b"}})

    def test_delivery_mode_rejects_public_api(self):
        cfg = {
            "runtime": {"mode": "delivery"},
            "llm": {"provider": "ollama", "model": "qwen3:30b-a3b-instruct-2507-q4_K_M",
                    "base_url": "https://api.openai.com/v1"},
        }
        with self.assertRaises(ConfigError):
            check_delivery_guard(cfg)


class KnowledgeBaseTests(unittest.TestCase):
    def test_domains_include_reserved_categories(self):
        for k in ("K0", "K1", "K2", "K3", "K4", "K5", "K6", "K7"):
            self.assertIn(k, DOMAINS)

    def test_reserved_domain_cannot_be_ingested(self):
        doc = DocMeta(
            file_no="F001", standard_no="GB/T 00000-2025", standard_name="示例",
            domain="K6", version_status="现行", publish_date="2025-01-01",
            implement_date="2025-06-01", applicable_role="geology",
            professional_scope="示例",
        )
        with self.assertRaises(MetadataError):
            doc.validate()

    def test_incomplete_metadata_is_rejected(self):
        with self.assertRaises(MetadataError):
            DocMeta(file_no="", standard_no="", standard_name="", domain="K0",
                    version_status="", publish_date="", implement_date="",
                    applicable_role="", professional_scope="").validate()


class ComponentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ledger = LogLedger(self.tmp.name, operator="test")

    def tearDown(self):
        self.tmp.cleanup()

    def test_missing_standard_is_rejected(self):
        kb = KnowledgeBase()
        checker = CitationChecker(kb, self.ledger)
        result = checker.check("GB/T 17766-2020", "5.2", claim_text="块段品位应由样品长度加权平均求得")
        self.assertFalse(result.ok)
        self.assertEqual(result.fail_reason, "missing_std")
        self.assertTrue(result.log_id)

    def test_cross_bound_interception(self):
        interceptor = CrossBoundInterceptor(self.ledger)
        result = interceptor.check("geology", "建议采用露天开采方式比选，设备选型见下表。")
        self.assertTrue(result.is_cross)
        self.assertIn("开采方式比选", result.hit_words)
        self.assertIn("建议转采矿工程师", result.rewritten)

    def test_lack_info_three_parts(self):
        text = LackInfoFormatter.format([
            LackItem(lack_what="化验报告", affect_judge="无法核验品位",
                     suggest_supply="补交化验报告原件")
        ], conclusion="资源量可信度暂按低处理。")
        self.assertIn("缺：化验报告", text)
        self.assertIn("影响：无法核验品位", text)
        self.assertIn("建议补：补交化验报告原件", text)
        self.assertIn("资源量可信度", text)


class CardLoaderTests(unittest.TestCase):
    def test_valid_card_is_loaded(self):
        raw = {
            "card_id": "G-TEST-01", "role": "geology", "review_item": "示例",
            "judge_question": "是否满足？", "pass_criteria": "满足",
            "basis_clause": "待补", "evidence_needed": "报告",
            "fail_judgment": "不满足", "common_inflation": "只写结论",
            "executable": {"字段名": "tonnage_closure_dev", "比较符": "<=",
                           "阈值": 0.005, "取数位置": "资源量章节"},
            "basis_nature": "经验值",
        }
        card = _parse_card(raw, "test")
        self.assertEqual(card.card_id, "G-TEST-01")
        self.assertFalse(card.has_basis)
        self.assertEqual(card.basis_nature, "经验值")

    def test_missing_field_is_rejected(self):
        with self.assertRaises(ValueError):
            _parse_card({"card_id": "G-TEST-02", "role": "geology"}, "test")

    def test_repository_ships_no_formal_cards(self):
        self.assertEqual(load_cards(), [])


class PackageManifestTests(unittest.TestCase):
    def test_package_json_build_list(self):
        pkg = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
        self.assertEqual(pkg["name"], "esd-module1-framework")
        files = pkg["build"]["files"]
        for needed in ("app/**/*", "renderer/**/*", "rules/**/*", ".deps/**/*"):
            self.assertIn(needed, files)

    def test_requirements_are_pinned(self):
        lines = [ln.strip() for ln in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
                 if ln.strip() and not ln.strip().startswith("#")]
        self.assertTrue(lines)
        for line in lines:
            self.assertIn("==", line, "依赖必须锁定版本：%s" % line)


if __name__ == "__main__":
    unittest.main()
