"""Audit a frozen screening recipe without using control identities for selection."""
from collections import Counter, defaultdict
import json
import re

import numpy as np

import matching
import materials
import prescreen
from structures import read_bulk


ROLES = {"positive": "正对照", "negative": "负对照", "reference": "参照"}
UPSTREAM = {"elements": "元素范围", "size": "晶胞规模", "limit": "取材名额", "invalid": "源结构无效"}


def validate_controls(controls):
    if not isinstance(controls, list):
        raise ValueError("controls 应为对照数组")
    names, identities = set(), set()
    for control in controls:
        if not isinstance(control, dict):
            raise ValueError("每个对照应为对象")
        keys = control.keys() - {"name", "role", "source", "reason", "expect"}
        expectations = control.get("expect", {})
        if (not isinstance(expectations, dict)
                or any(v not in ("pass", "fail") for v in expectations.values())):
            raise ValueError("expect 需按硬条件的别名填写 pass 或 fail")
        if control.get("role") == "positive" and "fail" in expectations.values():
            raise ValueError("联合正对照的单项预期与硬条件矛盾")
        if keys not in ({"mp_id"}, {"sha256"}):
            raise ValueError("对照需指定唯一的 mp_id 或输入 CIF 的 sha256")
        field, = keys
        for key in ("name", "role", "source", "reason", field):
            if not isinstance(control.get(key), str) or not control[key].strip():
                raise ValueError(f"对照需提供非空的 {key}")
        pattern = r"mp-[0-9]+" if field == "mp_id" else r"[a-f0-9]{64}"
        if control["role"] not in ROLES or not re.fullmatch(pattern, control[field]):
            raise ValueError("请核对对照角色、MP 编号或 CIF 哈希")
        if control["name"] in names or control[field] in identities:
            raise ValueError("对照名称与晶相标识均需唯一")
        names.add(control["name"])
        identities.add(control[field])


def validate_expectations(goal):
    hard = {rule["alias"] for rule in goal["targets"] if {"min", "max"} & rule.keys()}
    for control in goal.get("controls", []):
        unknown = control.get("expect", {}).keys() - hard
        if unknown:
            raise ValueError(f"{control['name']} 的分项预期未对应硬条件 {sorted(unknown)}")


def locate_controls(goal, inputs, links, db, ledger):
    """Bind to source structures only. Consult the original pool ledger for missing controls."""
    submitted = defaultdict(list)
    for name, digest in inputs.items():
        if digest:
            submitted[digest].append(name)
        mp_id = links.get(name, {}).get("mp_id")
        if mp_id:
            submitted[mp_id].append(name)
    controls = []
    missing = {}
    for control in goal.get("controls", []):
        key = control.get("mp_id") or control["sha256"]
        item = dict(control, submitted_ids=submitted[key])
        controls.append(item)
        if not submitted[key]:
            missing[key] = item
    if not missing or not ledger or not ledger.is_file():
        return controls

    # Validate the source ID and original structure hash before attributing a pool exclusion.
    source_ids = {}
    snapshot = goal.get("context", {}).get("source_snapshot")
    if db is not None and snapshot and any("mp_id" in c for c in missing.values()):
        release = materials.mp_release(db)
        if (release["dataset"] == snapshot["name"] and
                materials.dataset(db, snapshot["name"])["sha"] == snapshot["sha256"]):
            ids = [key for key in missing if key.startswith("mp-")]
            marks = ",".join("?" for _ in ids)
            for row in db.execute(f"""SELECT id, sha, mp_id FROM mp_screening
                                     WHERE match_status IN ('same_cell_8dp','equivalent')
                                     AND mp_id IN ({marks})""", ids):
                source_ids[(snapshot["name"], row["id"], row["sha"])] = row["mp_id"]
    if source_ids or any("sha256" in c for c in missing.values()):
        with ledger.open(encoding="utf-8") as stream:
            for line in stream:
                record = json.loads(line)
                if record.get("status") not in UPSTREAM:
                    continue
                source = (record.get("dataset"), record["id"], record.get("source_sha256"))
                for key in (source_ids.get(source), record.get("sha256")):
                    if key in missing:
                        missing[key].setdefault("pool_exits", []).append(
                            {"id": record["id"], "reason": record["status"]})
    return controls


