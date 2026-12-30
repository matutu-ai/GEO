"""Validate a final Markdown delivery against the single bundled template."""

import argparse
import re
from functools import lru_cache
from pathlib import Path


TEMPLATE = Path(__file__).resolve().parents[1] / "templates" / "delivery.md"
OUTPUT_MODES = ("完整模式", "仅词模式", "仅画像模式")
DELIVERY_MODES = ("简约版", "完整版")
_INVALID_CORE_WORD = re.compile(r"[\s，,、；;。？！?!：:|｜/\\()（）\[\]【】]")
_CORE_PLACEHOLDERS = {"待补", "待确认", "未知", "无", "未选择"}


def validate_profile_keywords(words):
    if not isinstance(words, list) or not 1 <= len(words) <= 10:
        raise ValueError("画像核心关键词须为1–10个产品、服务或品牌名称")
    seen = set()
    for word in words:
        if (not isinstance(word, str) or not 2 <= len(word) <= 15
                or _INVALID_CORE_WORD.search(word) or word in _CORE_PLACEHOLDERS):
            raise ValueError(f"画像核心关键词须为2–15字的简短名称：{word!r}")
        key = word.casefold()
        if key in seen:
            raise ValueError(f"画像核心关键词重复：{word}")
        seen.add(key)
    return words


ROUTES = {
    "品牌词": ("品牌策略", "决策策略"),
    "搜索词": ("流量策略",),
    "问答词": ("流量策略", "售后策略"),
    "意图场景词": ("流量策略",),
}
PROFILE_HEADER = r"^## (品牌策略|决策策略|流量策略|售后策略)画像$"


def _passages(text, width=64):
    """Match long verbatim spans despite whitespace changes, never topic words."""
    # The renderer escapes table separators when embedding user-provided text.
    compact = "".join(text.split()).replace(r"\|", "|")
    for i in range(len(compact) - width + 1):
        yield compact[i:i + width]


@lru_cache(maxsize=1)
def _internal_passages():
    # The delivery template contains required public paragraphs. Keep it out.
    root = TEMPLATE.parents[1]
    sources = (
        "SKILL.md", "agents/openai.yaml", "prompts/standard/00_quick_start.md",
        "references/keyword-rules.md", "references/template-guide.md",
        "references/cross-ai-usage.md", "references/report-feedback.md",
        "references/article-training.md", "scripts/profile_readiness.py",
        "scripts/check_delivery.py",
    )
    passages = set()
    for name in sources:
        content = (root / name).read_text(encoding="utf-8")
        if name.endswith(("00_quick_start.md", "article-training.md")):
            # Quoted client questions and the scorecard reminder may be delivered.
            content = "\n".join(line for line in content.splitlines() if not line.startswith(">"))
        passages.update(_passages(content))
    return passages


def profile_blocks():
    text = TEMPLATE.read_text(encoding="utf-8").split("## 待补资料", 1)[0]
    matches = list(re.finditer(PROFILE_HEADER, text, re.M))
    return {m[1]: text[m.start():matches[i + 1].start() if i + 1 < len(matches) else None]
            for i, m in enumerate(matches)}


def profile_fields(strategy):
    return re.findall(r"^### (.+)$", profile_blocks()[strategy], re.M)


def delivery_template(output_mode="仅词模式", strategies=()):
    if output_mode not in OUTPUT_MODES:
        raise ValueError("DELIVERY-001: 未知输出模式")
    template = TEMPLATE.read_text(encoding="utf-8")
    prefix = re.split(PROFILE_HEADER, template, maxsplit=1, flags=re.M)[0]
    if output_mode == "仅画像模式":
        prefix = prefix.split("## 四类关键词", 1)[0]
    middle = ""
    if output_mode != "仅词模式":
        blocks = profile_blocks()
        if not strategies or any(name not in blocks for name in strategies):
            raise ValueError("DELIVERY-003: 缺少已选择的画像策略")
        middle = "".join(blocks[name] for name in strategies)
    return prefix + middle + "## 待补资料" + template.split("## 待补资料", 1)[1]


def _cells(row):
    return [cell.strip() for cell in re.split(r"(?<!\\)\|", row.strip())[1:-1]]


