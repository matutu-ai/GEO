"""Prescription-driven Standard Path kept separate from the legacy-compatible V4 pipeline."""

import json
import re
from copy import deepcopy

from core.strategy_profiles import choice_prompt, prepare_groups
from scripts.profile_readiness import readiness_prompt
from core.keyword_terms import compact_keyword_root, confirmed_region_terms, without_regions

from validators.contract_validator import (
    ContractValidationError,
    validate_execution_projection,
    validate_geo_bd_handoff,
    validate_geo_strategy,
    validate_guided_next_steps,
    validate_intent_strategy,
    validate_keyword_strategy,
    validate_manual_prescription_input,
    validate_persona_plan,
    validate_retest_request,
    validate_user_persona_plan,
)


STANDARD_STAGES = (
    "handoff_validation",
    "fact_normalization",
    "prescription_intake",
    "strategy_generation",
    "company_context",
    "product_context",
    "intent_strategy",
    "keyword_strategy",
    "persona_strategy",
    "user_persona_strategy",
    "guidance_projection",
    "execution_projection",
)
FACT_FIELDS = (
    "company_name", "official_website", "positioning", "main_businesses", "target_customers",
    "service_regions", "core_capabilities", "use_cases", "competitive_advantages",
    "business_boundaries", "products", "user_intents", "user_pain_points", "brand_story",
    "development_history", "evidence", "founder", "social_contributions",
    "environmental_contributions", "local_contributions", "public_welfare_actions",
)
STANDARD_REQUIRED_FACTS = (
    "company_name", "main_businesses", "products", "positioning", "target_customers", "use_cases",
)
KEYWORD_TYPES = ("品牌词", "搜索词", "问答词", "意图场景词")
KEYWORD_INTENTS = {
    "品牌词": ("品牌识别", "品牌故事"),
    "搜索词": ("业务检索", "产品或服务描述"),
    "问答词": ("问题解决", "用户痛点"),
    "意图场景词": ("场景决策", "产品或服务特点"),
}
PERSONA_UNITS = (
    "产品或服务描述", "产品或服务特点", "品牌故事", "用户痛点", "信任背书",
    "客户案例", "社会贡献", "客户评价", "创始人介绍",
)


class StandardPathBlocked(RuntimeError):
    """Fail-closed error for the Standard Path."""


def _present(value):
    return value is not None and value != "" and value != [] and value != {}


def _first_text(value):
    if isinstance(value, list):
        return _first_text(value[0]) if value else ""
    if isinstance(value, dict):
        for key in ("name", "title", "keyword"):
            if _present(value.get(key)):
                return str(value[key])
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return str(value)


def _summarize(value):
    if isinstance(value, list):
        return "；".join(_first_text(item) for item in value if _present(item))
    if isinstance(value, dict):
        return "；".join(f"{key}：{_summarize(item)}" for key, item in value.items() if _present(item))
    return str(value)


def _text_items(value):
    """Collect concise, source-provided phrases from scalar or list-shaped facts."""
    if isinstance(value, list):
        return [text for item in value for text in _text_items(item)]
    if isinstance(value, dict):
        preferred = ("name", "title", "scenario", "user_scenario", "use_case", "keyword")
        selected = [value[key] for key in preferred if _present(value.get(key))]
        return [text for item in selected for text in _text_items(item)]
    if isinstance(value, str) and value.strip():
        return [value.strip()]
    return []


def _unique_phrases(values, region_terms=()):
    result = []
    seen = set()
    for value in values:
        phrase = without_regions(value, region_terms).strip(" ，、；。:：")
        key = re.sub(r"\s+", "", phrase).casefold()
        if phrase and key not in seen:
            seen.add(key)
            result.append(phrase)
    return result


def _positioning_cue(value):
    first_clause = _first_text(value).split("，", 1)[0].strip()
    first_part = first_clause.split("与", 1)[0].strip()
    return first_part if 2 <= len(first_part) <= 10 else first_clause


def _join_query_terms(*values):
    """Join compact query terms while preferring the more specific overlapping phrase."""
    terms = []
    for value in values:
        term = str(value).strip()
        if not term:
            continue
        if any(term in existing for existing in terms):
            continue
        terms = [existing for existing in terms if existing not in term]
        terms.append(term)
    return " ".join(terms)


def _scenario_choice(value):
    values = value if isinstance(value, list) else [value]
    decision_prefixes = ("考察", "申请", "寻找", "准备", "核验", "评估", "判断", "选择", "了解", "对比")
    for item in values:
        text = _first_text(item).strip()
        if text and not text.startswith(decision_prefixes):
            return text
    return ""


def _content_length(value):
    """Count visible characters for the strict complete-profile gate."""
    return len("".join(str(value).split()))


def _default_intent_level(keyword_type, keyword):
    high_markers = ("采购", "供货", "供应商", "集采", "报价", "批量", "招标", "购买", "下单", "预约")
    if any(marker in str(keyword) for marker in high_markers):
        return "高意向"
    if keyword_type == "品牌词":
        return "低意向"
    return "中意向"


