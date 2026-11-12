"""Choose concise, form-ready keywords for one confirmed profile scope."""

from scripts.check_delivery import validate_profile_keywords


def _product_names(products):
    items = products if isinstance(products, list) else [products]
    for item in items:
        if isinstance(item, dict):
            yield item.get("name", "")
        elif isinstance(item, str):
            yield item


def choose_profile_keywords(company, businesses, products, approved, keyword_items,
                            vertical="", supplied=None):
    """Use explicit confirmed entries, or derive from the selected scope only."""
    if supplied:
        return validate_profile_keywords(supplied)
    chosen = [item for item in keyword_items if item["keyword"] in approved]
    if vertical:
        candidates = [vertical]
        if len(businesses) == 1:
            candidates.extend(_product_names(products))
        candidates.extend(item["root_phrase"] for item in chosen
                          if item["business_line"] == vertical
                          and item["keyword_type"] == "搜索词")
    else:
        candidates = [company]
        candidates.extend(item["root_phrase"] for item in chosen
                          if item["keyword_type"] == "品牌词")
        candidates.extend(businesses)
        candidates.extend(_product_names(products))
        candidates.extend(item["root_phrase"] for item in chosen
                          if item["keyword_type"] == "搜索词")
    result, seen = [], set()
    for candidate in candidates:
        if not isinstance(candidate, str):
            continue
        word = candidate.strip()
        if not 2 <= len(word) <= 15 or word.casefold() in seen:
            continue
        try:
            validate_profile_keywords([word])
        except ValueError:
            continue
        seen.add(word.casefold())
        result.append(word)
        if len(result) == (5 if vertical else 6):
            break
    return validate_profile_keywords(result)
