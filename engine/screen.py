#!/usr/bin/env python3
"""Run one reproducible bulk-crystal screening round from a JSON goal card."""
import argparse
from contextlib import closing, nullcontext, redirect_stdout
from collections import defaultdict, deque
from copy import deepcopy
import sqlite3
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

sys.dont_write_bytecode = True
import checkpoints
import materials
import matching
import model_loop
import models
import pilot
import prescreen
import review
from screening_report import plan_text, report, screening_phases, screening_stages, validate_context
from structures import (
    BIN, MODELS, POTENTIALS, load_potential, read_bulk, relax,
    sha256, substitute, write,
)

def require(condition, message):
    if not condition:
        raise ValueError(message)


def unique_fields(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), "JSON 中有同名字段")
    return obj


def finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def positive_int(value):
    return type(value) is int and value > 0


def load_goal(card, goal=None):
    if goal is None:
        goal = json.loads(card.read_text(), object_pairs_hook=unique_fields)
    require(isinstance(goal, dict), "任务卡应为 JSON 对象")
    if isinstance(goal.get("candidates"), str):
        path = (card.parent / Path(goal["candidates"]).expanduser()).resolve()
        pool = json.loads(path.read_text(), object_pairs_hook=unique_fields)
        require(isinstance(pool, dict) and isinstance(pool.get("candidates"), list), "材料池应提供候选列表")
        source = pool.get("context")
        require(isinstance(source, dict) and set(source) - {"source_snapshot"} == {"pool_source", "upstream"},
                "材料池 context 需提供来源 pool_source 和取材步骤 upstream")
        validate_context(source, len(pool["candidates"]))
        context = goal.setdefault("context", {})
        require(isinstance(context, dict), "context 应为对象")
        require(not context.keys() & {"pool_source", "upstream", "source_snapshot"},
                "引用材料池时由 pool.json 提供来源、快照和取材步骤")
        context.update(source)
        goal["candidates"] = pool["candidates"]
        for item in goal["candidates"]:
            require(isinstance(item, dict) and isinstance(item.get("cif"), str), "材料池中每条记录需有 CIF 路径")
            item["cif"] = str((path.parent / item["cif"]).resolve())
    return goal


