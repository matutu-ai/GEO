"""Fictional test data only. Repeated text checks field limits, never customer facts."""
import tempfile
import unittest
from pathlib import Path

from core.standard_pipeline import StandardPathBlocked, StandardPathPipeline
from core.standard_renderer import render_standard
from scripts.check_delivery import ROUTES, profile_fields, validate_delivery
from tests.test_standard_path import load_json


BRAND = "测试企业（仅验收数据）"
ASK = "工业设备方案怎么选"
SEARCH = "车间设备改造 工业设备方案"
INTENT = "车间设备改造，需要工业设备方案"


def group(strategy, *words):
    return {
        "strategy": strategy, "keywords": list(words), "business_line": "工业设备服务",
        "audience": "测试采购员", "need": "虚构测试选型",
        "complete_personas": {key: "虚构验收" * 200 for key in profile_fields(strategy)},
    }


class StrategyTests(unittest.TestCase):
    def export(self, groups, **settings):
        company = load_json("complete-v4-company.json")
        company["geo_preferences"] = {
            "output_mode": "完整模式", "profile_groups": groups,
            "approved_keywords": list(dict.fromkeys(w for g in groups for w in g["keywords"])),
            **settings,
        }
        artifacts, _ = StandardPathPipeline().run(load_json("geo-bd-handoff-v1.json"), company)
        with tempfile.TemporaryDirectory() as directory:
            render_standard(Path(directory), artifacts)
            return (Path(directory) / "GEO 关键词与画像.md").read_text()

    def test_four_forms_and_combined_selection(self):
        self.assertEqual(ROUTES, {"品牌词": ("品牌策略", "决策策略"), "搜索词": ("流量策略",),
                                  "问答词": ("流量策略", "售后策略"), "意图场景词": ("流量策略",)})
        groups = [group("品牌策略", BRAND), group("决策策略", BRAND),
                  group("流量策略", ASK, SEARCH, INTENT), group("售后策略", ASK)]
        report = self.export(groups)
        self.assertEqual([len(profile_fields(g["strategy"])) for g in groups], [8, 8, 9, 6])
        self.assertEqual(report.count("文章必须保留「企业官方联系方式」"), 4)
        self.assertEqual(report.count("交付状态：完整版。"), 4)
        self.assertEqual(report.count("本轮已选词：" + BRAND + "。"), 2)
        self.assertIn("本轮已选词：" + ASK + "；" + SEARCH + "；" + INTENT + "。", report)
        with self.assertRaisesRegex(ValueError, "DELIVERY-017"):
            validate_delivery(report.replace("本轮已选词：" + ASK + "。", "本轮已选词：" + SEARCH + "。"), "完整模式")

    def test_selected_only_and_merged_by_scope(self):
        groups = [group("流量策略", SEARCH), group("流量策略", ASK), group("流量策略", INTENT)]
        groups[-1]["audience"] = "测试操作员"
        report = self.export(groups)
        self.assertEqual(report.count("## 流量策略画像"), 2)
        self.assertNotIn("## 售后策略画像", report)
        self.assertIn("本轮已选词：" + SEARCH + "；" + ASK + "。", report)
        groups[1]["need"] = "测试维修"
        self.assertEqual(self.export(groups).count("## 流量策略画像"), 3)

    def test_draft_preflight_and_separate_gaps(self):
        a, b = group("售后策略", ASK), group("流量策略", SEARCH)
        a["complete_personas"]["产品质保（品质）"] = "测试设备仅覆盖机身。"
        del a["complete_personas"]["技术创新（产品）"]
        a["persona_material_gaps"] = {"产品质保（品质）": "补充质保适用期限", "技术创新（产品）": "补充实际技术改进记录"}
        with self.assertRaisesRegex(StandardPathBlocked, "缺口"):
            self.export([a, b])
        report = self.export([a, b], material_action="按现有资料生成待补稿")
        self.assertIn("- [1] 技术创新（产品）｜资料缺失", report)
        self.assertIn("- [1] 产品质保（品质）｜资料不足", report)
        self.assertEqual(report.count("交付状态：完整版。"), 1)
        self.assertEqual(report.count("交付状态：待补资料稿。"), 1)
        with self.assertRaises(ValueError):
            validate_delivery(report.replace("[1] 技术创新", "[2] 技术创新"), "完整模式")

    def test_wrong_route_and_scope(self):
        for strategy, word in (("流量策略", BRAND), ("决策策略", ASK), ("售后策略", SEARCH),
                               ("品牌策略", INTENT)):
            with self.assertRaisesRegex(StandardPathBlocked, "不匹配"):
                self.export([group(strategy, word)])
        with self.assertRaisesRegex(StandardPathBlocked, "跨业务"):
            self.export([dict(group("售后策略", ASK), business_line="另一业务")])

    def test_limits_on_all_strategies(self):
        for strategy, word in (("品牌策略", BRAND), ("决策策略", BRAND), ("流量策略", SEARCH), ("售后策略", ASK)):
            g = group(strategy, word)
            field = profile_fields(strategy)[0]
            g["complete_personas"][field] = "测" * 1000
            self.export([g])
            for body in ("测" * 799, "测" * 500 + " " + "测" * 500):
                g["complete_personas"][field] = body
                with self.assertRaisesRegex(StandardPathBlocked, "1000字"):
                    self.export([g])

    def test_after_sales_question_can_still_use_traffic_only(self):
        word = "设备交付后如何申请维修？"
        report = self.export([group("流量策略", word)], requested_keywords=[
            {"keyword": word, "keyword_type": "问答词", "business_line": "工业设备服务"}
        ])
        self.assertIn("## 流量策略画像", report)
        self.assertNotIn("## 售后策略画像", report)

    def test_feedback_reminder_only_at_end_of_training_advice(self):
        guide = Path(__file__).resolve().parents[1] / "references/article-training.md"
        reminder = guide.read_text().strip().splitlines()[-1].removeprefix("> ")
        self.assertIn("数据大屏", reminder)
        self.assertIn("当前对话", reminder)
        for words in ([], [BRAND, ASK]):
            first = self.export([], output_mode="仅词模式", approved_keywords=words)
            self.assertNotRegex(first, "检测链接|数据大屏|成绩单|效果检测")
        draft = group("售后策略", ASK)
        draft["persona_material_gaps"] = {"技术创新（产品）": "补充实际技术改进记录"}
        draft["complete_personas"].pop("技术创新（产品）")
        self.assertNotIn(reminder, self.export([draft], material_action="按现有资料生成待补稿"))
        for mode in ("仅画像模式", "完整模式"):
            report = self.export([group("品牌策略", BRAND), group("决策策略", BRAND)], output_mode=mode)
            self.assertEqual(report.count(reminder), 1)
            self.assertTrue(report.rstrip().endswith(reminder))

    def test_feedback_is_in_the_portable_skill(self):
        from scripts.package_skill import PACKAGE_FILES
        name = "references/report-feedback.md"
        self.assertIn(name, PACKAGE_FILES)
        root = Path(__file__).resolve().parents[1]
        self.assertIn(name, (root / "SKILL.md").read_text())
        guide = (root / name).read_text()
        for phrase in ("发现问题", "未发现明显问题", "证据不足", "平台扩展", "复测", "原词"):
            self.assertIn(phrase, guide)

    def test_choice_does_not_preapprove(self):
        report = self.export([], output_mode="仅词模式", approved_keywords=[BRAND, ASK])
        self.assertIn("品牌策略、决策策略或两者都选", report)
        self.assertIn("流量策略、售后策略或两者都选", report)
        self.assertNotIn("## 内容调优", report)
