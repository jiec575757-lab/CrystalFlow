"""One definition of preliminary-screen quality for the pilot, reports and interactive replays."""
from copy import deepcopy
import math


DEFAULTS = {"min_recall": 0.80, "max_negative": 0.25, "min_compression": 0.50}
METRICS = (
    ("recall", "正对照召回率", "min_recall"),
    ("negative_rate", "负对照入围率", "max_negative"),
    ("compression", "候选池压缩率", "min_compression"),
)


def number(value):
    return type(value) in (float, int) and math.isfinite(value)


def thresholds(config):
    if not isinstance(config, dict):
        raise ValueError("prescreen 应为对象")
    limits = {key: config.get(key, default) for key, default in DEFAULTS.items()}
    if not all(number(v) and 0 <= v <= 1 for v in limits.values()):
        raise ValueError("三项比例必须在 0 至 1 之间")
    if limits["min_recall"] == 0:
        raise ValueError("正对照召回率下限必须大于零")
    return limits


def target_text(limits):
    return (f"正对照召回率 ≥ {limits['min_recall']:.1%}，负对照入围率 ≤ {limits['max_negative']:.1%}，"
            f"候选池压缩率 ≥ {limits['min_compression']:.1%}")


def percent(value):
    return "缺少样本" if value is None else f"{value:.1%}"


def evaluate(controls, total, shortlisted, pending, limits):
    """Denominators include all preregistered controls. Missing labels cannot earn approval."""
    groups = {}
    for role in ("positive", "negative", "reference"):
        group = [c for c in controls if c["role"] == role]
        hits = sum(c["evaluated"] and c["passed"] for c in group)
        groups[role] = dict(total=len(group), hits=hits, pending=sum(not c["evaluated"] for c in group),
                            rate=hits / len(group) if group else None)
    if not 0 <= shortlisted <= shortlisted + pending <= total:
        raise ValueError("输入、入围和待核计数不一致")
    values = dict(recall=groups["positive"]["rate"], negative_rate=groups["negative"]["rate"],
                  compression=(total - shortlisted) / total if total else None)
    reasons, failed, checks = [], [], {}
    for key, label, bound in METRICS:
        value = values[key]
        if value is None:
            checks[key] = None
            reasons.append(label + "缺少分母")
        else:
            checks[key] = value <= limits[bound] if bound.startswith("max") else value >= limits[bound]
            if not checks[key]:
                failed.append(label + ("偏高" if bound.startswith("max") else "偏低"))
    unknown = groups["positive"]["pending"] + groups["negative"]["pending"]
    if unknown:
        reasons.append(f"{unknown} 个正负对照待核")
    if total and checks["compression"] and (total - shortlisted - pending) / total < limits["min_compression"]:
        reasons.append("待核结构可能改变压缩率结论")
    status = "incomplete" if reasons else "failed" if failed else "passed"
    verdict = {"passed": "本组初筛通过", "failed": "需调整方案", "incomplete": "证据不足"}[status]
    return dict(**values, basis="all_passed", groups=groups, total=total, shortlisted=shortlisted, pending=pending,
                limits=limits, checks=checks, status=status, verdict=verdict, reasons=reasons + failed)


def default_variants(targets):
    """Predetermine screening tolerances before looking at controls."""
    variants = []
    for name, delta in (("放宽初筛边界 10%", 0.1), ("收紧初筛边界 10%", -0.1)):
        changes = []
        for rule in targets:
            change = {}
            for bound, sign in (("min", -1), ("max", 1)):
                if bound in rule and rule[bound] != 0:
                    value = rule[bound]
                    change[bound] = value + sign * delta * abs(value)
            changes.append(change)
        if any(changes) and all(c.get("min", -math.inf) <= c.get("max", math.inf) for c in
                                (dict(r, **p) for r, p in zip(targets, changes))):
            variants.append(dict(name=name, overrides=changes))
    return variants