def check_goal(goal, data, before_pool=False):
    required = {"name", "domain", "candidates", "targets", "max_candidates", "relax"}
    # Accept legacy cards while keeping the original input intact for provenance.
    fields = set(goal) - {"context", "dedup", "controls", "prescreen", "shortlist"}
    review.validate_controls(goal.get("controls", []))
    goal["dedup"] = matching.settings(goal.get("dedup", {}))
    require(fields == required, f"任务卡字段有缺失或多余 {sorted(fields ^ required)}")
    require(isinstance(goal["name"], str) and goal["name"].strip(), "请填写任务名")
    require(goal["domain"] == "bulk", "仅支持有序无机体相")
    require(positive_int(goal["max_candidates"]), "预算应为正整数")
    candidates = goal["candidates"]
    require(isinstance(candidates, list) and len(candidates) <= goal["max_candidates"], "候选格式错误或超出预算")
    context = goal.get("context", {})
    validate_context(context, len(candidates))
    require(before_pool or candidates or context.get("upstream"), "候选列表为空且缺少上游统计")
    ids = set()
    for item in candidates:
        name = item["id"]
        require(re.fullmatch(r"[A-Za-z0-9][\w.-]{0,79}", name) and name not in ids, f"无效或重复 ID {name}")
        if "cif" in item:
            require(set(item) - {"sha256", "origin"} == {"id", "cif"} and isinstance(item["cif"], str),
                    f"{name} 请提供 CIF 路径")
            if "origin" in item:
                origin = item["origin"]
                require(isinstance(origin, dict) and set(origin) == {"id", "dataset", "sha256"}
                        and all(isinstance(x, str) and x for x in origin.values())
                        and re.fullmatch(r"[0-9a-f]{64}", origin["sha256"]) and "sha256" in item,
                        f"{name} 的来源记录无效")
            if "sha256" in item:
                require(re.fullmatch(r"[a-f0-9]{64}", item["sha256"]), f"{name} 的 CIF 校验值无效")
        else:
            require(set(item) == {"id", "parent", "replace"} and item["parent"] in ids, f"{name} 需要前面列出的母相")
            require(isinstance(item["replace"], dict) and item["replace"], f"{name} 缺少替换方案")
        ids.add(name)

    options = goal["relax"]
    if options is not None:
        require(set(options) == {"model", "fmax_eV_A", "stress_GPa", "steps"}, "请核对弛豫字段")
        require(options["model"] in POTENTIALS and positive_int(options["steps"]), "势函数名称或步数错误")
        for key in ("fmax_eV_A", "stress_GPa"):
            require(finite(options[key]) and options[key] > 0, f"{key} 应为正数")

    available = models.screen_catalog(data)
    selected = {}
    require(isinstance(goal["targets"], list) and goal["targets"], "至少选择一个性质")
    for rule in goal["targets"]:
        require(isinstance(rule, dict), "每个目标应为对象")
        spec = models.select_rule(rule, available)
        alias = spec["alias"]
        rule["alias"] = alias
        require(alias not in selected, f"{alias} 重复")
        require(rule.get("unit") == spec["unit"], f"{alias} 的单位应为 {spec['unit']}")
        require(set(rule) <= {"alias", "unit", "min", "max", "prefer", "property_id", "weight", "method"},
                f"{alias} 有未知字段")
        require(set(rule) & {"min", "max", "prefer"}, f"{alias} 缺少约束或偏好")
        for bound in ("min", "max"):
            if bound in rule:
                require(finite(rule[bound]), f"{alias} 阈值应为有限数")
        require(rule.get("min", -math.inf) <= rule.get("max", math.inf), f"{alias} 区间颠倒")
        if "prefer" in rule:
            require(rule["prefer"] in ("min", "max") or finite(rule["prefer"]), f"{alias} 排序方式错误")
        selected[alias] = spec
    prescreen.profiles(goal)
    review.validate_expectations(goal)
    return selected


def prepare(item, base, out, parents, entry):
    name = item["id"]
    raw = out / "initial" / f"{name}.cif"
    if "cif" in item:
        source = (base / Path(item["cif"]).expanduser()).resolve()
        entry["source"] = item["cif"]
        if "origin" in item:
            entry["origin"] = item["origin"]
        shutil.copyfile(source, raw)
    else:
        require(item["parent"] in parents, "母相结构不可用")
        atoms = substitute(parents[item["parent"]], item["replace"])
        write(raw, atoms, format="cif")
        entry.update(parent=item["parent"], replace=item["replace"])
    entry.update(initial=str(raw.relative_to(out)), initial_sha256=sha256(raw))
    if "sha256" in item:
        require(entry["initial_sha256"] == item["sha256"], f"{name} 取材后 CIF 校验值发生变化")
    atoms = read_bulk(raw)
    parents[name] = atoms
    entry.update(formula=atoms.get_chemical_formula(mode="metal", empirical=True), atoms=len(atoms))
    return atoms, raw


def duplicate(entry, index, atoms, stage):
    match = index.add(atoms, entry["id"])
    if not match:
        return False
    entry.update(match=match, status="duplicate", excluded_at=stage,
                 reasons=[f"与 {match['representative']} 重复（{match['method']}）"])
    return True


def candidate_pool(goal, base, out, checkpoint, inputs):
    parents = {}
    # Direct inputs are already final. Relaxed candidates can only be compared to
    # historical final states after optimization.
    initial = matching.Index(goal["dedup"], None if goal["relax"] else checkpoint.db)
    entries = []
    pool = []
    for item in goal["candidates"]:
        name = item["id"]
        entry = dict(id=name, status="review", reasons=[], predictions={}, excluded_at="geometry")
        entries.append(entry)
        try:
            atoms, path = prepare(item, base, out, parents, entry)
        except Exception as exc:
            entry["reasons"].append(f"{type(exc).__name__} {exc}")
        if "cif" in item:
            require(entry.get("initial_sha256") == inputs[name], f"{name} 运行期间输入变化")
        if entry["reasons"]:
            continue
        checkpoint.store_structure(path, atoms, entry["initial_sha256"])
        if duplicate(entry, initial, atoms, "initial_duplicate"):
            continue
        pool.append((entry, path, atoms))
    return entries, pool


