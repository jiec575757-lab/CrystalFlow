"""Run small, versioned control sets before allowing a production screening pool."""
from argparse import Namespace
from copy import deepcopy
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory

import checkpoints
import matching
import materials
import model_loop
import pool
import review
import prescreen
from structures import sha256


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def pool_options(card, raw, database):
    """Read sourcing rules without opening or creating the future pool."""
    recipe = raw.get("pool")
    if recipe is None:
        return None
    if not isinstance(recipe, dict) or recipe.keys() - {"dataset", "directory", "allow", "contains", "max_atoms", "limit"}:
        raise ValueError("请核对 pool 的来源、元素与规模字段")
    if bool(recipe.get("dataset")) == bool(recipe.get("directory")):
        raise ValueError("pool 应指定 dataset 或 directory 其中一种来源")
    path = raw["candidates"]
    if not isinstance(path, str) or Path(path).name != "pool.json":
        raise ValueError("pool 需配合尚待创建的 candidates 路径，例如 pool/pool.json")
    for key in ("allow", "contains"):
        if not isinstance(recipe.get(key, []), list):
            raise ValueError(f"pool.{key} 应为元素数组")
    source = database if recipe.get("dataset") else (card.parent / recipe["directory"]).resolve()
    out = (card.parent / path).resolve().parent
    args = Namespace(source=source, out=out, dataset=recipe.get("dataset"),
                     allow=recipe.get("allow", []), contains=recipe.get("contains", []),
                     max_atoms=recipe.get("max_atoms"), limit=recipe.get("limit", raw["max_candidates"]))
    pool.check_limits(args)
    if args.limit > raw["max_candidates"]:
        raise ValueError("取材上限超出 max_candidates")
    if not args.dataset and (not source.is_dir() or out.is_relative_to(source)):
        raise ValueError("请提供现有 CIF 目录并将 pool 输出放在其外部")
    return args


def frozen_targets(goal, selected):
    """Allow a new estimator for the same observable, retaining all acceptance criteria."""
    signature = []
    aliases = {}
    for n, rule in enumerate(goal["targets"]):
        aliases[rule["alias"]] = n
        identity = model_loop.observable(selected[rule["alias"]])
        signature.append([identity, {k: rule[k] for k in ("min", "max", "unit", "prefer", "method", "weight")
                                     if k in rule}])
    controls = deepcopy(goal.get("controls", []))
    for control in controls:
        control["expect"] = {aliases[key]: val for key, val in control.get("expect", {}).items()}
    return dict(targets=signature, controls=controls, shortlist=goal["shortlist"], domain=goal["domain"],
                prescreen={k: v for k, v in goal.get("prescreen", {}).items() if k != "active"},
                budget=goal["max_candidates"], relax=goal["relax"], dedup=goal["dedup"])


def identity(card, raw, args, db, info, refs):
    source = None
    if args and args.dataset:
        source = materials.dataset(db, args.dataset)["sha"]
    elif args:
        source = materials.fingerprint({str(p.relative_to(args.source)): sha256(p) for _, p in pool.cif_files(args.source)})
    else:
        source = {item["id"]: sha256(card.parent / Path(item["cif"]).expanduser())
                  for item in raw["candidates"] if "cif" in item}
    runtime = {key: value for key, value in info.items() if key != "git_commit"}
    return dict(card=materials.fingerprint(raw), source=source, mp=materials.mp_release(db),
                references=refs, runtime=materials.fingerprint(runtime))


def sqlite_controls(db, args, controls):
    """Look up strict crystal identities. Only the identified controls get exported."""
    ids = [c["mp_id"] for c in controls if "mp_id" in c]
    if not ids:
        return {}
    if materials.mp_release(db)["dataset"] != args.dataset:
        raise ValueError("任务快照缺少对应的 MP 晶相映射")
    marks = ",".join("?" for _ in ids)
    rows = db.execute(f"""SELECT id,mp_id FROM mp_screening WHERE mp_id IN ({marks})
                          AND match_status IN ('same_cell_8dp','equivalent')""", ids)
    return {r["id"]: r["mp_id"] for r in rows}


