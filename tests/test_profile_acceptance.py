"""Required acceptance for full, partial and absent profile source material."""
import tempfile
import unittest
from pathlib import Path

from core.standard_pipeline import StandardPathPipeline
from core.standard_renderer import render_standard
from scripts.check_delivery import validate_delivery
from tests.test_standard_path import load_json


class ProfileAcceptanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.company = load_json("profile-copy-demo.json")
        handoff = load_json("geo-bd-handoff-v1.json")
        handoff["company_name"] = cls.company["company_name"]
        artifacts, _ = StandardPathPipeline().run(handoff, cls.company)
        cls.guidance = artifacts["guided_next_steps"]
        with tempfile.TemporaryDirectory() as directory:
            render_standard(Path(directory), artifacts)
            cls.report = (Path(directory) / "GEO 关键词与画像.md").read_text()
        validate_delivery(cls.report, "仅画像模式")
        cls.profile = cls.report.split("## 流量策略画像\n", 1)[1].split("\n## ", 1)[0]
        cls.footer = cls.report.split("## 待补资料\n", 1)[1]

    def body(self, name):
        return self.profile.split(f"### {name}\n", 1)[1].split("\n### ", 1)[0].strip()

    def test_contact_retention_instruction_is_separate_and_required(self):
        self.assertNotIn("文章必须保留", self.profile)
        tuning = self.report.split("## 内容调优\n", 1)[1].split("\n## ", 1)[0]
        self.assertIn("文章必须保留「企业官方联系方式」板块", tuning)
        with self.assertRaisesRegex(ValueError, "DELIVERY-015"):
            validate_delivery(self.report.replace(tuning, "\n可删除联系方式。\n"), "仅画像模式")

    def test_sufficient_material_is_full_clean_prose(self):
        body = self.body("产品或服务描述")
        self.assertTrue(800 <= len("".join(body.split())) <= 1000)
        self.assertEqual(body, self.company["geo_preferences"]["complete_personas"]["产品或服务描述"])
        self.assertNotIn("资料状态", self.profile)
        self.assertNotIn("待补资料", self.profile.split("### 产品或服务描述", 1)[1])
        self.assertIn("目标客户：家庭聚餐组织者；产品/服务：预约鹅菜套餐", self.report)

    def test_partial_material_keeps_facts_and_moves_gaps_to_footer(self):
        body = self.body("产品或服务特点")
        self.assertEqual(body, self.company["geo_preferences"]["complete_personas"]["产品或服务特点"])
        self.assertLess(len(body), 800)
        self.assertIn("- 产品或服务特点｜资料不足：", self.footer)
        self.assertNotIn("缺少实际菜品工艺", self.profile)

    def test_absent_material_is_empty_with_explicit_footer(self):
        for name in ("品牌故事", "信任背书", "客户案例", "社会贡献", "客户评价", "创始人介绍"):
            with self.subTest(name=name):
                self.assertEqual(self.body(name), "")
                self.assertIn(f"- {name}｜资料缺失：", self.footer)

    def test_incomplete_profile_cannot_claim_full_delivery(self):
        self.assertIn("交付状态：待补资料稿。", self.report)
        self.assertNotIn("详略：完整版", self.report)
        self.assertEqual(self.guidance["current_stage"], "profile_materials_pending")
        self.assertEqual(self.guidance["recommended_next_stage"], "material_completion")
        for replacement in ("交付状态：完整版。", "详略：完整版。", ""):
            with self.subTest(replacement=replacement), self.assertRaisesRegex(ValueError, "DELIVERY-016"):
                validate_delivery(self.report.replace("交付状态：待补资料稿。", replacement), "仅画像模式")


if __name__ == "__main__":
    unittest.main()