def prepare_predictions(goal, pool, out, checkpoint, data):
    options = goal["relax"]
    final = matching.Index(goal["dedup"], checkpoint.db) if options else None
    calculator = None
    for entry, path, atoms in pool:
        name = entry["id"]
        entry["excluded_at"] = "structure"
        if options:
            path = out / "relaxed" / (name + ".cif")
            cached = checkpoint.relaxed(entry["initial_sha256"], path)
            if cached is None and calculator is None:
                weight = data["weights"][checkpoint.info["potential"]]
                calculator = load_potential(options["model"], weight["files"])
            try:
                entry["relax"] = cached or relax(atoms, calculator, options, path)
                atoms = read_bulk(path)
            except Exception as exc:
                entry["reasons"].append(f"{type(exc).__name__} {exc}")
                continue
            if not entry["relax"]["converged"]:
                entry["reasons"].append("达到步数上限，残余力或应力超限")
            entry["relax_cached"] = cached is not None
        elif "replace" in entry:
            entry["reasons"].append("替换构型尚未弛豫")
        entry.update(cif=str(path.relative_to(out)), sha256=sha256(path))
        if options:
            checkpoint.store_structure(path, atoms, entry["sha256"])
            if not entry["reasons"] and not entry["relax_cached"]:
                checkpoint.save_relaxation(entry)
        if entry["reasons"] or (final and duplicate(entry, final, atoms, "final_duplicate")):
            continue
        entry["status"] = "ready"
        del entry["excluded_at"]


def accept(pred, entry, spec, checkpoint, cached=False):
    alias = spec["alias"]
    require(pred["sha256"] == entry["sha256"] and pred["atoms"] == entry["atoms"], "输出与输入结构不匹配")
    require(pred["model"] == spec["model"] and pred["unit"] == spec["unit"], "权重或单位不符")
    require(pred["outputs"] == 1 and finite(pred["value"]) and isinstance(pred["flags"], list), "预测值无效")
    require(alias == pred["alias"] and alias not in entry["predictions"], "模型返回重复或错误的字段")
    result = dict(pred, input=entry["cif"], property_id=spec["property_id"], method=spec["method"],
                  weight=spec["weight"], cached=cached)
    entry["predictions"][alias] = result
    if not cached and not pred["flags"]:
        checkpoint.save_prediction(entry, spec, result)


def alignn_batch(entries, spec, out, checkpoint):
    paths = {str(out / row["cif"]): row for row in entries}
    proc = subprocess.run([models.PREDICT, "-m", spec["alias"], *paths], capture_output=True, text=True)
    if proc.returncode:
        if len(entries) > 1:
            mid = len(entries) // 2
            alignn_batch(entries[:mid], spec, out, checkpoint)
            alignn_batch(entries[mid:], spec, out, checkpoint)
        else:
            entries[0]["reasons"].append(proc.stderr.strip()[-600:] or "ALIGNN 推理失败")
        return
    predictions = json.loads(proc.stdout)
    require(len(predictions) == len(paths), "ALIGNN 批次返回条数有误")
    with checkpoint.db:
        for pred in predictions:
            accept(pred, paths[pred["input"]], spec, checkpoint)


def predict(entries, selected, out, checkpoint, data):
    by_weight = defaultdict(list)
    for spec in selected.values():
        by_weight[spec["weight"]].append(spec)
    for weight, specs in by_weight.items():
        pending = []
        for entry in entries:
            missing = []
            for spec in specs:
                pred = checkpoint.prediction(entry, spec)
                if pred is None:
                    missing.append(spec)
                else:
                    accept(pred, entry, spec, checkpoint, cached=True)
            if not missing:
                continue
            if specs[0]["family"] == "04-ALIGNN":
                pending.append(entry)
                continue
            try:
                values = models.predict_scalars(data, missing, out / entry["cif"], entry["atoms"])
            except (ValueError, OSError, KeyError, TypeError) as exc:
                entry["reasons"].append(f"{weight} {exc}")
                continue
            with checkpoint.db:
                for spec, pred in zip(missing, values, strict=True):
                    accept(pred, entry, spec, checkpoint)
        for start in range(0, len(pending), 128):
            alignn_batch(pending[start:start + 128], specs[0], out, checkpoint)