class StandardPathPipeline:
    """Minimal phase-1 runtime: Prescription -> Strategy -> projected execution."""

    def __init__(self):
        self.trace = {"pipeline_id": "geo-standard-path-v1", "stages": [], "status": "RUNNING"}
        self._handoff = None
        self._prescription_snapshot = None
        self._preferences = {}

    def run(self, handoff, company_data):
        try:
            self._preferences = self._read_preferences(company_data)
            validated_handoff = self._validate_handoff(handoff)
            fact_packet = self._normalize_facts(company_data)
            selected_business = self._preferences["vertical_business"]
            main_businesses = fact_packet["fact_map"]["main_businesses"]["value"]
            confirmed_businesses = main_businesses if isinstance(main_businesses, list) else [main_businesses]
            if selected_business and selected_business not in confirmed_businesses:
                raise StandardPathBlocked("STANDARD-013: vertical_business must match a confirmed main business")
            prescription_intake = self._intake_prescriptions(validated_handoff)
            strategy = self._generate_strategy(prescription_intake, fact_packet)
            company_context = self._company_context(fact_packet)
            product_context = self._product_context(fact_packet)
            intents = self._intent_strategy(prescription_intake, strategy, fact_packet)
            keywords = self._keyword_strategy(prescription_intake, strategy, intents, fact_packet)
            self._validate_keyword_selection(keywords, fact_packet)
            try:
                company_context["profile_groups"] = prepare_groups(
                    self._preferences, keywords["keywords"], confirmed_businesses
                )
            except ValueError as exc:
                raise StandardPathBlocked(f"STANDARD-025: {exc}") from exc
            personas = self._persona_strategy(prescription_intake, strategy, fact_packet)
            user_personas = self._user_persona_strategy(
                prescription_intake, strategy, keywords, fact_packet
            )
            guidance = self._guidance_projection(
                prescription_intake, strategy, fact_packet, keywords, personas, user_personas
            )
            execution, retest = self._execution_projection(
                prescription_intake, strategy, intents, keywords, personas, user_personas,
                guidance, fact_packet
            )
        except ContractValidationError as exc:
            raise StandardPathBlocked(f"STANDARD_VALIDATION_BLOCKED: {exc}") from exc

        current_snapshot = json.dumps(
            prescription_intake["prescriptions"], ensure_ascii=False, sort_keys=True
        )
        if current_snapshot != self._prescription_snapshot:
            raise StandardPathBlocked("STANDARD-009: Prescription Intake is immutable")

        self.trace["status"] = "VALIDATED"
        return {
            "geo_strategy": strategy,
            "keyword_matrix": keywords,
            "persona_plan": personas,
            "user_persona_plan": user_personas,
            "guided_next_steps": guidance,
            "execution": execution,
            "retest_request": retest,
            "company_context": company_context,
            "product_context": product_context,
            "intent_strategy": intents,
        }, deepcopy(self.trace)

    def _record(self, stage, artifact):
        expected = STANDARD_STAGES[len(self.trace["stages"])]
        if stage != expected:
            raise StandardPathBlocked(
                f"STANDARD-001: expected stage '{expected}', received '{stage}'"
            )
        self.trace["stages"].append({"stage": stage, "artifact": artifact, "status": "VALIDATED"})

    def _validate_handoff(self, handoff):
        if not isinstance(handoff, dict):
            raise StandardPathBlocked("STANDARD-002: handoff must be a JSON object")
        source_system = handoff.get("source_system")
        if source_system == "GEO-BD":
            validate_geo_bd_handoff(handoff)
        elif source_system == "MANUAL":
            validate_manual_prescription_input(handoff)
        else:
            raise StandardPathBlocked("STANDARD-003: source_system must be GEO-BD or MANUAL")
        validated = deepcopy(handoff)
        self._record("handoff_validation", "prescription_handoff")
        return validated

    def _normalize_facts(self, company_data):
        if not isinstance(company_data, dict):
            raise StandardPathBlocked("STANDARD-004: company input must be a JSON object")
        conflicts = company_data.get("conflicts", {})
        if not isinstance(conflicts, dict):
            raise StandardPathBlocked("STANDARD-005: conflicts must be an object")
        facts = []
        for index, field in enumerate(FACT_FIELDS, start=1):
            if field in conflicts:
                value, status = deepcopy(conflicts[field]), "CONFLICTED"
            elif _present(company_data.get(field)):
                value, status = deepcopy(company_data[field]), "CONFIRMED"
            else:
                value, status = None, "UNKNOWN"
            facts.append({
                "fact_id": f"fact-{index:03d}",
                "field": field,
                "value": value,
                "status": status,
                "source": f"input.{field}",
            })
        fact_map = {fact["field"]: fact for fact in facts}
        missing = [field for field in STANDARD_REQUIRED_FACTS if fact_map[field]["status"] != "CONFIRMED"]
        if missing:
            raise StandardPathBlocked(
                f"STANDARD-006: Standard Path requires confirmed company facts: {missing}"
            )
        packet = {"facts": facts, "fact_map": fact_map}
        self._record("fact_normalization", "confirmed_fact_packet")
        return packet

    def _read_preferences(self, company_data):
        raw = company_data.get("geo_preferences", {}) if isinstance(company_data, dict) else {}
        if raw is None:
            raw = {}
        if not isinstance(raw, dict):
            raise StandardPathBlocked("STANDARD-010: geo_preferences must be an object")
        delivery_mode = raw.get("delivery_mode", "完整版")
        if delivery_mode not in ("简约版", "完整版"):
            raise StandardPathBlocked("STANDARD-011: delivery_mode must be 简约版 or 完整版")
        output_mode = raw.get("output_mode", "仅词模式")
        if output_mode not in ("完整模式", "仅词模式", "仅画像模式"):
            raise StandardPathBlocked("STANDARD-014: output_mode must be 完整模式, 仅词模式 or 仅画像模式")
        if output_mode != "仅词模式" and delivery_mode != "完整版":
            raise StandardPathBlocked("STANDARD-011: 资料充足的每项800–1000字，请使用完整版")
        if "include_region_in_intent" in raw and not isinstance(raw["include_region_in_intent"], bool):
            raise StandardPathBlocked("STANDARD-017: include_region_in_intent must be a boolean")
        list_fields = ("requested_keywords", "excluded_keywords", "approved_keywords", "user_personas", "profile_core_keywords", "profile_groups")
        for field in list_fields:
            if field in raw and not isinstance(raw[field], list):
                raise StandardPathBlocked(f"STANDARD-012: geo_preferences.{field} must be an array")
        approved = raw.get("approved_keywords", [])
        if any(not isinstance(word, str) or not word.strip() for word in approved):
            raise StandardPathBlocked("STANDARD-022: approved_keywords 只接受用户选定的非空推荐词原文")
        if output_mode != "仅词模式" and not approved:
            raise StandardPathBlocked("STANDARD-022: 请先选词，再选择对应策略；首次请用仅词模式")
        complete_personas = raw.get("complete_personas", {})
        if not isinstance(complete_personas, dict):
            raise StandardPathBlocked("STANDARD-019: geo_preferences.complete_personas must be an object")
        unknown_personas = sorted(set(complete_personas) - set(PERSONA_UNITS))
        if unknown_personas:
            raise StandardPathBlocked(
                f"STANDARD-019: complete_personas contains unsupported sections: {unknown_personas}"
            )
        material_gaps = raw.get("persona_material_gaps", {})
        if (not isinstance(material_gaps, dict) or set(material_gaps) - set(PERSONA_UNITS)
                or any(not isinstance(v, str) or len(v.strip()) < 5 or "\n" in v
                       for v in material_gaps.values())):
            raise StandardPathBlocked("STANDARD-024: persona_material_gaps 须按九项名称填写具体缺失资料")
        return {
            "profile_groups": deepcopy(raw.get("profile_groups", [])),
            "profile_assessments": raw.get("profile_assessments"),
            "material_action": raw.get("material_action"),
            "provided": "geo_preferences" in company_data,
            "delivery_mode": delivery_mode,
            "output_mode": output_mode,
            "primary_objective": str(raw.get("primary_objective", "关键词与画像整理")),
            "vertical_business": str(raw.get("vertical_business", "")),
            "include_region_in_intent": raw.get("include_region_in_intent", False) is True,
            "requested_keywords": deepcopy(raw.get("requested_keywords", [])),
            "excluded_keywords": deepcopy(raw.get("excluded_keywords", [])),
            "approved_keywords": deepcopy(raw.get("approved_keywords", [])),
            "user_personas": deepcopy(raw.get("user_personas", [])),
            "complete_personas": deepcopy(complete_personas),
            "persona_material_gaps": deepcopy(material_gaps),
            "profile_core_keywords": deepcopy(raw.get("profile_core_keywords", [])),
        }

    def _intake_prescriptions(self, handoff):
        intake = {
            "diagnostic_id": handoff["diagnostic_id"],
            "company_id": handoff["company_id"],
            "source_system": handoff["source_system"],
            "prescriptions": deepcopy(handoff["prescriptions"]),
        }
        self._handoff = deepcopy(handoff)
        self._prescription_snapshot = json.dumps(
            intake["prescriptions"], ensure_ascii=False, sort_keys=True
        )
        self._record("prescription_intake", "readonly_prescription_intake")
        return intake

    def _confirmed_fact_ids(self, fact_packet):
        return [
            fact["fact_id"] for fact in fact_packet["facts"] if fact["status"] == "CONFIRMED"
        ]

    def _generate_strategy(self, intake, fact_packet):
        fact_ids = self._confirmed_fact_ids(fact_packet)
        strategies = []
        for index, prescription in enumerate(intake["prescriptions"], start=1):
            strategies.append({
                "id": f"STRATEGY-{index:03d}",
                "prescription_ids": [prescription["id"]],
                "objective": (
                    f"执行处方“{prescription['statement']}”：围绕已确认企业事实建立 GEO 关键词、"
                    "画像与后续执行覆盖"
                ),
                "priority": prescription["priority"],
                "execution_scope": ["keyword", "persona", "content", "source", "publishing", "retest"],
                "fact_ids": fact_ids,
            })
        payload = {
            "strategy_version": "1.0.0",
            "diagnostic_id": intake["diagnostic_id"],
            "company_id": intake["company_id"],
            "strategies": strategies,
        }
        validate_geo_strategy(payload, self._handoff)
        self._record("strategy_generation", "geo_strategy")
        return payload

    def _company_context(self, fact_packet):
        facts = fact_packet["fact_map"]
        fields = ("company_name", "positioning", "main_businesses", "target_customers", "service_regions")
        context = {
            "values": {field: deepcopy(facts[field]["value"]) for field in fields if facts[field]["status"] == "CONFIRMED"},
            "fact_ids": [facts[field]["fact_id"] for field in fields if facts[field]["status"] == "CONFIRMED"],
            "source_facts": {
                field: deepcopy(facts[field]) for field in (
                    "company_name", "positioning", "main_businesses", "target_customers",
                    "service_regions", "use_cases", "user_pain_points", "competitive_advantages", "evidence",
                )
            },
            "vertical_business_requested": bool(self._preferences["vertical_business"]),
            "output_mode": self._preferences["output_mode"],
            "include_region_in_intent": self._preferences["include_region_in_intent"],
            "profile_core_keywords": deepcopy(self._preferences["profile_core_keywords"]),
            "role": "EXECUTION_CONTEXT_ONLY",
        }
        self._record("company_context", "company_execution_context")
        return context

    def _product_context(self, fact_packet):
        fact = fact_packet["fact_map"]["products"]
        context = {
            "products": deepcopy(fact["value"]),
            "fact_ids": [fact["fact_id"]],
            "role": "EXECUTION_CONTEXT_ONLY",
        }
        self._record("product_context", "product_execution_context")
        return context

    def _intent_strategy(self, intake, strategy_payload, fact_packet):
        facts = fact_packet["fact_map"]
        scenario_fact = (
            facts["use_cases"] if facts["use_cases"]["status"] == "CONFIRMED"
            else facts["main_businesses"]
        )
        target_fact = facts["target_customers"]
        prescription_map = {item["id"]: item for item in intake["prescriptions"]}
        intents = []
        for index, strategy in enumerate(strategy_payload["strategies"], start=1):
            prescription = prescription_map[strategy["prescription_ids"][0]]
            scenario = _scenario_choice(scenario_fact["value"])
            if not scenario:
                raise StandardPathBlocked(
                    "STANDARD-018: use_cases must include a real usage scenario, not only a decision stage"
                )
            intents.append({
                "id": f"INTENT-{index:03d}",
                "strategy_ids": [strategy["id"]],
                "prescription_ids": list(strategy["prescription_ids"]),
                "intent": f"落实处方：{prescription['statement']}",
                "scenario": scenario,
                "target_user": _first_text(target_fact["value"]),
                "fact_ids": sorted({scenario_fact["fact_id"], target_fact["fact_id"]}),
            })
        payload = {
            "intent_version": "1.0.0",
            "diagnostic_id": intake["diagnostic_id"],
            "company_id": intake["company_id"],
            "intents": intents,
        }
        validate_intent_strategy(payload, strategy_payload, self._handoff)
        self._record("intent_strategy", "intent_strategy")
        return payload

    def _keyword_strategy(self, intake, strategy_payload, intent_payload, fact_packet):
        facts = fact_packet["fact_map"]
        company = _first_text(facts["company_name"]["value"])
        # The customer's entity is the brand anchor, not a common product prefix.
        brand = company
        business = self._preferences["vertical_business"] or _first_text(facts["main_businesses"]["value"])
        brand_business = business if business.startswith(brand) else f"{brand} {business}"
        positioning = _positioning_cue(facts["positioning"]["value"])
        product = business if self._preferences["vertical_business"] else _first_text(facts["products"]["value"])
        region_terms = confirmed_region_terms(
            facts["service_regions"]["value"] if facts["service_regions"]["status"] == "CONFIRMED" else []
        )
        positioning = without_regions(positioning, region_terms)
        subject = without_regions(re.sub(r"(?:零售|销售)$", "", product), region_terms)
        subject = subject or without_regions(business, region_terms)
        raw_scenarios = (
            _text_items(facts["use_cases"]["value"])
            + _text_items(facts["products"]["value"])
        )
        if isinstance(facts["user_intents"]["value"], list):
            raw_scenarios.extend(
                item.get("user_scenario", "") for item in facts["user_intents"]["value"]
                if isinstance(item, dict)
            )
        raw_scenarios = _unique_phrases(raw_scenarios)
        confirmed_scenarios = _unique_phrases(raw_scenarios, region_terms)
        intent_scenarios = (
            raw_scenarios if self._preferences["include_region_in_intent"]
            else confirmed_scenarios
        )
        target_users = _unique_phrases(_text_items(facts["target_customers"]["value"]), region_terms)
        supplied_intents = facts["user_intents"]["value"] if facts["user_intents"]["status"] == "CONFIRMED" else []
        supplied_candidates = []
        if isinstance(supplied_intents, list):
            supplied_candidates.extend(
                {
                    "keyword": item.get("keyword"),
                    "keyword_type": item.get("keyword_type"),
                    "user_scenario": item.get("user_scenario"),
                    "search_intent": item.get("search_intent"),
                    "persona_unit": item.get("persona_unit"),
                    "root_phrase": item.get("root_phrase"),
                    "intent_level": item.get("intent_level"),
                    "search_role": item.get("search_role"),
                    "business_line": item.get("business_line"),
                    "region": item.get("region"),
                    "_origin": "CLIENT_REQUESTED",
                    "_from_user_intents": True,
                }
                for item in supplied_intents
                if isinstance(item, dict)
                and _present(item.get("keyword"))
                and item.get("keyword_type") in KEYWORD_TYPES
            )
        for item in self._preferences["requested_keywords"]:
            if isinstance(item, str) and _present(item):
                supplied_candidates.append({
                    "keyword": item,
                    "keyword_type": "搜索词",
                    "_origin": "CLIENT_REQUESTED",
                })
            elif isinstance(item, dict) and _present(item.get("keyword")):
                supplied_candidates.append({
                    "keyword": item["keyword"],
                    "keyword_type": item.get("keyword_type", "搜索词"),
                    "user_scenario": item.get("user_scenario"),
                    "search_intent": item.get("search_intent"),
                    "persona_unit": item.get("persona_unit"),
                    "root_phrase": item.get("root_phrase"),
                    "intent_level": item.get("intent_level"),
                    "search_role": item.get("search_role"),
                    "business_line": item.get("business_line"),
                    "region": item.get("region"),
                    "_origin": "CLIENT_REQUESTED",
                })
        keywords = []
        keyword_map = {}
        for intent in intent_payload["intents"]:
            scenario = compact_keyword_root(intent["scenario"], region_terms) or without_regions(intent["scenario"], region_terms) or business
            target_user = without_regions(intent["target_user"], region_terms)
            region = (
                _first_text(facts["service_regions"]["value"])
                if facts["service_regions"]["status"] == "CONFIRMED" else "未限定地区"
            )
            # Candidate variety comes from confirmed audiences and scenarios, not synonym padding.
            search_drafts = [
                (_join_query_terms(phrase, subject), "搜索词", subject)
                for phrase in confirmed_scenarios
            ]
            search_drafts.extend(
                (_join_query_terms(user, subject), "搜索词", subject)
                for user in target_users
            )
            intent_drafts = [
                (f"{phrase}，需要{subject}", "意图场景词", subject)
                for phrase in intent_scenarios if phrase != subject
            ]
            drafts = [
                (brand, "品牌词", brand),
                (brand_business, "品牌词", brand),
                (_join_query_terms(brand, positioning or subject), "品牌词", brand),
                *search_drafts,
                (f"{subject}怎么选？", "问答词", f"{subject}怎么选"),
                (f"{subject}适合哪些人？", "问答词", f"{subject}适配"),
                (f"选{subject}时重点看什么？", "问答词", f"{subject}选择"),
                *intent_drafts,
            ]
            candidates = [
                {"keyword": word, "keyword_type": kind,
                 "root_phrase": root if kind == "品牌词" else compact_keyword_root(root, region_terms) or subject,
                 "_origin": "SYSTEM_RECOMMENDED"}
                for word, kind, root in drafts
            ]
            candidates.extend(supplied_candidates)
            fact_ids = sorted(set(intent["fact_ids"] + [
                facts["company_name"]["fact_id"], facts["main_businesses"]["fact_id"],
                facts["positioning"]["fact_id"], facts["products"]["fact_id"],
            ]))
            for candidate in candidates:
                keyword = candidate["keyword"]
                keyword_type = candidate["keyword_type"]
                if keyword_type not in KEYWORD_TYPES:
                    raise StandardPathBlocked(f"STANDARD-015: unsupported keyword_type: {keyword_type}")
                intent_label, persona_unit = KEYWORD_INTENTS[keyword_type]
                root_phrase = candidate.get("root_phrase") or (
                    brand if keyword_type == "品牌词" else compact_keyword_root(keyword, region_terms) or subject
                )
                intent_level = candidate.get("intent_level") or _default_intent_level(keyword_type, keyword)
                if intent_level not in ("高意向", "中意向", "低意向"):
                    raise StandardPathBlocked(f"STANDARD-020: unsupported intent_level: {intent_level}")
                key = (re.sub(r"[\s，,。！？?!]+", "", keyword).casefold(), keyword_type)
                if key not in keyword_map:
                    keyword_map[key] = {
                        "keyword_id": f"KEYWORD-{len(keyword_map) + 1:03d}",
                        "keyword": keyword,
                        "keyword_type": keyword_type,
                        "root_phrase": root_phrase,
                        "intent_level": intent_level,
                        "search_role": candidate.get("search_role") or target_user,
                        "business_line": candidate.get("business_line") or business,
                        "region": candidate.get("region") or region,
                        "product_or_service": product,
                        "user_scenario": candidate.get("user_scenario") or intent["scenario"],
                        "search_intent": candidate.get("search_intent") or intent_label,
                        "persona_unit": candidate.get("persona_unit") if candidate.get("persona_unit") in PERSONA_UNITS else persona_unit,
                        "fact_ids": sorted(set(fact_ids + ([facts["user_intents"]["fact_id"]] if candidate.get("user_scenario") else []))),
                        "prescription_ids": list(intent["prescription_ids"]),
                        "strategy_ids": list(intent["strategy_ids"]),
                        "intent_ids": [intent["id"]],
                        "evidence_status": "CONFIRMED",
                        "risk_level": "低",
                        "needs_confirmation": keyword not in self._preferences["approved_keywords"],
                        "keyword_origin": candidate.get("_origin", "SYSTEM_RECOMMENDED"),
                        "decision_status": (
                            "CONFIRMED" if keyword in self._preferences["approved_keywords"]
                            else "PENDING_CONFIRMATION" if candidate.get("_origin") == "CLIENT_REQUESTED"
                            else "RECOMMENDED"
                        ),
                    }
                else:
                    current = keyword_map[key]
                    current["fact_ids"] = sorted(set(current["fact_ids"] + fact_ids))
                    current["prescription_ids"] = sorted(set(current["prescription_ids"] + intent["prescription_ids"]))
                    current["strategy_ids"] = sorted(set(current["strategy_ids"] + intent["strategy_ids"]))
                    current["intent_ids"] = sorted(set(current["intent_ids"] + [intent["id"]]))
                    if candidate.get("_origin") == "CLIENT_REQUESTED":
                        current["keyword"] = keyword
                        current["root_phrase"] = root_phrase
                        current["intent_level"] = intent_level
                        for field in ("business_line", "search_role", "user_scenario", "region"):
                            if candidate.get(field):
                                current[field] = candidate[field]
                        current["keyword_origin"] = "CLIENT_REQUESTED"
                        current["decision_status"] = (
                            "CONFIRMED" if keyword in self._preferences["approved_keywords"]
                            else "PENDING_CONFIRMATION"
                        )
                        current["needs_confirmation"] = keyword not in self._preferences["approved_keywords"]
        keywords = list(keyword_map.values())
        # Keep every distinct evidence-supported candidate. The delivery layer
        # orders by confirmed business priority and intent instead of imposing
        # arbitrary per-type caps.
        business_values = facts["main_businesses"]["value"]
        business_priority = business_values if isinstance(business_values, list) else [business_values]
        business_rank = {str(value): index for index, value in enumerate(business_priority)}
        intent_rank = {"高意向": 0, "中意向": 1, "低意向": 2}
        keywords.sort(key=lambda item: (
            business_rank.get(item["business_line"], len(business_rank)),
            intent_rank[item["intent_level"]],
        ))
        payload = {
            "keyword_version": "1.1.0",
            "diagnostic_id": intake["diagnostic_id"],
            "company_id": intake["company_id"],
            "keywords": keywords,
        }
        validate_keyword_strategy(payload, strategy_payload, intent_payload, self._handoff)
        self._record("keyword_strategy", "keyword_matrix")
        return payload

    def _validate_keyword_selection(self, keyword_payload, fact_packet):
        """Selection is a user decision, never inferred from candidate generation."""
        approved = self._preferences["approved_keywords"]
        if not approved:
            return
        facts = fact_packet["fact_map"]
        business = self._preferences["vertical_business"]
        regions = confirmed_region_terms(facts["service_regions"]["value"] or [])
        excluded = {
            item if isinstance(item, str) else item.get("keyword", "")
            for item in self._preferences["excluded_keywords"] if isinstance(item, (str, dict))
        }
        eligible = {
            item["keyword"] for item in keyword_payload["keywords"]
            if item["keyword"] not in excluded
            and item["business_line"] in _text_items(facts["main_businesses"]["value"])
            and (not business or item["business_line"] == business)
            and not (item["keyword_type"] in ("搜索词", "问答词")
                     and any(region in item["keyword"] for region in regions))
        }
        invalid = [word for word in approved if word not in eligible]
        if invalid:
            raise StandardPathBlocked(
                "STANDARD-023: 已选词不在本轮可用词表中（未知、排除、地区或业务线不符）："
                + "、".join(invalid)
                + "。若为客户新增词，请先核对业务并将原文、类型、短词根及业务线录入requested_keywords；"
                "明确选定后再加入approved_keywords，不自动替换或批准。"
            )

    def _persona_strategy(self, intake, strategy_payload, fact_packet):
        facts = fact_packet["fact_map"]
        mappings = {
            "产品或服务描述": ("products", "main_businesses"),
            "产品或服务特点": ("core_capabilities", "competitive_advantages"),
            "品牌故事": ("brand_story", "development_history"),
            "用户痛点": ("user_pain_points", "use_cases"),
            "信任背书": ("evidence",),
            "客户案例": ("evidence",),
            "社会贡献": ("social_contributions", "environmental_contributions", "local_contributions", "public_welfare_actions"),
            "客户评价": ("evidence",),
            "创始人介绍": ("founder",),
        }
        evidence_keys = {"信任背书": ("qualifications", "certifications", "patents"), "客户案例": ("cases",), "客户评价": ("reviews",)}
        strategy_ids = [item["id"] for item in strategy_payload["strategies"]]
        prescription_ids = [item["id"] for item in intake["prescriptions"]]
        personas = []
        # First-round internal fact mapping is not an expanded customer profile.
        complete_personas = (
            self._preferences["complete_personas"]
            if self._preferences["output_mode"] != "仅词模式" else {}
        )
        for index, name in enumerate(PERSONA_UNITS, start=1):
            values, fact_ids = [], []
            missing_materials = []
            for field in mappings[name]:
                fact = facts[field]
                if fact["status"] != "CONFIRMED":
                    missing_materials.append(field)
                    continue
                value = fact["value"]
                if field == "evidence" and name in evidence_keys and isinstance(value, dict):
                    value = {key: value[key] for key in evidence_keys[name] if _present(value.get(key))}
                    if not value:
                        missing_materials.extend(f"evidence.{key}" for key in evidence_keys[name])
                if _present(value):
                    values.append(_summarize(value))
                    fact_ids.append(fact["fact_id"])
            if _present(complete_personas.get(name)):
                values = [str(complete_personas[name]).strip()]
            gap = self._preferences["persona_material_gaps"].get(name, "")
            if not values and not gap:
                gap = f"请提供{name}对应的真实资料与来源"
            ready = bool(values) and not gap
            missing_materials.extend(
                field for field in mappings[name]
                if facts[field]["status"] == "CONFIRMED" and not _present(facts[field]["value"])
                and field not in missing_materials
            )
            personas.append({
                "persona_id": f"PERSONA-{index:03d}",
                "name": name,
                "focus": "；".join(values) if values else "NOT_IMPLEMENTED：缺少已确认资料，不生成未经确认内容",
                "status": "READY" if ready else "NOT_IMPLEMENTED",
                "confirmed_content": values,
                "unknown_content": [gap] if gap else [],
                "missing_materials": missing_materials,
                "forbidden_claims": ["未绑定事实来源的案例、评价、资质和数据不得对外发布"],
                "fact_ids": sorted(set(fact_ids)) or [facts["company_name"]["fact_id"]],
                "prescription_ids": prescription_ids,
                "strategy_ids": strategy_ids,
            })
        if self._preferences["output_mode"] != "仅词模式" and not self._preferences["profile_groups"]:
            invalid = [
                f"{item['name']}={_content_length('；'.join(item['confirmed_content']))}字"
                for item in personas
                if _content_length("；".join(item["confirmed_content"])) > 1000
                or (not item["unknown_content"]
                    and _content_length("；".join(item["confirmed_content"])) < 800)
            ]
            if invalid:
                raise StandardPathBlocked(
                    "STANDARD-021: 资料充足的每项必须为800-1000字；资料不足须说明具体缺口；正文不得超1000字。不合规："
                    + "、".join(invalid)
                )
        payload = {
            "persona_version": "1.0.0",
            "diagnostic_id": intake["diagnostic_id"],
            "company_id": intake["company_id"],
            "personas": personas,
        }
        validate_persona_plan(payload, strategy_payload, self._handoff)
        self._record("persona_strategy", "persona_plan")
        return payload

    def _user_persona_strategy(self, intake, strategy_payload, keyword_payload, fact_packet):
        facts = fact_packet["fact_map"]
        target_value = facts["target_customers"]["value"]
        raw_personas = self._preferences["user_personas"]
        if raw_personas:
            source_items = raw_personas[:5]
            status = "CONFIRMED"
        elif isinstance(target_value, list):
            source_items = target_value[:5]
            status = "NEEDS_CONFIRMATION"
        else:
            source_items = [target_value]
            status = "NEEDS_CONFIRMATION"
        scenario_value = facts["use_cases"]["value"] if facts["use_cases"]["status"] == "CONFIRMED" else facts["main_businesses"]["value"]
        scenario = self._preferences["vertical_business"] or _first_text(scenario_value)
        business = self._preferences["vertical_business"] or _first_text(facts["main_businesses"]["value"])
        region = (
            _first_text(facts["service_regions"]["value"])
            if facts["service_regions"]["status"] == "CONFIRMED" else "未限定地区"
        )
        pain_value = facts["user_pain_points"]["value"] if facts["user_pain_points"]["status"] == "CONFIRMED" else []
        criteria_value = facts["competitive_advantages"]["value"] if facts["competitive_advantages"]["status"] == "CONFIRMED" else []
        supplied_queries = [
            item for item in (facts["user_intents"]["value"] if facts["user_intents"]["status"] == "CONFIRMED" else [])
            if isinstance(item, dict) and _present(item.get("keyword"))
        ]
        strategy_ids = [item["id"] for item in strategy_payload["strategies"]]
        prescription_ids = [item["id"] for item in intake["prescriptions"]]
        base_fact_ids = [facts["target_customers"]["fact_id"], facts["main_businesses"]["fact_id"]]
        if facts["use_cases"]["status"] == "CONFIRMED":
            base_fact_ids.append(facts["use_cases"]["fact_id"])
        for field in ("user_pain_points", "competitive_advantages", "user_intents"):
            if facts[field]["status"] == "CONFIRMED":
                base_fact_ids.append(facts[field]["fact_id"])
        personas = []
        for index, item in enumerate(source_items, start=1):
            if isinstance(item, dict):
                name = str(item.get("name") or item.get("role") or item.get("title") or f"用户画像 {index}")
                audience = str(item.get("audience") or item.get("description") or name)
                item_scenario = str(item.get("scenario") or scenario)
                decision_stage = str(item.get("decision_stage") or "认知期→考虑期→决策期")
                organization_scale = str(item.get("organization_scale") or "待确认")
                purchase_authority = str(item.get("purchase_authority") or "待确认")
                pain_points = self._string_list(item.get("pain_points")) or self._string_list(pain_value)
                criteria = self._string_list(item.get("decision_criteria")) or self._string_list(criteria_value)
                content_preferences = self._string_list(item.get("content_preferences"))
                exclusions = self._string_list(item.get("exclusions"))
                queries = self._string_list(item.get("query_patterns"))
                query_status = "CLIENT_REQUESTED" if queries else "SYSTEM_RECOMMENDED"
            else:
                name = _first_text(item) or f"用户画像 {index}"
                audience = name
                item_scenario = scenario
                decision_stage = "认知期→考虑期→决策期"
                organization_scale = "待确认"
                purchase_authority = "待确认"
                pain_points = self._string_list(pain_value)
                criteria = self._string_list(criteria_value)
                content_preferences = []
                exclusions = []
                queries = []
                query_status = "SYSTEM_RECOMMENDED"
            if not queries:
                queries = [f"{business}是什么", f"{business}怎么选", f"{item_scenario}{business}怎么做"]
            related_keyword_ids = [
                keyword["keyword_id"] for keyword in keyword_payload["keywords"]
                if keyword["user_scenario"] == item_scenario
            ]
            personas.append({
                "user_persona_id": f"USER-PERSONA-{index:03d}",
                "name": name,
                "audience": audience,
                "business_line": business,
                "region": region,
                "organization_scale": organization_scale,
                "purchase_authority": purchase_authority,
                "scenario": item_scenario,
                "decision_stage": decision_stage,
                "pain_points": pain_points,
                "decision_criteria": criteria,
                "content_preferences": content_preferences,
                "exclusions": exclusions,
                "query_patterns": queries,
                "query_pattern_status": query_status,
                "status": status,
                "keyword_ids": sorted(set(related_keyword_ids)),
                "fact_ids": sorted(set(base_fact_ids)),
                "prescription_ids": prescription_ids,
                "strategy_ids": strategy_ids,
            })
        payload = {
            "user_persona_version": "1.1.0",
            "diagnostic_id": intake["diagnostic_id"],
            "company_id": intake["company_id"],
            "personas": personas,
        }
        validate_user_persona_plan(payload, strategy_payload, self._handoff, keyword_payload)
        self._record("user_persona_strategy", "user_persona_plan")
        return payload

    @staticmethod
    def _string_list(value):
        if isinstance(value, list):
            return [str(item) for item in value if _present(item)]
        if _present(value):
            return [str(value)]
        return []

    def _guidance_projection(self, intake, strategy_payload, fact_packet, keyword_payload, persona_payload, user_persona_payload):
        preferences = self._preferences
        selecting = preferences["output_mode"] == "仅词模式"
        incomplete = not selecting and any(item["unknown_content"] for item in persona_payload["personas"])
        if not selecting and preferences["profile_groups"]:
            incomplete = any(group.get("persona_material_gaps") for group in preferences["profile_groups"])
        already_selected = bool(preferences["approved_keywords"])
        preview = ""
        if preferences["profile_assessments"] is not None:
            if not selecting:
                raise StandardPathBlocked("STANDARD-026: 预判仅用于生成前，导出时请只提交本轮确认组")
            try:
                preview = readiness_prompt(preferences["profile_assessments"], keyword_payload["keywords"],
                                           preferences["approved_keywords"])
            except ValueError as exc:
                raise StandardPathBlocked(f"STANDARD-026: {exc}") from exc
        stage = "profile_choice" if selecting and already_selected else "keyword_selection" if selecting else "profile_materials_pending" if incomplete else "delivery_complete"
        next_prompt = (
            choice_prompt(keyword_payload["keywords"], preferences["approved_keywords"], assessed=bool(preview))
            if selecting and already_selected else
            "请选择已有词，或直接补充你想做的词或需求。选定后将按业务、人群和需求推荐画像策略。"
            if selecting else
            "下一步建议：前期选1个品牌词和2–3个业务搜索词。新闻媒体：单个品牌词包20篇、每个业务搜索词包20篇；商业媒体、第三方分站、自媒体等其他媒体：品牌词、搜索词、问答词、意图场景词中每个单独词包每周期100–200篇。可按此规划、调整或暂缓。"
            "等训练成绩单或数据大屏出来后，把分享链接发到当前对话即可。我会检查关键词、分析各平台表现，再给出下一轮训练建议。"
        )
        if preview:
            next_prompt = preview + "\n" + next_prompt
        if incomplete:
            next_prompt = "本次画像含待补项，交付为待补资料稿。请按文末清单一次补充所缺资料，或指定先使用资料完整的板块；补齐后各项扩写至800–1000字，该策略各项均完成后再交付完整版。"
        stages = [
            {
                "stage_id": stage,
                "name": "选词后生成画像" if selecting else "画像交付",
                "status": "NEEDS_CONFIRMATION" if selecting or incomplete else "COMPLETE",
                "prompt": next_prompt,
                "recommendation": "选词后一次集中选择策略，不逐词、逐板块重复确认。",
                "requires_user_confirmation": selecting or incomplete,
            },
        ]
        payload = {
            "guidance_version": "1.0.0",
            "diagnostic_id": intake["diagnostic_id"],
            "company_id": intake["company_id"],
            "delivery_mode": preferences["delivery_mode"],
            "vertical_business": preferences["vertical_business"] or _first_text(fact_packet["fact_map"]["main_businesses"]["value"]),
            "current_stage": stage,
            "recommended_next_stage": "persona_generation" if selecting else "material_completion" if incomplete else "geo_training_operations",
            "next_prompt": next_prompt,
            "decision_required": selecting or incomplete,
            "keyword_review": {
                "client_requested": [
                    item if isinstance(item, str) else item.get("keyword", "")
                    for item in preferences["requested_keywords"]
                    if (isinstance(item, str) and _present(item)) or (isinstance(item, dict) and _present(item.get("keyword")))
                ],
                "approved": [str(item) for item in preferences["approved_keywords"] if _present(item)],
                "excluded": [
                    item if isinstance(item, str) else item.get("keyword", "")
                    for item in preferences["excluded_keywords"]
                    if (isinstance(item, str) and _present(item)) or (isinstance(item, dict) and _present(item.get("keyword")))
                ],
            },
            "stages": stages,
            "optimization_directions": [
                {
                    "priority": "P0",
                    "title": "选词后选择匹配策略" if selecting else "开展 GEO 训练与运营",
                    "reason": "候选词不是用户已选词；画像须绑定所选词。" if selecting else "已选词和画像可作为内容覆盖基础。",
                    "next_action": next_prompt,
                    "status": "NEEDS_CONFIRMATION" if selecting else "READY",
                }
            ],
            "skill_recommendations": [
                {
                    "skill": "geo-keyword-persona",
                    "when": "选词后生成画像" if selecting else "需要进入文章训练时",
                    "reason": "沿用已选词和确认事实生成所选策略画像。" if selecting else "按已确认词包规划媒体类型与单个词包周期篇数。",
                    "next_decision": "按已选词和实际需求选择匹配策略。" if selecting else "按此规划、调整词或篇数、暂缓。",
                },
            ],
        }
        validate_guided_next_steps(payload, {"diagnostic_id": intake["diagnostic_id"], "company_id": intake["company_id"]})
        self._record("guidance_projection", "guided_next_steps")
        return payload

    def _execution_projection(self, intake, strategy, intents, keywords, personas, user_personas, guidance, fact_packet):
        confirmed = [fact for fact in fact_packet["facts"] if fact["status"] == "CONFIRMED"]
        missing = [fact["field"] for fact in fact_packet["facts"] if fact["status"] != "CONFIRMED"]
        retest = {
            "retest_version": "1.0.0",
            "diagnostic_id": intake["diagnostic_id"],
            "company_id": intake["company_id"],
            "source_system": "GEO",
            "target_system": "GEO-BD",
            "executed_prescription_ids": [item["id"] for item in intake["prescriptions"]],
            "executed_strategy_ids": [item["id"] for item in strategy["strategies"]],
            "retest_targets": ["AI_VISIBILITY", "QUERY_COVERAGE", "CITATION_COVERAGE"],
        }
        validate_retest_request(retest)
        execution = {
            "execution_version": "1.1.0",
            "diagnostic_id": intake["diagnostic_id"],
            "company_id": intake["company_id"],
            "source_system": intake["source_system"],
            "prescriptions": deepcopy(intake["prescriptions"]),
            "strategies": deepcopy(strategy["strategies"]),
            "intents": deepcopy(intents["intents"]),
            "keywords": deepcopy(keywords["keywords"]),
            "personas": deepcopy(personas["personas"]),
            "user_personas": deepcopy(user_personas),
            "guided_next_steps": deepcopy(guidance),
            "evidence_readiness": {
                "status": "REFERENCE_ONLY",
                "confirmed_fact_count": len(confirmed),
                "total_fact_count": len(fact_packet["facts"]),
                "missing_fact_fields": missing,
                "fact_ids": [fact["fact_id"] for fact in confirmed],
            },
            "content_projection": {"status": "NOT_IMPLEMENTED"},
            "source_projection": {"status": "NOT_IMPLEMENTED"},
            "publishing_projection": {"status": "NOT_IMPLEMENTED"},
            "retest_request": deepcopy(retest),
        }
        validate_execution_projection(
            execution, self._handoff, strategy, intents, keywords, personas, user_personas, guidance
        )
        self._record("execution_projection", "execution")
        return execution, retest