def sample(card, raw, args, db, folder):
    """Rehearse eligibility and source-order quotas, never retain background candidates."""
    goal = deepcopy(raw)
    goal.pop("pool", None)
    controls = goal.get("controls", [])
    keys = {c.get("mp_id") or c["sha256"] for c in controls}
    candidates, exits = [], {}
    reached = set()
    if not args:
        supplied = [item for item in raw["candidates"] if "cif" in item]
        inputs = {item["id"]: sha256(card.parent / Path(item["cif"]).expanduser()) for item in supplied}
        _, links = materials.screening_sources(db, raw, inputs)
        for item in supplied:
            name = item["id"]
            matched = keys.intersection((inputs[name], links[name].get("mp_id")))
            if matched:
                reached.update(matched)
                candidates.append(dict(item, cif=str((card.parent / Path(item["cif"]).expanduser()).resolve())))
    else:
        required, allowed = set(args.contains), set(args.allow)
        if args.dataset:
            if any("sha256" in c for c in controls):
                raise ValueError("SQLite 取材用严格 mp_id 对照，原件哈希对照请用 CIF 目录或输入清单")
            lookup = sqlite_controls(db, args, controls)
            records = ((r["id"], dict(r, dataset=args.dataset)) for r in materials.records(db, args.dataset))
        else:
            if any("mp_id" in c for c in controls):
                raise ValueError("CIF 目录取材请提供原件 sha256 对照")
            records = pool.cif_files(args.source)
        rank = 0
        for name, record in records:
            if args.dataset and not lookup:
                break
            meta = {}
            status = pool.select(meta, record, required, allowed, args.max_atoms)
            if status == "selected":
                rank += 1
                if rank > args.limit:
                    status = "limit"
            key = lookup.pop(name, None) if args.dataset else meta.get("sha256")
            if key not in keys:
                continue
            if status != "selected":
                exits.setdefault(key, []).append(dict(id=name, reason=status))
                continue
            reached.add(key)
            item = dict(id=name)
            if args.dataset:
                path = folder / f"{name}.cif"
                path.write_bytes(materials.export_cif(db, record["sha"]))
                item["origin"] = dict(dataset=args.dataset, id=name, sha256=record["sha"])
            else:
                path = record
            item.update(cif=str(path), sha256=sha256(path))
            candidates.append(item)
    goal["candidates"] = candidates
    context = goal.setdefault("context", {})
    context.pop("upstream", None)
    context["pool_source"] = "建池前典型材料测试，仅含按原取材规则可达的对照。"
    context["upstream"] = [dict(name="典型材料测试", method="来源与身份核验", criterion="按冻结方案检查可达性",
                                input=len(candidates) + len(keys - reached), remaining=len(candidates))]
    return goal, exits


def passed(assessment):
    if "quality" in assessment:
        return assessment["quality"]["status"] == "passed"
    metrics = assessment["metrics"]
    return (metrics["positives"] > 0 and metrics["negatives"] > 0
            and metrics["positive_shortlisted"] == metrics["positives"]
            and metrics["negative_evaluated"] == metrics["negatives"] and not metrics["negative_passed"]
            and not assessment["advice"] and not assessment["mismatches"])