def decide(entry, rules):
    flags, failed, ranking = list(entry["reasons"]), [], []
    failed_targets = []
    for rule in rules:
        alias = rule["alias"]
        result = entry["predictions"].get(alias)
        if result is None:
            flags.append(f"{alias} 缺失")
            continue
        flags.extend(f"{alias} {flag}" for flag in result["flags"])
        value = result.get("value")
        if not finite(value):
            flags.append(f"{alias} 无有效数值")
            continue
        if value < rule.get("min", -math.inf):
            failed.append(f"{alias} 低于 {rule['min']} {rule['unit']}")
            failed_targets.append(alias)
        elif value > rule.get("max", math.inf):
            failed.append(f"{alias} 高于 {rule['max']} {rule['unit']}")
            failed_targets.append(alias)
        pref = rule.get("prefer")
        if pref == "min":
            ranking.append(value)
        elif pref == "max":
            ranking.append(-value)
        elif pref is not None:
            ranking.append(abs(value - pref))
    entry["reasons"] = flags + failed
    entry["failed_targets"] = failed_targets
    if flags:
        entry.update(status="review", excluded_at="prediction")
    elif failed:
        entry.update(status="fail", excluded_at="target:" + failed_targets[0])
    else:
        entry["status"] = "pass"
        entry.pop("excluded_at", None)
    return ranking


def execute(card, goal, data, selected, dest, checkpoint, inputs, links, start):
    (dest / "initial").mkdir(exist_ok=True)
    if goal["relax"]:
        (dest / "relaxed").mkdir(exist_ok=True)
    with redirect_stdout(sys.stderr):
        rows, pool = candidate_pool(goal, card.parent, dest, checkpoint, inputs)
        prepare_predictions(goal, pool, dest, checkpoint, data)
        del pool
    for item, row in zip(goal["candidates"], rows, strict=True):
        row["mp"] = links[row["id"]]
        if "cif" in item:
            item["cif"] = f"initial/{item['id']}.cif"
            if inputs[item["id"]]:
                item.setdefault("sha256", inputs[item["id"]])
    checkpoints.save(dest / "goal.json", goal)
    ready = [row for row in rows if row["status"] == "ready"]
    predict(ready, selected, dest, checkpoint, data)
    _, rules = prescreen.active(goal)
    for row in ready:
        row["order_key"] = decide(row, rules)
    passed = prescreen.rank_passed(rows, prescreen.rank_weights(goal))
    for rank, row in enumerate(passed, 1):
        row["rank"] = rank
    queue = [{k: row[k] for k in ("rank", "id", "cif", "sha256")} for row in passed]
    stages = screening_stages(goal, selected, rows, queue)
    phases = screening_phases(goal, selected, stages)
    assessment = review.assess(goal, selected, rows, checkpoint.info.get("controls", []), dest)
    seconds = round(time.monotonic() - start, 3)
    result = dict(run_id=checkpoint.id, provenance=checkpoint.info, cache=checkpoint.cache, seconds=seconds,
                  phases=phases, stages=stages, candidates=rows, review=assessment)
    checkpoints.save(dest / "queue.json", queue)
    checkpoints.save(dest / "results.json", result)
    content = report(goal, selected, rows, queue, seconds, stages, checkpoint.record, checkpoint.info,
                     assessment=assessment)
    tmp = dest / "report.md.tmp"
    tmp.write_text(content)
    tmp.replace(dest / "report.md")
    checkpoint.finish(rows)
    print(dest / "report.md")
    return result