def validate_delivery(text, output_mode="仅词模式", delivery_mode="完整版"):
    if not _internal_passages().isdisjoint(_passages(text)):
        raise ValueError("DELIVERY-018: 交付中含内部原文，请移除后重新检查")
    strategies = re.findall(PROFILE_HEADER, text, re.M)
    template = delivery_template(output_mode, strategies)
    if delivery_mode not in DELIVERY_MODES:
        raise ValueError("DELIVERY-002: 未知画像详略")
    if output_mode != "仅词模式" and delivery_mode != "完整版":
        raise ValueError("DELIVERY-002: 所有画像必须使用完整版，资料充足的每项800–1000字")
    expected = re.findall(r"^#{2,6} .+$", template, re.M)
    actual = re.findall(r"^#{2,6} .+$", text, re.M)
    if actual != expected or len(re.findall(r"^# .+$", text, re.M)) != 1:
        raise ValueError("DELIVERY-003: 章节缺失、增加或顺序与固定模板不一致")
    if re.search(r"\{\{\w+\}\}|^```", text, re.M):
        raise ValueError("DELIVERY-004: 未替换占位符或结果被代码块包裹")
    types = {}
    if output_mode != "仅画像模式":
        section = text.split("## 四类关键词\n", 1)[1].split("\n## ", 1)[0]
        blocks = re.split(r"^### .+\n", section, flags=re.M)[1:]
        header = _cells(next(line for line in template.splitlines() if line.startswith("|")))
        for kind, block in zip(ROUTES, blocks):
            rows = [line for line in block.splitlines() if line.startswith("|")]
            if len(rows) < 3 or _cells(rows[0]) != header:
                raise ValueError("DELIVERY-005: 每类词须使用固定两列表头并有内容或待补行")
            if any(len(_cells(row)) != 2 for row in rows):
                raise ValueError("DELIVERY-006: 词表只能有推荐词、业务方向（短词根）两列")
            if not all(re.fullmatch(r":?-{3,}:?", cell) for cell in _cells(rows[1])):
                raise ValueError("DELIVERY-007: 表格分隔行无效")
            for row in rows[2:]:
                keyword, root = _cells(row)
                if root != "—":
                    types.setdefault(keyword, set()).add(kind)
                if not keyword or not root:
                    raise ValueError("DELIVERY-008: 推荐词或短词根缺失")
    if output_mode != "仅词模式":
        missing = text.split("## 待补资料\n", 1)[1].split("\n## 下一步建议", 1)[0]
        gaps_by_group = [{} for _ in strategies]
        for tag, name, state, detail in re.findall(
                r"^- (?:\[(\d+)\] )?([^｜\n]+)｜(资料不足|资料缺失)：([^\n]*)$", missing, re.M):
            pos = int(tag or 1) - 1
            if (bool(tag) != (len(strategies) > 1) or not 0 <= pos < len(strategies)
                    or name not in profile_fields(strategies[pos]) or name in gaps_by_group[pos]
                    or len(detail.strip()) < 5):
                raise ValueError("DELIVERY-013: 文末须按画像名称填写唯一、具体的资料缺口")
            gaps_by_group[pos][name] = state
        sections = re.split(PROFILE_HEADER, text, flags=re.M)[2::2]
        bound = set()
        for i, (strategy, block) in enumerate(zip(strategies, sections)):
            words = _validate_profile(strategy, block, gaps_by_group[i])
            bound.update(words)
            if output_mode == "完整模式" and any(
                    not any(strategy in ROUTES[kind] for kind in types.get(word, ())) for word in words):
                raise ValueError("DELIVERY-017: 画像与已选词类型不匹配或词表缺少该词")
        if output_mode == "完整模式" and set(types) != bound:
            raise ValueError("DELIVERY-017: 已选词须逐一关联本次画像")


def _validate_profile(strategy, block, gaps):
    section, tuning = block.split("\n## 内容调优\n", 1)
    tuning = tuning.split("\n## ", 1)[0]
    expected_tuning = profile_blocks()[strategy].split("## 内容调优\n", 1)[1]
    if "".join(tuning.split()) != "".join(expected_tuning.split()):
        raise ValueError("DELIVERY-015: 内容调优须保留模板固定的企业官方联系方式要求")
    selected = re.search(r"^本轮已选词：(.+)。$", section, re.M)
    if not selected or selected.group(1).strip() in ("待补", "—", "无", "未选择"):
        raise ValueError("DELIVERY-011: 生成画像前须记录用户已选词")
    core = re.search(r"^画像核心关键词：(.+)。$", section, re.M)
    if not core:
        raise ValueError("DELIVERY-012: 画像须与核心关键词一起交付")
    try:
        validate_profile_keywords(core.group(1).split("、"))
    except ValueError as exc:
        raise ValueError(f"DELIVERY-012: {exc}") from exc
    bodies = re.split(r"^### .+\n", section, flags=re.M)[1:]
    names = re.findall(r"^### (.+)$", section, re.M)
    for name, body in zip(names, bodies):
        body = body.strip()
        if re.search(r"资料状态[：:]|待补资料[：:]|本节缺少资料|以下给出填写结构|客户资料显示|写作建议[：:]|生成说明[：:]", body):
            raise ValueError("DELIVERY-014: 状态和待补说明只能写在文末，不能进入画像正文")
        state = gaps.get(name)
        length = len("".join(body.replace("\\|", "|").split()))
        if len(body.replace("\\|", "|")) > 1000 or (not state and length < 800):
            raise ValueError(f"DELIVERY-010: {name}资料充足时须800–1000字，当前{length}字；不足须在文末列具体缺口")
        if (state == "资料缺失" and body) or (state == "资料不足" and not body):
            raise ValueError("DELIVERY-013: 资料不足项保留事实正文，完全缺失项正文留空，状态只写文末")
    expected_status = "待补资料稿" if gaps else "完整版"
    status_lines = re.findall(r"^画像范围：[^\n]+；交付状态：([^\n]+)。$", section, re.M)
    if status_lines != [expected_status]:
        raise ValueError(f"DELIVERY-016: 画像交付状态须为{expected_status}，有缺口不得标为完整版")
    return selected.group(1).split("；")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path)
    parser.add_argument("--output-mode", choices=OUTPUT_MODES, default="仅词模式")
    parser.add_argument("--delivery-mode", choices=DELIVERY_MODES, default="完整版")
    args = parser.parse_args()
    try:
        validate_delivery(args.file.read_text(encoding="utf-8"), args.output_mode, args.delivery_mode)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")
    print("PASS: 格式与字数符合所选模式；不代表事实与业务范围核验通过")


if __name__ == "__main__":
    main()