def plan_issues(goal, selected, before_pool=False):
    """Deterministic planning checks shared by the preview and the finished report."""
    warnings = []
    if not before_pool and not goal["candidates"]:
        warnings.append("取材结果为空，检查来源、元素范围和晶胞限制。")
    if not goal["relax"] and any("parent" in item for item in goal["candidates"]):
        warnings.append("替换结构缺少弛豫设置，将转入待处理。")
    if not all(goal.get("context", {}).get(k) for k in ("objective", "application")):
        warnings.append("补充目标和应用场景，核对物性与用途的关系。")
    properties = Counter(spec["property_id"] for spec in selected.values())
    for prop, count in properties.items():
        if count > 1:
            warnings.append(f"{prop} 使用 {count} 个输出，核对方法差异与重复约束。")
    for rule in goal["targets"]:
        pref = rule.get("prefer")
        if isinstance(pref, (float, int)) and not rule.get("min", pref) <= pref <= rule.get("max", pref):
            warnings.append(f"{rule['alias']} 的偏好值在硬阈值之外，核对物理依据。")
    if not any("prefer" in r for r in goal["targets"]) and len(goal["candidates"]) > goal["shortlist"]:
        warnings.append("缺少排序偏好，达标者超额时按输入顺序入围。")
    for step in goal.get("context", {}).get("upstream", []):
        if step["method"] == "按来源顺序截取" and step["remaining"] < step["input"]:
            warnings.append("取材名额按来源顺序截断，核查样本覆盖与顺序偏差。")
    snapshot = goal.get("context", {}).get("source_snapshot", {})
    if snapshot.get("name") in goal.get("dedup", {}).get("reference_datasets", []):
        warnings.append("取材快照同时用于排除已知相，可能移出整池和经典对照。")
    roles = Counter(c["role"] for c in goal.get("controls", []))
    if not roles["positive"] or not roles["negative"]:
        warnings.append("缺少正对照或负对照，需按晶相与工况补充有依据的对照。")
    if roles["positive"] > goal["shortlist"]:
        warnings.append("正对照数量超过入围名额，无法全部进入前 K 名。")
    return warnings


def missing_reason(control):
    exits = control.get("pool_exits", [])
    if exits:
        return "取材移出，" + "、".join(dict.fromkeys(UPSTREAM[x["reason"]] for x in exits))
    return "未确认进入提交集，核查来源覆盖、取材记录与晶相标识"


def trace(control, by_id, goal, dest):
    item = dict(control, in_pool=False, passed=False, shortlisted=False, evaluated=False)
    if not control["submitted_ids"]:
        return dict(item, outcome="absent", detail=missing_reason(control))
    representatives = set()
    for name in control["submitted_ids"]:
        row = by_id[name]
        while row["status"] == "duplicate":
            name = row["match"]["representative"]
            if name not in by_id:
                break
            row = by_id[name]
        representatives.add(name)
        if row.get("excluded_at") not in ("geometry", "initial_duplicate"):
            item["in_pool"] = True
    if len(representatives) != 1:
        return dict(item, outcome="ambiguous", detail="同一晶相标识指向多个代表，需核对映射")
    name, = representatives
    item["representative"] = name
    if name not in by_id:
        return dict(item, outcome="history", detail="与指定历史参考重复，未参与本轮排序")
    row = by_id[name]
    if row["status"] == "review":
        return dict(item, outcome=row["excluded_at"], detail="，".join(row["reasons"]) or "待处理")
    if goal["relax"]:
        index = matching.Index(goal["dedup"])
        original = by_id[control["submitted_ids"][0]]
        index.add(read_bulk(dest / original["initial"]), "input")
        if not index.add(read_bulk(dest / row["cif"]), name):
            return dict(item, outcome="phase_unverified", detail="弛豫终态与输入超出匹配容差，需复核晶相")
    item["evaluated"] = True
    if row["status"] == "fail":
        return dict(item, outcome=row["excluded_at"], detail="，".join(row["reasons"]))
    hit = row["rank"] <= goal["shortlist"]
    return dict(item, rank=row["rank"], passed=True, shortlisted=hit,
                outcome="shortlisted" if hit else "outside_top_k", detail="入围" if hit else "达标，排名在名额外")


