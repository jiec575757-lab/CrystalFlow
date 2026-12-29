"""Project-local frozen splits and independent, single-use admission to formal screening."""
from collections import Counter
from contextlib import closing
from hashlib import sha256
import sqlite3

import autopilot
import bayes
import mp_plan
from engine_bridge import materials, models, prescreen, read, screen
import pilot


def counts(controls):
    numbers = Counter(c["role"] for c in controls)
    return dict(total=len(controls), positive=numbers["positive"], negative=numbers["negative"])


def freeze(database, card, analysis, exposed=()):
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        split = mp_plan.validation_groups(db, card, analysis, exposed)
        split["source_sha"] = materials.dataset(db, card["pool"]["dataset"])["sha"]
    study, notes = bayes.space_for(dict(card, controls=split["development"]), analysis, split["formulas"])
    split.update(card=card, space={k: v for k, v in study.items() if k != "observations"})
    return split, study, notes


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def manifest(folder, state):
    gate = state["validation"]
    path = folder / "validation" / gate["file"]
    if digest(path) != gate["sha256"]:
        raise ValueError("冻结分组的哈希不一致，请核查项目记录。")
    split = read(path)
    if split["card"] != state["card"]:
        raise ValueError("当前任务卡与冻结目标不同，请重新登记分组。")
    study = state.get("automation", {}).get("study")
    if not study or split["space"] != {k: v for k, v in study.items() if k != "observations"}:
        raise ValueError("优化空间与冻结记录不一致。")
    database = folder / "inputs/isolated.sqlite3"
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        if (materials.dataset(db, state["card"]["pool"]["dataset"])["sha"] != split["source_sha"]
                or materials.mp_release(db)["version"] != split["version"]):
            raise ValueError("项目材料快照发生变化，请重新登记分组。")
    return split


def bind(run, state, split):
    """Derive both cards from a single decision. Only the control identities may differ."""
    gate = state["validation"]
    decision = read(run / "decision.json")
    if decision.get("split_sha256") != gate["sha256"] or gate["round"] != run.name:
        raise ValueError("当前轮次与冻结分组不匹配。")
    policy = dict(max_trials=1, variants=[], **split["space"]["limits"])
    base = split["card"]
    space = split["space"]
    params = decision["params"]
    if (params.keys() != space["dims"].keys()
            or any(v not in space["dims"][k] for k, v in params.items())):
        raise ValueError("当前参数超出冻结的优化范围。")
    candidate = bayes.proposal(base, dict(space, observations=[]), params, decision["engine"])
    if not candidate or any(candidate[k] != decision[k] for k in ("models", "variant", "profile")):
        raise ValueError("当前模型、初筛门槛或排序权重与冻结参数不一致。")
    development = autopilot.protocol_card(dict(base, controls=split["development"]), policy, decision)
    if development != read(run / "pilot/approved.json") or digest(run / "goal.json") != gate["goal_sha256"]:
        raise ValueError("开发组通过的方案已变更。")
    return autopilot.protocol_card(dict(base, controls=split["blind"]), policy, decision)


def verify(run, state, database):
    gate = state.get("validation")
    if not gate:
        if (run / "decision.json").is_file() and "split_sha256" in read(run / "decision.json"):
            raise ValueError("缺少本次优化的独立盲测记录。")
        return
    if gate["status"] != "passed" or not gate.get("quality") or gate["quality"]["status"] != "passed":
        raise ValueError("独立盲测通过后才能正式建池。")
    split = manifest(run.parent.parent, state)
    path = run / "blind-goal.json"
    if read(path) != bind(run, state, split):
        raise ValueError("盲测方案与开发组通过的方案不一致。")
    data = models.catalog()
    raw, goal, args, selected = screen.recipe(path, data, database)
    info = screen.model_info(goal, data, selected)
    with closing(materials.connect(database)) as db:
        proof = pilot.verify(run / "blind", path, raw, args, db, info, selected)
    if (proof["attempts"] != 1 or proof["run_id"] != gate["run_id"]
            or proof["quality"] != gate["quality"] or proof["results_sha256"] != gate["results_sha256"]):
        raise ValueError("盲测验收记录与原始结果不一致。")


def describe(gate):
    parts = []
    for key, label in (("development", "开发组"), ("blind", "独立盲组")):
        group = gate[key]
        parts.append(f"{label} {group['total']} 个（正 {group['positive']}、负 {group['negative']}）")
    return "，".join(parts)


def report_text(state):
    gate = state["validation"]
    study = state["automation"]["study"]
    rows = ["### 开发回测与独立盲测", "",
            "| 阶段 | Recall@K | 负对照入围率 | 压缩率 | 入围 / 输入 |", "|---|---:|---:|---:|---:|"]
    for name, q in (("开发组", state["pilot"]), ("独立盲组", gate["quality"])):
        metrics = " | ".join(prescreen.percent(q[k]) for k in bayes.METRICS)
        rows.append(f"| {name} | {metrics} | {q['shortlisted']} / {q['total']} |")
    rows.extend(["", "### 贝叶斯优化记录", "",
                 "| 轮次 | 选点方法 | 方案调整 | Recall@K | 负对照入围率 | 压缩率 |",
                 "|---|---|---|---:|---:|---:|"])
    for obs in study["observations"]:
        metrics = " | ".join(prescreen.percent(v) for v in obs["values"])
        rows.append(f"| {obs['round']} | {obs['engine']} | {obs['label']} | {metrics} |")
    if len(study["observations"]) == 1:
        rows.extend(["", "基线已通过，未触发后续选点。"])
    note = (f"贝叶斯优化 · Optuna {study['version']} · 多目标 TPE，初始种子 {study['seed']}，"
            f"开发组实测 {len(study['observations'])} 版，K = {state['card']['shortlist']}。"
            f"{describe(gate)}。按化学式隔离，盲测只验收一次。分组记录 SHA-256 为 {gate['sha256']}。"
            "MP 对照可能与预训练数据重合，小样本结果仅评价本项目初筛。")
    if gate["development"]["total"] <= state["card"]["shortlist"]:
        note += "开发组人数未超过 K，本轮只能检验门槛，无法检验竞争排名。"
    return "\n".join(rows), note
