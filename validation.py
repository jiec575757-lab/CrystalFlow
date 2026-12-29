"""Project-local frozen splits and independent, single-use admission to formal screening."""
from collections import Counter
from contextlib import closing
from hashlib import sha256
import re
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


def frozen_card(split, decision, group):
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
    return autopilot.protocol_card(dict(base, controls=split[group]), policy, decision)


def bind(run, state, split):
    """Derive both cards from a single decision. Only the control identities may differ."""
    gate = state["validation"]
    decision = read(run / "decision.json")
    if decision.get("split_sha256") != gate["sha256"] or gate["round"] != run.name:
        raise ValueError("当前轮次与冻结分组不匹配。")
    development = frozen_card(split, decision, "development")
    if development != read(run / "pilot/approved.json") or digest(run / "goal.json") != gate["goal_sha256"]:
        raise ValueError("开发组通过的方案已变更。")
    return frozen_card(split, decision, "blind")


def historical(folder, number, version):
    try:
        return _historical(folder, number, version)
    except (OSError, KeyError, TypeError, sqlite3.Error) as exc:
        raise ValueError("历史方案的输入或计算记录不完整，请核查原轮次。") from exc


def _historical(folder, number, version):
    """Resolve a server-side pilot, including the split used by that round, never the latest split."""
    if (not isinstance(number, str) or not re.fullmatch(r"r[0-9]+", number)
            or not isinstance(version, str) or not re.fullmatch(r"v[0-9]+", version)):
        raise ValueError("请选择已测试的轮次与方案版本。")
    run = folder / "rounds" / number
    directory = run / "pilot"
    if (run / "selection.json").exists() or not (directory / "pilot.json").is_file():
        raise ValueError("请选择原始经典材料测试记录。")
    attempts = read(directory / "pilot.json")["attempts"]
    attempt = next((a for a in attempts if a["trial"] == version), None)
    if not attempt:
        raise ValueError("本轮缺少所选测试版本。")
    design = read(directory / f"{version}-inputs/design.json")
    source = run / "goal.json" if version == "v01" else directory / f"{version}-goal.json"
    if design != read(source):
        raise ValueError("所选版本的任务卡与前测输入不一致。")
    decision = read(run / "decision.json") if (run / "decision.json").is_file() else {}
    split_id = decision.get("split_sha256")
    if split_id:
        path = next((p for p in (folder / "validation").glob("s*.json") if digest(p) == split_id), None)
        if not path or design != frozen_card(read(path), decision, "development"):
            raise ValueError("所选方案与原轮次冻结的分组、模型或参数不符。")
    database = folder / "inputs/isolated.sqlite3"
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        metadata, result = pilot.completed(directory, attempt, db)
        trial = metadata["runtime"]["trial"]
        if (trial["card"] != materials.fingerprint(design)
                or trial["source"] != materials.dataset(db, design["pool"]["dataset"])["sha"]
                or trial["mp"] != materials.mp_release(db)):
            raise ValueError("所选方案、材料快照或 MP 版本已变化，请重新前测。")
        pilot.check_exploratory(result["review"])
    blind = "未执行"
    if (run / "blind/pilot.json").is_file():
        log = read(run / "blind/pilot.json")
        blind = log["attempts"][0]["quality"]["verdict"] if len(log["attempts"]) == 1 else "记录不完整"
    weights = metadata["runtime"]["weights"]
    choice = dict(source=f"{number}/{version}", quality=attempt["quality"], blind=blind,
                  results_sha256=attempt["results_sha256"], split_sha256=split_id,
                  weights_sha256=materials.fingerprint({key: w["files"] for key, w in weights.items()}),
                  models={key: w["model"] for key, w in weights.items()})
    design = replay_card(design, run, result["review"]["profile"])
    choice["card_sha256"] = materials.fingerprint(design)
    choice["confirmation"] = materials.fingerprint(choice)
    return design, choice


def replay_card(design, run, profile):
    # A derived trial under pilot/ points back to the original round's pool by absolute path.
    pool = "pool/pool.json"
    if design["candidates"] not in (pool, str(run / pool)):
        raise ValueError("历史任务卡的候选池与原轮次不匹配。")
    if prescreen.active(design)[0] != profile:
        raise ValueError("原初筛判据与当前版本不符，请重新前测。")
    config = dict(design.get("prescreen", {}), max_trials=1)
    return dict(design, candidates=pool, prescreen=config)


def confirm(folder, number, version, confirmation):
    design, choice = historical(folder, number, version)
    if confirmation != choice["confirmation"]:
        raise ValueError("请重新核对并确认选定的历史方案。")
    return design, choice


def check_replay(run, choice, card):
    directory = run / "pilot"
    log = read(directory / "pilot.json")
    if (len(log["attempts"]) != 1 or log["attempts"][0]["trial"] != "v01"
            or read(directory / "v01-inputs/design.json") != card):
        raise ValueError("固定复核与选定方案不一致。")
    result = read(directory / "v01/results.json")
    weights = result["provenance"]["weights"]
    if materials.fingerprint({key: w["files"] for key, w in weights.items()}) != choice["weights_sha256"]:
        raise ValueError("模型权重已变化，请重新前测后选择新版本。")
    pilot.check_exploratory(result["review"])
    return result["review"]["quality"]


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