def record(folder, attempts, card, trial, result, switch, problems, notes, pending):
    assessment = result["review"]
    details = []
    rows = {row["id"]: row for row in result["candidates"]}
    for item in assessment["controls"]:
        if item["role"] == "reference":
            continue
        correct = item["shortlisted"] if item["role"] == "positive" else not item["shortlisted"]
        if item["evaluated"] and correct:
            continue
        row = rows.get(item.get("representative"), {})
        values = "，".join(f"{key}={p['value']:.6g} {p['unit']}" for key, p in row.get("predictions", {}).items()
                         if prescreen.number(p.get("value")))
        details.append(f"{item['name']}　{item['detail']}。{values}")
    attempt = dict(card=str(card), trial=trial.name, run_id=result["run_id"], passed=passed(assessment),
                   metrics=assessment["metrics"], quality=assessment["quality"], profile=assessment["profile"],
                   advice=assessment["advice"],
                   switch=switch, problems=problems, notes=notes,
                   weights=sorted(result["provenance"]["weights"]), details=details,
                   results_sha256=sha256(trial / "results.json"))
    attempts.append(attempt)
    if attempt["passed"]:
        status, decision = "passed", "通过，使用 approved.json 执行后续步骤"
        (folder / "approved.json").symlink_to(os.path.relpath(card, folder))
    elif pending:
        status, decision = "testing", "本版未通过，继续换模或调整初筛方案"
    elif assessment["quality"]["status"] == "incomplete":
        status, decision = "redesign", "证据不足，暂停建池并核查对照标签、结构可达性和待核预测"
    else:
        status, decision = "exhausted", "本轮方案或预算已用尽，暂停建池并返回方案设计"
    checkpoints.save(folder / "pilot.json", dict(passed=attempt["passed"], status=status,
                     approved_card=str(card) if attempt["passed"] else None, attempts=attempts))
    blind = folder.name == "blind" and card.name == "blind-goal.json"
    lines = ["# 独立盲测" if blind else "# 典型材料测试", "", f"**{decision}**", "",
             ("本组仅验收一次，结果不得用于后续选模或调参。" if blind else
              "同组对照用于选模。正式池竞争排名和独立晶相上的表现须另行核对。"), "",
             prescreen.target_text(assessment["quality"]["limits"]) + "。压缩率以实际提交的测试集为分母。", "",
             "| 版本 | 模型或流程调整 | 正对照召回 | 负对照入围 | 压缩率 | 入围 / 输入 | 待核 | 决策 |",
             "|---|---|---:|---:|---:|---:|---:|---|"]
    for item in attempts:
        q = item["quality"]
        change = item["switch"]
        label = (f"{change['parent']} · {change['previous']} → {change['replacement']}"
                 if change else Path(item["card"]).name)
        lines.append(f"| [{item['trial']}]({item['trial']}/report.md) | {label} · {item['profile']} | "
                     f"{prescreen.percent(q['recall'])} | {prescreen.percent(q['negative_rate'])} | "
                     f"{prescreen.percent(q['compression'])} | {q['shortlisted']}/{q['total']} | "
                     f"{q['pending']} | {q['verdict']} |")
    if attempt["passed"]:
        lines.extend(["", f"[通过的任务卡](approved.json)　`{card}`"])
    for item in attempts:
        lines.extend(["", f"### {item['trial']}　{'、'.join(item['weights'])}", ""])
        for alias, names in item["problems"].items():
            lines.append(f"- 需核查 {alias}　{'、'.join(names)}")
        lines.extend("- " + note for note in item["details"] + item["advice"] + item["notes"])
        if item["passed"]:
            lines.append("本组满足三项初筛要求，分项偏差与原始目标见本版报告。")
    (folder / "report.md").write_text("\n".join(lines) + "\n")
    print(f"{decision}。{folder / 'report.md'}")
    return attempt["passed"]


def completed(folder, attempt, db):
    """Match a specific recorded trial to its database run and immutable results."""
    trial = folder / attempt["trial"]
    path = trial / "results.json"
    if sha256(path) != attempt["results_sha256"]:
        raise ValueError("典型材料测试结果已改变")
    result = read(path)
    run = db.execute("SELECT metadata,path,state FROM runs WHERE id=?", (attempt["run_id"],)).fetchone()
    if not run or run["path"] != str(trial) or run["state"] not in ("complete", "retryable"):
        raise ValueError("原库中缺少已完整结束的典型材料测试")
    metadata = json.loads(run["metadata"])
    runtime = metadata["runtime"]
    if (result["run_id"] != attempt["run_id"] or result["review"]["quality"] != attempt["quality"]
            or result["provenance"]["trial"] != runtime["trial"]
            or result["provenance"]["weights"] != runtime["weights"]):
        raise ValueError("典型材料测试版本、模型或成绩与记录不符")
    rows = {r["id"]: json.loads(r["details"]) for r in db.execute(
        "SELECT id,details FROM candidates WHERE run=?", (attempt["run_id"],))}
    if rows != {r["id"]: r for r in result["candidates"]}:
        raise ValueError("对照明细与数据库不符")
    return metadata, result