def profiles(goal):
    """Return frozen candidate protocols. Indices refer to physical slots, independent of aliases."""
    config = goal.get("prescreen", {})
    thresholds(config)
    if config.keys() - (DEFAULTS.keys() | {"max_trials", "variants", "active"}):
        raise ValueError("prescreen 包含未知字段")
    budget = config.get("max_trials", 36)
    if type(budget) is not int or not 1 <= budget <= 256:
        raise ValueError("max_trials 须为 1–256 的整数")
    targets = goal["targets"]
    variants = config.get("variants")
    if variants is None:
        variants = default_variants(targets)
        # Older saved cards may explicitly select the former last, display-only profile.
        if config.get("active") == len(variants) + 1:
            ranked = [i for i, rule in enumerate(targets) if "prefer" in rule]
            if len(ranked) >= 2:
                order = list(range(len(targets)))
                a, b = ranked[:2]
                order[a], order[b] = b, a
                variants.append(dict(name="重排前两项排序优先级", order=order))
    if not isinstance(variants, list) or len(variants) > 32:
        raise ValueError("variants 须为至多 32 个备选方案的列表")
    result = [("原始判据", targets)]
    indices = list(range(len(targets)))
    for spec in variants:
        if not isinstance(spec, dict) or spec.keys() - {"name", "order", "overrides", "rank_weights"}:
            raise ValueError("备选方案仅接受 name、order、overrides、rank_weights")
        name = spec.get("name")
        if not isinstance(name, str) or not name.strip() or len(name) > 100:
            raise ValueError("请填写简短的备选方案名称")
        order = spec.get("order", indices)
        if (not isinstance(order, list) or not all(type(i) is int for i in order)
                or sorted(order) != indices):
            raise ValueError("order 须为从 0 开始的全部目标下标的排列")
        patches = spec.get("overrides", [{} for _ in targets])
        if not isinstance(patches, list) or len(patches) != len(targets):
            raise ValueError("overrides 需与 targets 逐项对应")
        rules = deepcopy(targets)
        for rule, patch in zip(rules, patches):
            if not isinstance(patch, dict) or patch.keys() - {"min", "max", "prefer"}:
                raise ValueError("仅能调整初筛边界和排序偏好")
            for key, value in patch.items():
                if value is None:
                    rule.pop(key, None)
                elif number(value) or (key == "prefer" and value in ("max", "min")):
                    rule[key] = value
                else:
                    raise ValueError("初筛参数非法")
            if (not rule.keys() & {"min", "max", "prefer"}
                    or rule.get("min", -math.inf) > rule.get("max", math.inf)):
                raise ValueError("初筛区间颠倒或缺少排序依据")
        ordered = [rules[i] for i in order]
        weights = spec.get("rank_weights")
        if "rank_weights" in spec and (
                not isinstance(weights, list) or len(weights) < 2
                or len(weights) != sum("prefer" in rule for rule in ordered)
                or not all(number(w) and 0 <= w <= 1 for w in weights)
                or not math.isclose(sum(weights), 1, abs_tol=1e-10)):
            raise ValueError("rank_weights 必须与排序项一一对应，权重非负且合计为 1")
        if any(ordered == previous and weights == (variants[i-1].get("rank_weights") if i else None)
               for i, (_, previous) in enumerate(result)):
            raise ValueError("备选方案与已登记判据重复")
        result.append((name, ordered))
    index = config.get("active", 0)
    if type(index) is not int or not 0 <= index < len(result):
        raise ValueError("active 应指向已登记的初筛方案")
    return result


def screening_profiles(plans, start):
    """Keep original indices, skipping trials that only change display order."""
    seen = set()
    for index in range(start, len(plans)):
        rules = plans[index][1]
        key = tuple(sorted((r["alias"], r.get("min"), r.get("max")) for r in rules))
        if key not in seen:
            seen.add(key)
            yield index


def active(goal):
    return profiles(goal)[goal.get("prescreen", {}).get("active", 0)]


def rank_weights(goal):
    config = goal.get("prescreen", {})
    index = config.get("active", 0)
    variants = config.get("variants")
    if not index or variants is None:
        return None
    return variants[index - 1].get("rank_weights")


def rank_passed(rows, weights=None):
    """Rank only eligible rows. Average tied ranks within each objective, preserving input order on ties."""
    passed = [row for row in rows if row["status"] == "pass"]
    if weights is None:
        return sorted(passed, key=lambda row: row["order_key"])
    for row in passed:
        row["rank_score"] = 0.0
    for column, weight in enumerate(weights):
        ordered = sorted(passed, key=lambda row: row["order_key"][column])
        start = 0
        while start < len(ordered):
            end = start + 1
            value = ordered[start]["order_key"][column]
            while end < len(ordered) and ordered[end]["order_key"][column] == value:
                end += 1
            percentile = (start + end - 1) / (2 * max(1, len(ordered) - 1))
            for row in ordered[start:end]:
                row["rank_score"] += weight * percentile
            start = end
    for row in passed:
        row["rank_score"] = round(row["rank_score"], 14)
    return sorted(passed, key=lambda row: row["rank_score"])
