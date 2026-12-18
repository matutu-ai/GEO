"""Fictional evidence labels for pre-generation routing and ranking only."""
import tempfile
import unittest
from pathlib import Path

from core.standard_pipeline import StandardPathBlocked, StandardPathPipeline
from core.standard_renderer import render_standard
from scripts.check_delivery import profile_fields
from scripts.package_skill import PACKAGE_FILES
from scripts.profile_readiness import readiness_prompt
from tests.test_standard_path import load_json

BRAND = "测试企业（仅验收数据）"
ASK = "工业设备方案怎么选"
LINE = "工业设备服务"
ITEMS = [{"keyword": BRAND, "keyword_type": "品牌词", "business_line": LINE},
         {"keyword": ASK, "keyword_type": "问答词", "business_line": LINE}]


def assessment(strategy, word, ready, partial=0):
    fields = {}
    for i, field in enumerate(profile_fields(strategy)):
        if i < ready:
            fields[field] = {"status": "充足", "source": f"虚构测试材料第{i + 1}页"}
        elif i < ready + partial:
            fields[field] = {"status": "不足", "source": "虚构测试项目记录", "gap": f"{field}的项目凭证"}
        else:
            fields[field] = {"status": "缺失", "gap": f"{field}的原始资料"}
    return {"strategy": strategy, "keywords": [word], "business_line": LINE,
            "audience": "虚构测试采购员", "need": "比较服务", "fields": fields}


class ReadinessTests(unittest.TestCase):
    def test_mixed_uses_correct_denominators_and_prioritizes_ready(self):
        rows = [assessment("流量策略", ASK, 8, 1), assessment("售后策略", ASK, 6),
                assessment("品牌策略", BRAND, 4, 1), assessment("决策策略", BRAND, 4, 2)]
        result = readiness_prompt(rows, ITEMS, [BRAND, ASK])
        self.assertIn("4 份候选画像，1 份资料齐全", result)
        self.assertIn("优先生成｜售后策略", result)
        self.assertIn("充足 6/6，部分 0，缺失 0", result)
        self.assertIn("充足 8/9，部分 1，缺失 0", result)
        self.assertLess(result.index("售后策略"), result.index("流量策略"))
        self.assertLess(result.index("决策策略"), result.index("品牌策略"))
        self.assertNotIn("虚构测试材料第", result)

    def test_none_ready_full_and_empty(self):
        text = readiness_prompt([assessment("品牌策略", BRAND, 0)], ITEMS, [BRAND])
        self.assertIn("充足 0/8，部分 0，缺失 8", text)
        self.assertIn("建议先集中补充资料", text)
        self.assertNotIn("先生成资料充足", text)
        self.assertNotIn("优先生成", text)
        text = readiness_prompt([assessment("品牌策略", BRAND, 8)], ITEMS, [BRAND])
        self.assertIn("资料均已齐全", text)
        self.assertNotIn("待补稿", text)

    def test_no_invented_scores_or_wrong_routes(self):
        for mutation in ("missing", "source", "gap", "contradiction", "wrong_word", "duplicate", "scope"):
            row = assessment("品牌策略", BRAND, 1, 1)
            fields = row["fields"]
            if mutation == "missing":
                fields.pop("品牌文化（文化）")
            elif mutation == "source":
                fields["品牌文化（文化）"].pop("source")
            elif mutation == "gap":
                fields["品牌定位（用户）"].pop("gap")
            elif mutation == "contradiction":
                fields["品牌文化（文化）"]["gap"] = "尚缺案例"
            elif mutation == "wrong_word":
                row["keywords"] = [ASK]
            elif mutation == "scope":
                row["business_line"] = "其他业务"
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                readiness_prompt([row, row] if mutation == "duplicate" else [row], ITEMS,
                                 [ASK] if mutation == "wrong_word" else [BRAND])

    def test_preview_only_in_conversation(self):
        self.assertIn("scripts/profile_readiness.py", PACKAGE_FILES)
        company = load_json("complete-v4-company.json")
        prefs = company["geo_preferences"] = {"approved_keywords": [BRAND]}
        handoff = load_json("geo-bd-handoff-v1.json")
        unassessed, _ = StandardPathPipeline().run(handoff, company)
        self.assertIn("完整度待评估", unassessed["guided_next_steps"]["next_prompt"])
        prefs["profile_assessments"] = [assessment("品牌策略", BRAND, 8),
                                        assessment("决策策略", BRAND, 2, 3)]
        artifacts, _ = StandardPathPipeline().run(handoff, company)
        guidance = artifacts["guided_next_steps"]
        self.assertEqual(guidance["current_stage"], "profile_choice")
        self.assertTrue(guidance["decision_required"])
        self.assertIn("充足 2/8，部分 3，缺失 3", guidance["next_prompt"])
        self.assertIn("成本预算（价格）的项目凭证", guidance["next_prompt"])
        with tempfile.TemporaryDirectory() as directory:
            render_standard(Path(directory), artifacts)
            doc = (Path(directory) / "GEO 关键词与画像.md").read_text()
            self.assertNotIn("资料完整度", doc)
            self.assertNotIn("项目凭证", doc)
            self.assertNotIn("## 品牌策略画像", doc)
        prefs["approved_keywords"] = []
        with self.assertRaisesRegex(StandardPathBlocked, "先选词"):
            StandardPathPipeline().run(handoff, company)