def check_exploratory(assessment):
    controls = [c for c in assessment["controls"] if c["role"] != "reference"]
    if any(not c["evaluated"] and c["outcome"] != "prediction" for c in controls):
        raise ValueError("对照晶相不可达或身份待核，请先核对对照与取材范围")
    if not {"positive", "negative"} <= {c["role"] for c in controls if c["evaluated"]}:
        raise ValueError("正负对照各需至少一个可判定晶相，请先补全对照或预测")


def verify(folder, card, raw, args, db, info, selected, selected_from=None):
    """Check the current rehearsal. Manual selection changes only the acceptance decision."""
    log = read(folder / "pilot.json")
    if not log.get("attempts"):
        raise ValueError("缺少典型材料测试版本记录")
    attempt = log["attempts"][-1]
    if selected_from is not None:
        if (not re.fullmatch(r"r[0-9]+/v[0-9]+", selected_from) or len(log["attempts"]) != 1
                or raw.get("prescreen", {}).get("max_trials") != 1 or attempt["trial"] != "v01"
                or folder != card.parent / "pilot" or read(folder / "v01-inputs/design.json") != raw):
            raise ValueError("人工选定须使用单版固定复核记录")
    elif not log["passed"] or not attempt["passed"]:
        raise ValueError("典型材料测试未通过，请返回设计流程")
    metadata, result = completed(folder, attempt, db)
    runtime = metadata["runtime"]
    refs = matching.references(db, matching.settings(raw.get("dedup", {})))
    if runtime.get("trial") != identity(card, raw, args, db, info, refs):
        raise ValueError("任务卡、输入、参考范围、MP 数据或计算版本变化，请重做典型材料测试")
    assessment = review.assess(metadata["goal"], selected, result["candidates"], runtime["controls"],
                               folder / attempt["trial"])
    if selected_from is not None:
        check_exploratory(assessment)
        manifest = card.parent / "selection.json"
        if not manifest.is_file():
            raise ValueError("缺少人工选定的方案记录")
        choice = read(manifest)
        signature = choice.pop("confirmation", None)
        weights = {key: w["files"] for key, w in runtime["weights"].items()}
        if (signature != materials.fingerprint(choice) or choice.get("source") != selected_from
                or choice.get("card_sha256") != materials.fingerprint(raw)
                or choice.get("weights_sha256") != materials.fingerprint(weights)):
            raise ValueError("人工选定的版本、任务卡或模型权重与固定复核不一致")
        if assessment["quality"] != attempt["quality"]:
            raise ValueError("固定复核的成绩与记录不符")
    elif not passed(assessment):
        raise ValueError("复核典型材料记录未通过")
    proof = dict(directory=str(folder), run_id=attempt["run_id"], metrics=assessment["metrics"],
                 quality=assessment["quality"], profile=assessment["profile"],
                 results_sha256=attempt["results_sha256"], attempts=len(log["attempts"]))
    if selected_from is not None:
        proof["selected_from"] = selected_from
    return proof


def build(args, db, proof):
    if args is None:
        raise ValueError("给定输入清单可直接用 --tested 测试目录 --out 筛选目录")
    if args.out.exists():
        raise ValueError("建池需使用新目录，已有材料池请用原卡接续或另建轮次")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=args.out.parent, prefix=".pool-") as tmp:
        staging = Path(tmp)
        total, count = pool.write_pool(args, db if args.dataset else None, staging=staging)
        checkpoints.save(staging / "pilot.json", dict(proof=proof, pool_sha256=sha256(staging / "pool.json"),
                                                     sources_sha256=sha256(staging / "sources.jsonl")))
        staging.rename(args.out)
    print(f"总记录 {total}，选取 {count}。{args.out / 'pool.json'}")


def receipt(args):
    path = args.out / "pilot.json"
    if not path.is_file():
        raise ValueError("缺少通过典型材料测试后的建池记录，请先运行 --pilot 和 --build-pool")
    receipt = read(path)
    if (receipt["pool_sha256"] != sha256(args.out / "pool.json")
            or receipt["sources_sha256"] != sha256(args.out / "sources.jsonl")):
        raise ValueError("建池记录与当前材料池不符")
    return receipt["proof"]
