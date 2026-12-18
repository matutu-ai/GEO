"""Summarize a reviewed evidence map before drafting. Never infer support from copy length."""

from fractions import Fraction

from .check_delivery import ROUTES, profile_fields


def _text(value):
    return isinstance(value, str) and bool(value.strip()) and "\n" not in value and "\r" not in value


def _review(strategy, fields):
    names = profile_fields(strategy)
    if not isinstance(fields, dict) or set(fields) != set(names):
        raise ValueError(f"{strategy}须逐项评估全部{len(names)}项，未评估不能当作缺失")
    counts = {"充足": 0, "不足": 0, "缺失": 0}
    gaps = []
    for name, info in fields.items():
        state = info.get("status") if isinstance(info, dict) else None
        if not isinstance(state, str) or state not in counts:
            raise ValueError(f"{name}须标明充足、不足或缺失")
        if state != "缺失" and not _text(info.get("source")):
            raise ValueError(f"{name}须记录已确认事实出处")
        if state == "充足" and info.get("gap"):
            raise ValueError(f"{name}尚有缺口，不能标为充足")
        if state != "充足":
            if not _text(info.get("gap")):
                raise ValueError(f"{name}须说明具体所缺事实")
            gaps.append(info["gap"].strip())
        counts[state] += 1
    return counts, gaps


def readiness_prompt(assessments, items, approved):
    """Use one reviewed group per scope. Caller supplies gaps in priority order."""
    if not approved or not isinstance(assessments, list) or not assessments:
        raise ValueError("先选词，再按候选画像逐项预判")
    selected = {row["keyword"]: row for row in items if row["keyword"] in approved}
    scopes, covered, ranked = set(), set(), []
    for group in assessments:
        if not isinstance(group, dict):
            raise ValueError("每份预判须为一组画像")
        words = group.get("keywords")
        strategy = group.get("strategy")
        if not isinstance(words, list) or not words or any(
                not _text(word) or word not in selected for word in words):
            raise ValueError("预判只接受本轮已选词")
        if any(strategy not in ROUTES[selected[word]["keyword_type"]] for word in words):
            raise ValueError("预判策略与已选词不匹配")
        scope = tuple(group.get(key) for key in ("business_line", "audience", "need"))
        if not all(map(_text, scope)) or any(selected[w]["business_line"] != scope[0] for w in words):
            raise ValueError("预判须按已选业务、人群和需求分组")
        if (strategy, scope) in scopes:
            raise ValueError("同策略、业务、人群和需求的词须合并预判")
        scopes.add((strategy, scope))
        covered.update(words)
        counts, gaps = _review(strategy, group.get("fields"))
        total = sum(counts.values())
        ready, partial, missing = counts["充足"], counts["不足"], counts["缺失"]
        label = "优先生成" if not gaps else "待补资料"
        line = (f"{label}｜{strategy} · {'、'.join(dict.fromkeys(words))} · {scope[1]} · {scope[2]}"
                f"｜充足 {ready}/{total}，部分 {partial}，缺失 {missing}")
        if gaps:
            line += "｜优先补充 " + gaps[0]
        ranked.append((Fraction(ready, total), Fraction(missing, total), line))
    if covered != set(approved):
        raise ValueError("预判须覆盖本轮已选词")
    ranked.sort(key=lambda row: (-row[0], row[1]))
    ready_count = sum(score == 1 for score, _, _ in ranked)
    title = f"资料完整度 · {len(ranked)} 份候选画像，{ready_count} 份资料齐全"
    if not ready_count:
        action = "建议先集中补充资料。也可明确选择按现有资料生成待补稿，或暂缓。"
    elif ready_count < len(ranked):
        action = f"建议先生成资料充足的 {ready_count} 份画像。其余可先补资料、选择待补稿或暂缓。"
    else:
        action = "资料均已齐全，按训练目标选择要生成的画像即可。"
    return "\n".join([title, *(row[2] for row in ranked), action])
