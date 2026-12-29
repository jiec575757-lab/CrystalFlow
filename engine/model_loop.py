"""Diagnose failed controls and propose one compatible model change at a time."""
from collections import defaultdict
from copy import deepcopy
from pathlib import Path

from ase.formula import Formula

import checkpoints
import models
import prescreen


# The registry also groups unlike observables, e.g. total and electronic permittivity.
# Only reviewed scalar proxies may share a slot. Order gives the fallback priority.
PROXIES = (
    ("mbj_gap", "snumat_hse", "mf_hse", "mf_gllb_sc", "mf_scan", "mf_pbe",
     "pbe_gap", "opt_gap", "alex_gap"),
    ("mepsx", "epsx"), ("mepsy", "epsy"), ("mepsz", "epsz"),
    ("tc", "alex_tc"), ("debye", "alex_debye"),
)


def proxy_group(alias):
    return next((group for group in PROXIES if alias in group), (alias,))


def observable(spec):
    return spec["property_id"], spec["unit"], spec["domain"], proxy_group(spec["alias"])


def diagnose(goal, assessment, candidates):
    """Localize errors on identified phases. Never fix missing structures by changing estimators."""
    rows = {row["id"]: row for row in candidates}
    _, rules = prescreen.active(goal)
    hard = [r["alias"] for r in rules if {"min", "max"} & r.keys()]
    ranked = [r["alias"] for r in rules if "prefer" in r]
    problems = defaultdict(list)
    for control in assessment["controls"]:
        if not control["evaluated"] and control["outcome"] != "prediction":
            continue
        row = rows[control["representative"]]
        expected = control.get("expect", {})
        wrong = {key for key, value in expected.items() if control["observed"][key] != value}
        role = control["role"]
        if role != "reference" and control["outcome"] == "prediction":
            for rule in rules:
                pred = row["predictions"].get(rule["alias"])
                if not pred or pred["flags"]:
                    wrong.add(rule["alias"])
        if role == "positive":
            wrong.update(row.get("failed_targets", ()))
            if control["outcome"] == "outside_top_k":
                wrong.update(ranked)
        if role == "negative" and control["passed"] and "fail" not in expected.values():
            wrong.update(key for key in hard if key not in expected)
        for key in sorted(wrong):
            problems[key].append(control["name"])
    quality = assessment.get("quality", {})
    if quality.get("checks", {}).get("compression") is False and not problems:
        for alias in hard:
            problems[alias].append("压缩率偏低")
    return dict(problems)


def options(data, goal, problems, candidates, verified):
    """Use registry metadata and local file checks, retaining explicit method/weight constraints."""
    catalog = models.screen_catalog(data)
    symbols = {el for row in candidates if row.get("formula") for el in Formula(row["formula"]).count()}
    choices, notes = {}, []
    for rule in goal["targets"]:
        alias = rule["alias"]
        if alias not in problems:
            continue
        if "method" in rule or "weight" in rule:
            notes.append(f"{alias} 已指定 method 或 weight，保留指定模型。")
            continue
        spec = catalog[alias]
        order = list(proxy_group(alias))
        if alias in ("snumat_hse", "mf_hse"):
            order.sort(key=lambda k: k not in ("snumat_hse", "mf_hse"))
        choices[alias] = []
        for key in order:
            other = catalog.get(key)
            if key == alias or not other or observable(other) != observable(spec):
                continue
            weight = other["weight"]
            if weight not in verified:
                try:
                    _, model = models.lookup(data, weight)
                    models.verify(data, weight)
                    checkpoints.runtime(model, models.BIN / other["family"])
                    verified[weight] = None
                except (OSError, ValueError) as exc:
                    verified[weight] = str(exc)
            if verified[weight]:
                notes.append(f"跳过 {key}，{verified[weight]}")
                continue
            try:
                models.check_elements(data["models"][other["family"]], symbols)
            except ValueError as exc:
                notes.append(f"跳过 {key}，{exc}")
                continue
            choices[alias].append(key)
        if not choices[alias]:
            notes.append(f"{alias} 找不到同一物理量、单位和适用域的可用替代模型。")
    return choices, notes


def substitutions(current, choices, seen):
    """Expand the failed slots only. A tuple is scheduled once, including in coupled protocols."""
    seen.add(current)
    for index, key in enumerate(current):
        for other in choices.get(key, ()):
            variant = current[:index] + (other,) + current[index + 1:]
            if variant in seen or other in current:
                continue
            seen.add(variant)
            yield key, other, variant


def rebind(card, raw, aliases, variant):
    """Move the derived card into the pilot directory without moving any of its inputs."""
    result = deepcopy(raw)
    if "pool" in result:
        result["candidates"] = str((card.parent / raw["candidates"]).resolve())
        if "directory" in result["pool"]:
            result["pool"]["directory"] = str((card.parent / raw["pool"]["directory"]).resolve())
    else:
        for item in result["candidates"]:
            if "cif" in item:
                item["cif"] = str((card.parent / Path(item["cif"]).expanduser()).resolve())
    mapping = dict(zip(aliases, variant, strict=True))
    context = result.get("context", {})
    if context.get("application"):
        context["application"] = (f"本版实际模型为 {'、'.join(variant)}。"
                                  f"初始任务卡的应用说明为「{context['application']}」")
    for rule, alias in zip(result["targets"], variant, strict=True):
        rule["alias"] = alias
    for control in result.get("controls", []):
        if "expect" in control:
            control["expect"] = {mapping[key]: value for key, value in control["expect"].items()}
    return result
