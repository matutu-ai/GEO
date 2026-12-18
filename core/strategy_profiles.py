"""Bind explicitly selected words to scoped profiles without changing the V1 handoff."""

from copy import deepcopy

from scripts.check_delivery import ROUTES, profile_fields, validate_profile_keywords


def choice_prompt(items, approved, assessed=False):
    choices = []
    for kind, strategies in ROUTES.items():
        words = [row["keyword"] for row in items if row["keyword_type"] == kind and row["keyword"] in approved]
        if words:
            options = "、".join(strategies)
            if len(strategies) == 2:
                options += "或两者都选"
            choices.append(f"{kind}「{'、'.join(words)}」可选{options}")
    hint = "" if assessed else "资料完整度待评估，先按原始资料核对各项，再优先推荐资料齐全的画像。"
    return "已记录所选词。" + hint + "。".join(choices) + "。可跳过本轮不做的词。"


def prepare_groups(preferences, items, businesses):
    approved = set(preferences["approved_keywords"])
    rows = [row for row in items if row["keyword"] in approved]
    selected = {row["keyword"]: row for row in rows}
    if len(selected) != len(rows):
        raise ValueError("同一原词跨类型，请先明确本次类型")
    if preferences["output_mode"] == "仅词模式":
        return []
    groups = preferences["profile_groups"]
    if not groups:
        # Compatibility only for an existing, explicitly supplied traffic form.
        if not preferences["complete_personas"] or any(
                "流量策略" not in ROUTES[row["keyword_type"]] for row in rows):
            raise ValueError("请先选择匹配的策略并提供 profile_groups。资料充足的每项必须为800-1000字")
        if len({row["business_line"] for row in rows}) != 1:
            raise ValueError("不同业务须分组交付")
        return []
    if preferences["complete_personas"] or preferences["persona_material_gaps"] or preferences["profile_core_keywords"]:
        raise ValueError("多策略画像的正文、缺口和核心关键词须分别填写到组内")
    merged, covered = {}, set()
    for raw in groups:
        if not isinstance(raw, dict):
            raise ValueError("画像分组须为对象")
        group = deepcopy(raw)
        strategy = group.get("strategy")
        words = group.get("keywords")
        if not isinstance(words, list) or not words or any(
                not isinstance(w, str) or w not in approved for w in words):
            raise ValueError("每组只允许本轮已选词原文")
        if any(strategy not in ROUTES[selected[w]["keyword_type"]] for w in words):
            raise ValueError("所选词与画像策略不匹配")
        scope = [group.get(key) for key in ("business_line", "audience", "need")]
        if any(not isinstance(v, str) or not v.strip() or "\n" in v for v in scope):
            raise ValueError("须指定业务、目标人群和需求")
        if scope[0] not in businesses or any(selected[w]["business_line"] != scope[0] for w in words):
            raise ValueError("画像组不得跨业务")
        fields = set(profile_fields(strategy))
        bodies = group.setdefault("complete_personas", {})
        gaps = group.setdefault("persona_material_gaps", {})
        for mapping in (bodies, gaps):
            if not isinstance(mapping, dict) or set(mapping) - fields or any(
                    not isinstance(s, str) for s in mapping.values()):
                raise ValueError("正文和缺口须使用所选策略的原始字段名及文本")
        if any(len(detail.strip()) < 5 or "\n" in detail for detail in gaps.values()):
            raise ValueError("请逐项说明具体所缺材料")
        if gaps and preferences["material_action"] != "按现有资料生成待补稿":
            raise ValueError("资料存在缺口，请补齐、仅提交充足组或明确选择按现有资料生成待补稿")
        for field in fields:
            body = bodies.get(field, "").strip()
            if len(body) > 1000 or (field not in gaps and len("".join(body.split())) < 800):
                raise ValueError(f"{field} 资料充足须800–1000字，缺失须列具体缺口，正文不得超过1000字")
        if "profile_core_keywords" in group:
            validate_profile_keywords(group["profile_core_keywords"])
        key = (strategy, *scope)
        prior = merged.setdefault(key, group)
        if any(prior.get(k) != group.get(k) for k in ("complete_personas", "persona_material_gaps", "profile_core_keywords")):
            raise ValueError("同策略、业务、人群和需求的材料冲突，请先合并核实")
        prior["keywords"] = list(dict.fromkeys(prior["keywords"] + words))
        covered.update(words)
    if covered != approved:
        raise ValueError("所选词未全部分组。跳过的词请移出本轮已选词，保留为候选")
    return list(merged.values())