def model_info(goal, data, selected):
    potential = None
    if goal["relax"]:
        family = MODELS[POTENTIALS[goal["relax"]["model"]]]
        potential, = [k for k, w in data["weights"].items() if w["model"] == family]
        python = Path(data["models"][family]["environment"]["executable"])
        if Path(sys.executable).resolve() != python.resolve():
            os.execv(python, [str(python), "-B", str(Path(__file__).resolve()), *sys.argv[1:]])
    return checkpoints.provenance(data, selected, potential)


def recipe(card, data, db_path):
    raw = json.loads(card.read_text(), object_pairs_hook=unique_fields)
    require(isinstance(raw, dict), "任务卡应为 JSON 对象")
    args = pilot.pool_options(card, raw, db_path)
    goal = deepcopy(raw)
    goal.pop("pool", None)
    if args:
        goal["candidates"] = []
        require(isinstance(goal.get("context", {}), dict), "context 应为对象")
        require(not goal.get("context", {}).keys() & {"pool_source", "upstream", "source_snapshot"},
                "计划取材时由 pool 提供来源、快照和取材步骤")
    elif isinstance(raw.get("candidates"), str):
        raise ValueError("正式筛选前请在原始任务卡填写 pool 取材规则，先运行 --pilot")
    selected = check_goal(goal, data, before_pool=bool(args))
    return raw, goal, args, selected


def inputs_for(card, goal):
    inputs = {}
    for item in goal["candidates"]:
        if "cif" in item:
            path = (card.parent / Path(item["cif"]).expanduser()).resolve()
            inputs[item["id"]] = sha256(path) if path.is_file() else None
    return inputs


def calculate(card, goal, data, selected, dest, resume, db_path, db, info, start, ledger=None, exits=None):
    inputs = inputs_for(card, goal)
    with db:
        if not db.in_transaction:
            db.execute("BEGIN")
        refs = matching.references(db, goal["dedup"])
        source_info, links = materials.screening_sources(db, goal, inputs)
        info["controls"] = review.locate_controls(goal, inputs, links, db, ledger)
        for control in info["controls"]:
            key = control.get("mp_id") or control.get("sha256")
            if exits and key in exits and not control["submitted_ids"]:
                control["pool_exits"] = exits[key]
    info.update(source_info)
    info["database"]["reference_datasets"] = refs["datasets"]
    with checkpoints.locked(dest, resume):
        checkpoint = checkpoints.Checkpoint(db, db_path, dest, resume, goal, info, inputs, refs)
        return execute(card, goal, data, selected, dest, checkpoint, inputs, links, start)