def rank_reason(row, cutoff, rules):
    """Find the first preference that separates a missed control from the last shortlisted row."""
    if "rank_score" in row:
        if row["rank_score"] == cutoff["rank_score"]:
            return "达标，加权百分位秩相同，按输入顺序落在名额外"
        return (f"达标，加权百分位秩为 {row['rank_score']:.8g}，"
                f"末位入围者 {cutoff['id']} 为 {cutoff['rank_score']:.8g}，低值优先")
    preferences = [rule for rule in rules if "prefer" in rule]
    for rule, value, edge in zip(preferences, row["order_key"], cutoff["order_key"], strict=True):
        if value != edge:
            alias = rule["alias"]
            own = row["predictions"][alias]["value"]
            last = cutoff["predictions"][alias]["value"]
            return (f"达标，首个决定名次的偏好为 {alias}，本相 {own:.8g}，"
                    f"末位入围者 {cutoff['id']} 为 {last:.8g} {rule['unit']}")
    return "达标，按偏好未分出先后，按输入顺序落在名额外"


def pareto_ids(rows):
    """Audit trade-offs among eligible structures. Ordering and shortlist never change."""
    ranked = sorted((r for r in rows if r["status"] == "pass"), key=lambda r: r["rank"])
    if not ranked or len(ranked[0]["order_key"]) < 2:
        return []
    # The frontier sweep needs lexicographic order even when the shortlist uses weighted ranks.
    ranked.sort(key=lambda r: r["order_key"])
    frontier = []
    points = np.array([r["order_key"] for r in ranked])
    best = float("inf")
    for i, point in enumerate(points):
        if i and np.array_equal(point, points[i - 1]):
            if frontier and frontier[-1] == i - 1:
                frontier.append(i)
            continue
        if len(point) == 2:
            if point[1] >= best:
                continue
            best = point[1]
        elif frontier and np.any(np.all(points[frontier, 1:] <= point[1:], axis=1)):
            continue
        frontier.append(i)
    return [ranked[i]["id"] for i in sorted(frontier, key=lambda i: ranked[i]["rank"])]


def compare_targets(checks, by_id, rules):
    """Check documented individual properties even when another criterion rejected the material."""
    issues = []
    for item in checks:
        row = by_id.get(item.get("representative"), {})
        for rule in rules:
            alias = rule["alias"]
            expected = item.get("expect", {}).get(alias)
            if not expected:
                continue
            pred = row.get("predictions", {}).get(alias)
            actual = "unknown"
            if pred and prescreen.number(pred.get("value")) and not pred.get("flags") and item["outcome"] not in ("phase_unverified", "ambiguous"):
                value = pred["value"]
                ok = rule.get("min", value) <= value <= rule.get("max", value)
                actual = "pass" if ok else "fail"
            item.setdefault("observed", {})[alias] = actual
            if actual != expected:
                value = f"{pred['value']:.7g} {rule['unit']}" if pred and prescreen.number(pred.get("value")) else "缺值"
                decisions = {"pass": "达标", "fail": "未达标", "unknown": "无法判定"}
                issues.append(f"{item['name']} 的 {alias} 预期{decisions[expected]}，预测{decisions[actual]}（{value}）。")
    return issues


