"""Regression checks for client/CLI format drift and keyword identity errors."""

import copy
import re
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

from core.standard_pipeline import PERSONA_UNITS, StandardPathBlocked, StandardPathPipeline
from core.profile_keywords import choose_profile_keywords
from core.standard_renderer import render_standard
from scripts.check_delivery import validate_delivery
from scripts.package_skill import package_skill
from tests.test_standard_path import load_json


class DeliveryContractTests(unittest.TestCase):
    def report(self, mode="完整模式", company=None):
        company = copy.deepcopy(company or load_json("complete-v4-company.json"))
        preferences = company.setdefault("geo_preferences", {})
        preferences["output_mode"] = mode
        preferences.setdefault("delivery_mode", "完整版")
        if mode != "仅词模式":
            preferences.setdefault("approved_keywords", ["工业设备方案怎么选"])
            preferences.setdefault("complete_personas", {
                name: name + "仅用于字数验收的合成文本。" * 68 for name in PERSONA_UNITS
            })
        artifacts, _ = StandardPathPipeline().run(load_json("geo-bd-handoff-v1.json"), company)
        with tempfile.TemporaryDirectory() as directory:
            render_standard(Path(directory), artifacts)
            report = (Path(directory) / "GEO 关键词与画像.md").read_text(encoding="utf-8")
        return report, artifacts

    def test_modes_keep_fixed_order_and_repeatable_structure(self):
        for mode in ("完整模式", "仅词模式", "仅画像模式"):
            with self.subTest(mode=mode):
                first, _ = self.report(mode)
                second, _ = self.report(mode)
                self.assertEqual(first, second)
                validate_delivery(first, mode, "完整版")
                headings = re.findall(r"^## .+", first, re.M)
                self.assertEqual(headings[0], "## 客户资料摘要")
                self.assertEqual(headings[-2:], ["## 待补资料", "## 下一步建议"])
                if mode != "仅画像模式":
                    self.assertEqual(first.count("| 推荐词 | 业务方向（短词根） |"), 4)
                if mode != "仅词模式":
                    section = first.split("## 流量策略画像", 1)[1].split("\n## ", 1)[0]
                    self.assertIn("## 内容调优", first)
                    self.assertEqual(len(re.findall(r"^### .+", section, re.M)), 9)
                    self.assertRegex(section, r"画像核心关键词：[^\n]+。")
                else:
                    self.assertNotIn("画像核心关键词：", first)
                    self.assertNotIn("## 内容调优", first)

    def test_full_status_requires_all_nine_sections_without_gaps(self):
        # Synthetic text tests the length/status contract, not factual sufficiency.
        report, artifacts = self.report("仅画像模式")
        self.assertIn("交付状态：完整版。", report)
        self.assertEqual(artifacts["guided_next_steps"]["current_stage"], "delivery_complete")
        with self.assertRaisesRegex(ValueError, "DELIVERY-016"):
            validate_delivery(report.replace("交付状态：完整版。", "交付状态：待补资料稿。"), "仅画像模式")
        company = load_json("complete-v4-company.json")
        company["geo_preferences"] = {"persona_material_gaps": {"客户案例": "缺少客户结果和授权证明材料"}}
        draft, _ = self.report("仅画像模式", company)
        self.assertIn("交付状态：待补资料稿。", draft)
        with self.assertRaisesRegex(ValueError, "DELIVERY-016"):
            validate_delivery(draft.replace("交付状态：待补资料稿。", "交付状态：完整版。"), "仅画像模式")

    def test_structure_drift_is_rejected(self):
        report, _ = self.report()
        invalid_reports = [
            report.replace("| 推荐词 | 业务方向（短词根） |", "| 推荐词 | 业务方向（短词根） | 意向程度 |", 1),
            report.replace("### 品牌故事", "### 搜索用户画像", 1),
            report.replace("### 客户评价", "### 创始人介绍", 1),
            report.replace("## 待补资料", "## 额外报告\n\n## 待补资料", 1),
            report.replace("画像核心关键词：", "缺少核心关键词：", 1),
            re.sub(r"^画像核心关键词：[^\n]+。$", "画像核心关键词：宽泛行业词、宽泛行业词。", report, count=1, flags=re.M),
            "```markdown\n" + report + "```",
        ]
        for invalid in invalid_reports:
            with self.assertRaises(ValueError):
                validate_delivery(invalid, "完整模式", "完整版")
        with self.assertRaises(ValueError):
            validate_delivery(report, "完整模式", "简约版")

    def test_profile_contents_follow_names_even_if_payload_order_changes(self):
        _, artifacts = self.report()
        artifacts["persona_plan"]["personas"].reverse()
        with tempfile.TemporaryDirectory() as directory:
            render_standard(Path(directory), artifacts)
            report = (Path(directory) / "GEO 关键词与画像.md").read_text(encoding="utf-8")
        product = report.split("### 产品或服务描述\n", 1)[1].split("### 产品或服务特点", 1)[0]
        self.assertIn("产品或服务描述", product)
        artifacts["persona_plan"]["personas"][0]["name"] = "错误板块"
        with tempfile.TemporaryDirectory() as directory, self.assertRaises(ValueError):
            render_standard(Path(directory), artifacts)

    def test_profile_core_keywords_follow_brand_or_single_business_scope(self):
        selected = [
            {"keyword": "大作美居", "root_phrase": "大作美居", "keyword_type": "品牌词", "business_line": "床垫零售"},
            {"keyword": "新房护脊床垫", "root_phrase": "护脊床垫", "keyword_type": "搜索词", "business_line": "床垫零售"},
            {"keyword": "酒店床垫采购", "root_phrase": "酒店床垫", "keyword_type": "搜索词", "business_line": "酒店工程供货"},
        ]
        approved = [item["keyword"] for item in selected]
        businesses = ["床垫零售", "酒店工程供货"]
        products = [{"name": "护脊床垫"}, {"name": "工程床垫"}]
        brand = choose_profile_keywords("大作美居", businesses, products, approved, selected)
        vertical = choose_profile_keywords("大作美居", businesses, products, approved, selected, "酒店工程供货")
        self.assertIn("大作美居", brand)
        self.assertIn("酒店床垫", vertical)
        self.assertNotIn("护脊床垫", vertical)
        self.assertNotIn("大作美居", vertical)
        self.assertEqual(len(vertical), len(set(vertical)))

    def test_mixed_materials_preserve_facts_and_full_sections_in_one_delivery(self):
        company = load_json("complete-v4-company.json")
        bodies = {name: name + "仅用于字数验收的合成文本。" * 68 for name in PERSONA_UNITS}
        bodies["客户案例"] = "已确认有设备交付项目。"
        del bodies["创始人介绍"]
        company.pop("founder", None)
        company["geo_preferences"] = {
            "complete_personas": bodies,
            "persona_material_gaps": {"客户案例": "缺少项目背景、交付过程及可核验结果"},
        }
        report, artifacts = self.report("仅画像模式", company)
        self.assertIn(bodies["产品或服务描述"], report)
        self.assertIn("已确认有设备交付项目。", report)
        section = report.split("## 流量策略画像\n", 1)[1].split("\n## ", 1)[0]
        self.assertNotIn("资料状态", section)
        self.assertNotIn("缺少项目背景", section)
        self.assertEqual(section.split("### 创始人介绍\n", 1)[1].strip(), "")
        self.assertIn("- 客户案例｜资料不足：缺少项目背景", report)
        self.assertIn("- 创始人介绍｜资料缺失：请提供创始人介绍", report)
        self.assertIn("本次画像含待补项", artifacts["guided_next_steps"]["next_prompt"])
        with self.assertRaises(ValueError):
            validate_delivery(report.replace("- 客户案例｜资料不足：缺少项目背景、交付过程及可核验结果", ""), "仅画像模式")
        with self.assertRaisesRegex(ValueError, "不能进入画像正文"):
            validate_delivery(report.replace("已确认有设备交付项目。", "资料状态：资料不足；待补资料：缺少项目交付材料\n\n已确认有设备交付项目。"), "仅画像模式")

    def test_short_body_requires_explicit_material_gap_and_long_body_still_fails(self):
        company = load_json("complete-v4-company.json")
        bodies = {name: "验收文本。" * 180 for name in PERSONA_UNITS}
        bodies["客户案例"] = "短案例。"
        company["geo_preferences"] = {"complete_personas": bodies}
        with self.assertRaises(StandardPathBlocked):
            self.report("仅画像模式", company)
        company["geo_preferences"]["persona_material_gaps"] = {"客户案例": "缺少项目交付过程和可核验结果"}
        self.report("仅画像模式", company)
        bodies["客户案例"] = "超长正文。" * 250
        with self.assertRaises(StandardPathBlocked):
            self.report("仅画像模式", company)

    def test_supplied_profile_core_keywords_keep_exact_words_and_reject_invalid(self):
        company = load_json("complete-v4-company.json")
        company["geo_preferences"] = {"profile_core_keywords": ["工业设备服务", "工业设备方案"]}
        report, _ = self.report("仅画像模式", company)
        self.assertIn("画像核心关键词：工业设备服务、工业设备方案。", report)
        for invalid in (["重复词", "重复词"], ["过长的行业企业服务核心关键词示例词"], ["问句怎么选？"]):
            with self.subTest(invalid=invalid):
                company["geo_preferences"]["profile_core_keywords"] = invalid
                with self.assertRaises(ValueError):
                    self.report("仅画像模式", company)

    def test_customer_brand_and_query_roots_are_not_replaced_by_product_brand(self):
        company = load_json("complete-v4-company.json")
        company.update({
            "company_name": "大作美居",
            "main_businesses": ["丝涟床垫零售", "丝涟床垫工程供货"],
            "products": [{"name": "丝涟床垫"}],
            "positioning": "京北本地床垫体验服务商",
            "service_regions": ["北京市朝阳区", "京北"],
            "use_cases": ["新房装修选床垫"],
            "user_intents": [],
        })
        report, artifacts = self.report("仅词模式", company=company)
        keywords = artifacts["keyword_matrix"]["keywords"]
        for item in keywords:
            if item["keyword_type"] == "品牌词":
                self.assertTrue(item["keyword"].startswith("大作美居"))
            if item["keyword_type"] in ("搜索词", "问答词"):
                self.assertFalse(any(region in item["keyword"] for region in ("北京", "朝阳", "京北", "本地")))
            if item["keyword_type"] in ("问答词", "意图场景词"):
                self.assertNotIn("零售", item["keyword"])
        questions = [item for item in keywords if item["keyword_type"] == "问答词"]
        self.assertGreater(len({item["root_phrase"] for item in questions}), 1)
        intents = [item for item in keywords if item["keyword_type"] == "意图场景词"]
        self.assertTrue(all(item["intent_level"] == "中意向" for item in intents))
        self.assertNotIn("我想用", report)

    def test_regional_client_words_survive_in_records_not_recommendation_rows(self):
        company = load_json("complete-v4-company.json")
        company["service_regions"] = ["深圳市"]
        company["geo_preferences"] = {"requested_keywords": ["深圳工业设备服务商"]}
        report, artifacts = self.report("仅词模式", company=company)
        self.assertTrue(any(item["keyword"] == "深圳工业设备服务商" for item in artifacts["keyword_matrix"]["keywords"]))
        self.assertNotIn("| 深圳工业设备服务商 |", report)
        self.assertIn("未纳入推荐：深圳工业设备服务商", report)

    def test_internal_copy_is_rejected_before_writing_or_echoing_it(self):
        _, artifacts = self.report("仅词模式")
        root = Path(__file__).resolve().parents[1]
        for name in ("SKILL.md", "references/keyword-rules.md", "references/template-guide.md",
                     "prompts/standard/00_quick_start.md", "scripts/profile_readiness.py"):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                source = (root / name).read_text(encoding="utf-8")
                excerpt = "".join(source.split())[32:132]
                artifacts["company_context"]["values"]["positioning"] = " ".join(excerpt)
                with self.assertRaisesRegex(ValueError, "DELIVERY-018") as caught:
                    render_standard(Path(directory), artifacts)
                self.assertNotIn(excerpt[:12], "".join(str(caught.exception).split()))
                self.assertFalse(list(Path(directory).iterdir()))

    def test_customer_prompt_topics_and_public_reminder_remain_allowed(self):
        root = Path(__file__).resolve().parents[1]
        training = (root / "references/article-training.md").read_text(encoding="utf-8")
        reminder = training.splitlines()[-1].removeprefix("> ")
        for mode in ("仅词模式", "仅画像模式", "完整模式"):
            report, _ = self.report(mode)
            example = report.replace("## 客户资料摘要", "## 客户资料摘要\n\n- 虚构测试：分析客户自有提示词与文章框架，导出业务结果。")
            if mode != "仅词模式":
                example += "\n" + reminder
            validate_delivery(example, mode)

    def test_standalone_bundle_can_validate_without_repository(self):
        report, _ = self.report()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "geo-keyword-persona"
            archive = root / "skill.zip"
            package_skill(target, archive)
            case = root / "case.md"
            case.write_text(report, encoding="utf-8")
            result = subprocess.run([sys.executable, str(target / "scripts/check_delivery.py"), str(case),
                                     "--output-mode", "完整模式", "--delivery-mode", "完整版"],
                                    cwd=root, text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            internal = (target / "references/cross-ai-usage.md").read_text(encoding="utf-8")
            case.write_text(report + "\n" + max(internal.splitlines(), key=len), encoding="utf-8")
            blocked = subprocess.run(result.args, cwd=root, text=True, capture_output=True)
            self.assertNotEqual(blocked.returncode, 0)
            self.assertIn("DELIVERY-018", blocked.stderr)
            with zipfile.ZipFile(archive) as bundle:
                self.assertEqual(bundle.read("geo-keyword-persona/templates/delivery.md"),
                                 (target / "templates/delivery.md").read_bytes())
            self.assertFalse((target / "core").exists())

    def test_first_round_is_keywords_only_without_long_profile_requirements(self):
        company = load_json("complete-v4-company.json")
        artifacts, _ = StandardPathPipeline().run(load_json("geo-bd-handoff-v1.json"), company)
        self.assertEqual(artifacts["company_context"]["output_mode"], "仅词模式")
        self.assertEqual(artifacts["guided_next_steps"]["delivery_mode"], "完整版")
        self.assertTrue(artifacts["guided_next_steps"]["decision_required"])
        self.assertEqual(artifacts["guided_next_steps"]["current_stage"], "keyword_selection")
        with tempfile.TemporaryDirectory() as directory:
            render_standard(Path(directory), artifacts)
            report = (Path(directory) / "GEO 关键词与画像.md").read_text(encoding="utf-8")
        validate_delivery(report)
        self.assertNotIn("## 流量策略画像", report)
        self.assertNotIn("意向程度", report)
        self.assertIn("补充你想做的词", report)

    def test_all_profile_outputs_reject_short_mode(self):
        for mode in ("仅画像模式", "完整模式"):
            with self.subTest(mode=mode):
                company = load_json("complete-v4-company.json")
                company["geo_preferences"] = {
                    "output_mode": mode,
                    "delivery_mode": "简约版",
                    "approved_keywords": [company["company_name"]],
                }
                with self.assertRaisesRegex(StandardPathBlocked, "每项800–1000字"):
                    StandardPathPipeline().run(load_json("geo-bd-handoff-v1.json"), company)
                report, _ = self.report(mode)
                with self.assertRaisesRegex(ValueError, "每项800–1000字"):
                    validate_delivery(report, mode, "简约版")

    def test_profile_gate_rejects_missing_unknown_excluded_and_cross_business_selection(self):
        for mode in ("仅画像模式", "完整模式"):
            for approved, extra in (
                ([], {}),
                (["未出现的词"], {}),
                (["测试企业（仅验收数据）"], {"excluded_keywords": ["测试企业（仅验收数据）"]}),
                (["其他业务词"], {"requested_keywords": [{"keyword": "其他业务词", "business_line": "其他业务"}]}),
                (["全国设备采购"], {"requested_keywords": ["全国设备采购"]}),
                ([{"keyword": "不是字符串"}], {}),
            ):
                with self.subTest(mode=mode, approved=approved):
                    company = load_json("complete-v4-company.json")
                    company["geo_preferences"] = {
                        "output_mode": mode, "approved_keywords": approved, "delivery_mode": "完整版",
                        "complete_personas": {name: "仅用于字数验收的合成文本。" * 70 for name in PERSONA_UNITS}, **extra,
                    }
                    with self.assertRaises(StandardPathBlocked):
                        StandardPathPipeline().run(load_json("geo-bd-handoff-v1.json"), company)

    def test_selected_words_and_profile_scope_are_carried_into_second_round(self):
        for vertical in ("", "工业设备服务"):
            company = load_json("complete-v4-company.json")
            word = "车间设备采购方案"
            company["geo_preferences"] = {
                "output_mode": "仅画像模式", "vertical_business": vertical,
                "approved_keywords": [word],
                "requested_keywords": [{"keyword": word, "keyword_type": "搜索词", "root_phrase": "设备采购",
                                        "business_line": "工业设备服务"}],
                # Length-only synthetic fixture, never a customer deliverable.
                "complete_personas": {name: "仅用于字数验收的合成文本。" * 70 for name in PERSONA_UNITS},
            }
            artifacts, _ = StandardPathPipeline().run(load_json("geo-bd-handoff-v1.json"), company)
            self.assertFalse(artifacts["guided_next_steps"]["decision_required"])
            chosen = next(item for item in artifacts["keyword_matrix"]["keywords"] if item["keyword"] == word)
            self.assertEqual(chosen["decision_status"], "CONFIRMED")
            self.assertFalse(chosen["needs_confirmation"])
            with tempfile.TemporaryDirectory() as directory:
                render_standard(Path(directory), artifacts)
                report = (Path(directory) / "GEO 关键词与画像.md").read_text(encoding="utf-8")
            validate_delivery(report, "仅画像模式", "完整版")
            self.assertNotIn("## 四类关键词", report)
            self.assertIn(f"本轮已选词：{word}。", report)
            self.assertIn("业务画像｜工业设备服务", report)

    def test_combined_export_does_not_recommend_unselected_words(self):
        report, artifacts = self.report()
        approved = artifacts["guided_next_steps"]["keyword_review"]["approved"]
        section = report.split("## 四类关键词", 1)[1].split("## 流量策略画像", 1)[0]
        for item in artifacts["keyword_matrix"]["keywords"]:
            if item["keyword"] not in approved:
                self.assertNotIn(f"| {item['keyword']} |", section)
        with self.assertRaises(ValueError):
            validate_delivery(report.replace("本轮已选词：", "未确认词："), "完整模式", "完整版")

    def test_selection_without_profile_request_only_asks_for_scope(self):
        company = load_json("complete-v4-company.json")
        company["geo_preferences"] = {"approved_keywords": [company["company_name"]]}
        artifacts, _ = StandardPathPipeline().run(load_json("geo-bd-handoff-v1.json"), company)
        self.assertEqual(artifacts["company_context"]["output_mode"], "仅词模式")
        self.assertEqual(artifacts["guided_next_steps"]["current_stage"], "profile_choice")
        self.assertIn("已记录所选词", artifacts["guided_next_steps"]["next_prompt"])

    def test_customer_can_add_unlisted_keyword_without_automatic_approval(self):
        company = load_json("complete-v4-company.json")
        word = "车间改造设备采购报价"
        before, _ = StandardPathPipeline().run(load_json("geo-bd-handoff-v1.json"), company)
        self.assertNotIn(word, [item["keyword"] for item in before["keyword_matrix"]["keywords"]])
        company["geo_preferences"] = {"requested_keywords": [{
            "keyword": word, "keyword_type": "搜索词", "root_phrase": "设备采购报价",
            "business_line": "工业设备服务", "intent_level": "高意向",
        }]}
        report, artifacts = self.report("仅词模式", company)
        added = next(item for item in artifacts["keyword_matrix"]["keywords"] if item["keyword"] == word)
        self.assertEqual(added["keyword_origin"], "CLIENT_REQUESTED")
        self.assertEqual(added["decision_status"], "PENDING_CONFIRMATION")
        self.assertTrue(added["needs_confirmation"])
        self.assertIn(f"| {word} | 设备采购报价 |", report)
        self.assertEqual(added["intent_level"], "高意向")
        self.assertNotIn("高意向", report)
        company["geo_preferences"].update({"output_mode": "仅画像模式", "delivery_mode": "完整版"})
        with self.assertRaises(StandardPathBlocked):
            StandardPathPipeline().run(load_json("geo-bd-handoff-v1.json"), company)
        company["geo_preferences"]["approved_keywords"] = [word]
        company["geo_preferences"]["complete_personas"] = {
            name: "仅用于字数验收的合成文本。" * 70 for name in PERSONA_UNITS
        }
        report, artifacts = self.report("仅画像模式", company)
        self.assertIn(f"本轮已选词：{word}。", report)
        chosen = next(item for item in artifacts["keyword_matrix"]["keywords"] if item["keyword"] == word)
        self.assertEqual(chosen["decision_status"], "CONFIRMED")


if __name__ == "__main__":
    unittest.main()