def rehearse(cards, folder, db_path):
    data = models.catalog()
    attempts = []
    frozen = None
    pending = deque((card, None, None) for card in cards)
    seen, verified = set(), {}
    initial_models = {}
    frozen_source = None
    stage = None
    while pending:
        card, switch, base = pending.popleft()
        version = f"v{len(attempts) + 1:02d}"
        if switch:
            card = folder / (version + "-goal.json")
            derived = model_loop.rebind(*base, switch["aliases"])
            if stage:
                derived.setdefault("prescreen", {})["active"] = stage
            checkpoints.save(card, derived)
        start = time.monotonic()
        raw, goal, args, selected = recipe(card, data, db_path)
        if args:
            require(not folder.is_relative_to(args.out), "请将测试目录置于待建材料池之外")
            require(args.dataset or not folder.is_relative_to(args.source), "请将测试目录置于原始 CIF 目录之外")
        config = goal.get("prescreen", {})
        if stage is None:
            stage = config.get("active", 0)
            plans = prescreen.profiles(goal)
            stages = deque(prescreen.screening_profiles(plans, stage))
            stages.popleft()
            budget = config.get("max_trials", 36)
        require(config.get("active", 0) == stage, "备选卡须从同一预登记方案开始")
        key = pilot.frozen_targets(goal, selected)
        require(frozen is None or frozen == key, "备选卡改变了物理量、指定方法、判据、偏好、去重、弛豫或对照")
        frozen = key
        aliases = tuple(selected)
        if not switch:
            base = card, raw, aliases
            # A supplied card takes priority over a scheduled automatic variant.
            pending = deque(item for item in pending if not item[1] or item[1]["aliases"] != aliases)
        if aliases in initial_models and initial_models[aliases][0] == stage:
            raise ValueError("重复的备选模型组合")
        initial_models[aliases] = (stage, version, base)
        info = model_info(goal, data, selected)
        if not attempts:
            folder.mkdir(parents=True, exist_ok=False)
        inputs = folder / (version + "-inputs")
        inputs.mkdir()
        checkpoints.save(inputs / "design.json", raw)
        with closing(materials.connect(db_path, create=not args or not args.dataset)) as db:
            db.execute("BEGIN")
            refs = matching.references(db, goal["dedup"])
            info["trial"] = pilot.identity(card, raw, args, db, info, refs)
            source = {k: info["trial"][k] for k in ("source", "mp", "references")}
            if args:
                source["pool"] = (args.dataset, args.allow, args.contains, args.max_atoms, args.limit)
            require(frozen_source is None or source == frozen_source, "换模期间取材、MP 数据或参考范围变化，请重新测试")
            frozen_source = source
            sample, exits = pilot.sample(card, raw, args, db, inputs)
            check_goal(sample, data)
            result = calculate(card, sample, data, selected, folder / version, False, db_path,
                               db, info, start, exits=exits)
        problems, notes = {}, []
        assessment = result["review"]
        quality = assessment["quality"]
        if not pilot.passed(assessment):
            problems = model_loop.diagnose(goal, assessment, result["candidates"])
            blocked = (quality["recall"] is None or quality["negative_rate"] is None
                       or any(c["role"] != "reference" and not c["evaluated"] and c["outcome"] != "prediction"
                              for c in assessment["controls"]))
            if blocked:
                pending.clear()
                notes.append("先核对标签或晶相可达性。")
            elif len(attempts) + 1 >= budget:
                pending.clear()
                notes.append(f"已达到 {budget} 版预算，停止复测。")
            else:
                choices, notes = model_loop.options(data, goal, problems, result["candidates"], verified)
                for old, new, variant in model_loop.substitutions(aliases, choices, seen):
                    change = dict(parent=version, previous=old, replacement=new, aliases=variant)
                    pending.append((None, change, base))
                if not pending and stages:
                    stage = stages.popleft()
                    seen = set(initial_models)
                    for variant, (parent_stage, parent, source_card) in initial_models.items():
                        change = dict(parent=parent, previous=plans[parent_stage][0],
                                      replacement=plans[stage][0], aliases=variant)
                        pending.append((None, change, source_card))
        if pilot.record(folder, attempts, card, folder / version, result, switch, problems, notes, bool(pending)):
            print(f"通过的任务卡 {card}")
            return
    raise SystemExit(f"典型材料测试未通过，已停止建池。请查看 {folder / 'report.md'}")


def build_pool(card, folder, db_path, selected_from=None):
    data = models.catalog()
    raw, goal, args, selected = recipe(card, data, db_path)
    info = model_info(goal, data, selected)
    with closing(materials.connect(db_path)) as db:
        db.execute("BEGIN")
        proof = pilot.verify(folder, card, raw, args, db, info, selected, selected_from)
        pilot.build(args, db, proof)