def assess(goal, selected, rows, controls, dest):
    profile, rules = prescreen.active(goal)
    by_id = {row["id"]: row for row in rows}
    checks = [trace(c, by_id, goal, dest) for c in controls]
    scored = [c for c in checks if c["role"] != "reference"]
    cutoff = next((r for r in rows if r.get("rank") == goal["shortlist"]), None)
    representatives = Counter(c.get("representative") for c in scored)
    for item in scored:
        name = item.get("representative")
        if name in by_id and representatives[name] > 1:
            item.update(outcome="ambiguous", detail="多个对照归于同一代表，核查标识与容差",
                        evaluated=False, passed=False, shortlisted=False)
            item.pop("rank", None)
        elif item["outcome"] == "outside_top_k" and cutoff:
            item["detail"] = rank_reason(by_id[name], cutoff, rules)
    positives = [c for c in scored if c["role"] == "positive"]
    negatives = [c for c in scored if c["role"] == "negative"]
    metrics = dict(k=goal["shortlist"], positives=len(positives), negatives=len(negatives))
    for group, prefix in ((positives, "positive"), (negatives, "negative")):
        for key in ("in_pool", "evaluated", "passed", "shortlisted"):
            metrics[f"{prefix}_{key}"] = sum(c[key] for c in group)
    metrics["pass_recall"] = metrics["positive_passed"] / len(positives) if positives else None
    metrics["recall_at_k"] = metrics["positive_shortlisted"] / len(positives) if positives else None
    metrics["last_positive_rank"] = (max(c["rank"] for c in positives)
                                     if positives and all(c["passed"] for c in positives) else None)
    metrics["negative_pass_rate"] = (metrics["negative_passed"] / metrics["negative_evaluated"]
                                     if metrics["negative_evaluated"] else None)
    advice = plan_issues(goal, selected)
    mismatches = compare_targets(checks, by_id, goal["targets"])
    advice.extend(mismatches)
    missed = [c for c in positives if c["evaluated"] and not c["passed"]]
    if missed:
        advice.append("正对照未达标，核对预测原值、代理量、工况与门槛依据。")
    if metrics["positive_passed"] > metrics["positive_shortlisted"]:
        advice.append("有正对照达标但落选，核对排序优先级与入围预算。")
    if metrics["negative_passed"]:
        advice.append("负对照通过硬门槛，检查指标区分度与模型在边界附近的误差。")
    excluded_positive = any(c.get("pool_exits") for c in positives)
    if excluded_positive:
        advice.append("候选池筛掉了正对照，核对取材范围与预算。")
    incomplete = any(not c["evaluated"] for c in scored)
    if incomplete:
        advice.append("有对照无法判定，按逐项去向排查覆盖、重复、收敛或预测异常。")
    quality = prescreen.evaluate(
        checks, len(rows), sum(r["status"] == "pass" and r["rank"] <= goal["shortlist"] for r in rows),
        sum(r["status"] == "review" for r in rows), prescreen.thresholds(goal.get("prescreen", {})))
    metrics.update(negative_shortlist_rate=quality["negative_rate"], compression=quality["compression"],
                   submitted=len(rows), shortlisted=quality["shortlisted"], pending=quality["pending"])
    advice.extend(quality["reasons"])
    # Leave out one entire hard condition, keeping every other condition fixed.
    recovered = Counter(r["failed_targets"][0] for r in rows
                        if r["status"] == "fail" and len(r["failed_targets"]) == 1)
    sensitivity = {r["alias"]: recovered[r["alias"]] for r in rules if {"min", "max"} & r.keys()}
    return dict(verdict=quality["verdict"], quality=quality, profile=profile, advice=advice, controls=checks, metrics=metrics, mismatches=mismatches,
                additional_passes_without=sensitivity, pareto_ids=pareto_ids(rows))