def run(card, dest, resume, db_path, plan=False, tested=None, selected_from=None):
    start = time.monotonic()
    data = models.catalog()
    raw = json.loads(card.read_text(), object_pairs_hook=unique_fields)
    require(isinstance(raw, dict), "任务卡应为 JSON 对象")
    source = raw.get("candidates")
    args = pilot.pool_options(card, raw, db_path)
    proof = None
    ledger = None
    if dest is not None:
        if args:
            proof = pilot.receipt(args)
            tested = Path(proof["directory"])
        else:
            require(isinstance(source, list) and tested,
                    "请先运行 --pilot。库或目录取材需填写 pool，给定结构清单需指定 --tested 测试目录")
    if args and dest is None and not (args.out / "pool.json").is_file():
        _, goal, args, selected = recipe(card, data, db_path)
        model_info(goal, data, selected)
        if plan:
            issues = review.plan_issues(goal, selected, before_pool=True)
            print(plan_text(goal, selected, [], issues, pending=raw["pool"]))
        else:
            print(json.dumps(list(selected.values()), ensure_ascii=False, indent=2))
        return
    if isinstance(source, str):
        ledger = (card.parent / Path(source).expanduser()).resolve().with_name("sources.jsonl")
    prepared = deepcopy(raw)
    prepared.pop("pool", None)
    goal = load_goal(card, prepared)
    selected = check_goal(goal, data)
    info = model_info(goal, data, selected)
    options = goal["dedup"]
    if dest is None and not plan:
        if options["reference_runs"] or options["reference_datasets"]:
            with closing(materials.connect(db_path)) as db:
                matching.references(db, options)
        print(json.dumps(list(selected.values()), ensure_ascii=False, indent=2))
        return
    if plan:
        inputs = inputs_for(card, goal)
        needs_db = db_path.is_file() or options["reference_runs"] or options["reference_datasets"]
        connection = closing(materials.connect(db_path)) if needs_db else nullcontext()
        with connection as db:
            links = {}
            if db is not None:
                db.execute("BEGIN")
                matching.references(db, options)
                _, links = materials.screening_sources(db, goal, inputs)
            controls = review.locate_controls(goal, inputs, links, db, ledger)
            issues = review.plan_issues(goal, selected)
            for item in goal["candidates"]:
                if "cif" in item and (not inputs[item["id"]] or
                                      item.get("sha256", inputs[item["id"]]) != inputs[item["id"]]):
                    issues.append(f"{item['id']} 的输入 CIF 缺失或哈希不符。")
            print(plan_text(goal, selected, controls, issues))
        return
    with closing(materials.connect(db_path)) as db:
        db.execute("BEGIN")
        checked = pilot.verify(tested, card, raw, args, db, info, selected, selected_from)
        require(not proof or proof == checked, "建池与当前测试记录不一致")
        info["pilot"] = checked
        result = calculate(card, goal, data, selected, dest, resume, db_path, db, info, start, ledger)
    rows = result["candidates"]
    if rows and all(row["status"] == "review" for row in rows):
        raise SystemExit("本轮无可判定的候选，请查看报告和逐项异常记录")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("goal", type=Path, help="原始 JSON 任务卡")
    parser.add_argument("--db", type=Path, default=materials.DEFAULT_DB)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="核对任务卡、模型、参考范围与单位")
    mode.add_argument("--plan", action="store_true", help="预览七步方案，核查对照覆盖与筛选条件")
    mode.add_argument("--pilot", type=Path, help="测试典型材料，按三项指标自动换模和调整初筛门槛，写入新目录")
    mode.add_argument("--build-pool", type=Path, help="核验指定测试目录，按通过的任务卡建池")
    parser.add_argument("--alternative", type=Path, action="append", default=[], help="优先于自动换模的同目标备选任务卡")
    parser.add_argument("--tested", type=Path, help="给定结构清单的前置测试目录")
    parser.add_argument("--selected-from", help="人工确认的历史方案 rNN/vNN，使用单版复核作探索性筛选")
    mode.add_argument("--out", type=Path, help="新建本轮输出目录")
    mode.add_argument("--resume", type=Path, help="接续中断或有待处理项的本轮目录")
    args = parser.parse_args()
    try:
        database = args.db.expanduser().resolve()
        require(not args.alternative or args.pilot, "--alternative 需配合 --pilot")
        require(args.selected_from is None or args.build_pool or args.out or args.resume,
                "--selected-from 仅用于已确认方案的建池、筛选或接续")
        if args.pilot:
            rehearse([p.resolve() for p in [args.goal, *args.alternative]], args.pilot.resolve(), database)
        elif args.build_pool:
            build_pool(args.goal.resolve(), args.build_pool.resolve(), database, args.selected_from)
        else:
            dest = args.out or args.resume
            run(args.goal.resolve(), dest.resolve() if dest else None, bool(args.resume), database,
                plan=args.plan, tested=args.tested.resolve() if args.tested else None,
                selected_from=args.selected_from)
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))
