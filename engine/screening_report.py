"""Build the auditable stage ledger and the six-section screening report."""
from collections import Counter
import re

from review import ROLES, missing_reason
import prescreen

STATUS = {"pass": "达标", "fail": "未达标", "review": "待处理", "duplicate": "重复"}
MP_STATUS = {
    "same_cell_8dp": "同晶胞一致", "equivalent": "结构等价", "similar": "仅相似",
    "ambiguous": "多解", "conflict": "映射冲突", "unmatched": "未匹配",
    "not_installed": "未安装 MP 数据", "other_dataset": "非 MP 关联快照",
    "no_origin": "缺少来源记录", "substitution": "元素替换", "source_mismatch": "来源不符",
    "cif_mismatch": "CIF 缺失或校验不符",
}


def validate_context(context, submitted):
    fields = {"background", "objective", "application", "pool_source", "upstream", "source_snapshot"}
    if not isinstance(context, dict) or set(context) - fields:
        raise ValueError("请核对 context 字段")
    if "source_snapshot" in context:
        snapshot = context["source_snapshot"]
        if (not isinstance(snapshot, dict) or set(snapshot) != {"name", "sha256"}
                or not isinstance(snapshot["name"], str) or not snapshot["name"].strip()
                or not isinstance(snapshot["sha256"], str) or not re.fullmatch("[0-9a-f]{64}", snapshot["sha256"])):
            raise ValueError("source_snapshot 需提供快照名称与 SHA-256")
    for key in context.keys() - {"upstream", "source_snapshot"}:
        if not isinstance(context[key], str) or not context[key].strip():
            raise ValueError(f"context.{key} 应为非空文本")
    stages = context.get("upstream", [])
    if not isinstance(stages, list):
        raise ValueError("upstream 应为按执行顺序排列的步骤列表")
    previous = None
    for step in stages:
        if not isinstance(step, dict) or set(step) != {"name", "method", "criterion", "input", "remaining"}:
            raise ValueError("上游步骤需给出 name、method、criterion、input 和 remaining")
        for field in ("name", "method", "criterion"):
            if not isinstance(step[field], str) or not step[field].strip():
                raise ValueError(f"上游步骤 {field} 应为非空文本")
        start, end = step["input"], step["remaining"]
        if type(start) is not int or type(end) is not int or not 0 <= end <= start:
            raise ValueError("上游步骤计数应满足 0 ≤ 剩余数 ≤ 输入数，且均为整数")
        if previous is not None and start != previous:
            raise ValueError("上游相邻步骤的输入数与剩余数不衔接")
        previous = end
    if stages and previous != submitted:
        raise ValueError("上游最后一步剩余数与任务卡候选数不符")


def criterion(rule, preference=True):
    parts = []
    for key, sign in (("min", "≥"), ("max", "≤")):
        if key in rule:
            parts.append(f"{sign} {rule[key]} {rule['unit']}")
    if preference and "prefer" in rule:
        pref = rule["prefer"]
        label = {"min": "越低越优先", "max": "越高越优先"}.get(pref, f"优先接近 {pref} {rule['unit']}")
        parts.append(label)
    return "，".join(parts) or "仅参与排序"


def screening_stages(goal, selected, rows, queue):
    """Attribute each exclusion once, in the same order used for decisions."""
    stages = []
    for step in goal.get("context", {}).get("upstream", []):
        stages.append({**step, "removed": step["input"] - step["remaining"]})
    if len(rows) != len(goal["candidates"]):
        raise ValueError("结果条数与任务卡不符")
    exits = Counter(row.get("excluded_at") for row in rows if row["status"] != "pass")
    passed = sum(row["status"] == "pass" for row in rows)
    current = len(rows)

    def add(key, name, method, rule, removed=None):
        nonlocal current
        if removed is None:
            removed = exits.pop(key, 0)
        remaining = current - removed
        stages.append(dict(key=key, name=name, method=method, criterion=rule,
                           input=current, removed=removed, remaining=remaining))
        current = remaining

    if None in exits:
        # Older archived results have no stage IDs. Avoid inventing per-step counts.
        add("legacy", "历史筛选合计", "见归档任务卡", "原记录缺少逐步去向", len(rows) - passed)
    elif current:
        add("geometry", "结构准入", "ASE 读取与几何检查", "单一有序三维晶体，检查占位、空隙和最短距离")
        opts = goal.get("dedup", {})
        method = "同晶胞几何匹配"
        if opts.get("mode") == "global":
            method = (f"同晶胞匹配及 StructureMatcher，ltol={opts['ltol']}，"
                      f"stol={opts['stol']}，角度容差 {opts['angle_tol']}°，保留实际尺度")
        options = goal["relax"]
        refs = ""
        if opts.get("reference_runs") or opts.get("reference_datasets"):
            refs = f"，排除与指定的 {len(opts['reference_runs'])} 轮、{len(opts['reference_datasets'])} 个快照重复的结构"
        add("initial_duplicate", "池内去重", method, "按最简成分分组，等价结构保留首条" + ("" if options else refs))
        if options:
            add("structure", "零外压全胞弛豫", options["model"] + " / ASE BFGS",
                f"最大力 ≤ {options['fmax_eV_A']} eV/Å，最大应力分量绝对值 ≤ {options['stress_GPa']} GPa，"
                f"最多 {options['steps']} 步")
        else:
            add("structure", "原结构直算", "原始 CIF", "未弛豫的任务卡替换构型转待处理")
        if options or exits.get("final_duplicate"):
            add("final_duplicate", "终态回查候选池", method, "收敛到同一结构时保留首个有效代表" + refs)
        families = dict.fromkeys(s.get("family", "ALIGNN") for s in selected.values())
        add("prediction", "批量预测与质量检查", "、".join(families), "各项结果齐全且无异常标记")
        for rule in prescreen.active(goal)[1]:
            alias = rule["alias"]
            spec = selected[alias]
            add("target:" + alias, spec["property"], f"{spec.get('family', 'ALIGNN')} / {spec['model']} ({alias})",
                criterion(rule, preference=False))
        if exits or current != passed:
            raise ValueError("筛选阶段计数与达标数不符")
    if len(queue) != min(passed, goal["shortlist"]):
        raise ValueError("入围数与排序名额不符")
    weights = prescreen.rank_weights(goal)
    method = "按任务卡偏好依次排序"
    if weights:
        aliases = [r["alias"] for r in prescreen.active(goal)[1] if "prefer" in r]
        method = "加权百分位秩，低值优先，" + "、".join(f"{k} {w:.3%}" for k, w in zip(aliases, weights, strict=True))
    add("shortlist", "排序与入围", method, f"最多 {goal['shortlist']} 个，平局按输入顺序",
        passed - len(queue))
    return stages


def clean(value):
    return " ".join(str(value).splitlines()).replace("|", "／").strip()


def screening_phases(goal, selected, stages):
    start = stages[0]["input"]
    end = stages[-1]["remaining"]
    boundary = next((s["remaining"] for s in stages if s.get("key") == "initial_duplicate"), None)
    if boundary is None:
        if any(s.get("key") == "legacy" for s in stages):
            return []
        boundary = 0
    method = "StructureMatcher" if goal.get("dedup", {}).get("mode") == "global" else "同晶胞匹配"
    preparation = goal["relax"]["model"] + " 弛豫与终态回查" if goal["relax"] else "原结构直算"
    models = "、".join(dict.fromkeys(f"{spec.get('family', 'ALIGNN')} / {alias}"
                                    for alias, spec in selected.items()))
    return [
        dict(key="pool", name="候选池筛选", method=f"取材、几何检查、{method} 去重",
             input=start, removed=start - boundary, remaining=boundary),
        dict(key="properties", name="多目标性质筛选",
             method=f"{preparation}，{models}，按门槛和偏好取前 {goal['shortlist']} 名",
             input=boundary, removed=boundary - end, remaining=end),
    ]


def plan_text(goal, selected, controls, issues, pending=None):
    context = goal.get("context", {})
    upstream = context.get("upstream", [])
    criteria = "，".join(f"{r['alias']} {criterion(r)}" for r in prescreen.active(goal)[1])
    methods = "、".join(f"{s['family']} / {s['weight']}" for s in selected.values())
    preparation = goal["relax"]["model"] + " 弛豫后预测" if goal["relax"] else "原结构直算"
    scope = "，".join(s["criterion"] for s in upstream) or context.get("pool_source", "任务卡给定结构")
    if pending:
        source = pending.get("dataset") or pending.get("directory")
        scope = f"计划来源 {source}，最多 {pending.get('limit', goal['max_candidates'])} 条"
        for key, label in (("allow", "允许"), ("contains", "必含")):
            if pending.get(key):
                scope += f"，{label} " + "、".join(pending[key])
        if pending.get("max_atoms"):
            scope += f"，每胞 ≤ {pending['max_atoms']} 个原子"
        scope += "。待通过后建池"
    else:
        scope += f"。提交 {len(goal['candidates'])} 条"
    lines = [
        "1 明确需求　" + context.get("objective", goal["name"]) + " " + context.get("application", ""),
        "2 设计流程　候选池筛选 → 多目标性质筛选。正负对照只用于回测。",
        "3 匹配模型　" + methods,
        "4 典型材料测试　" + prescreen.target_text(prescreen.thresholds(goal.get("prescreen", {})))
        + "。按顺序换模、调参、重排流程。方案为 " + " → ".join(n for n, _ in prescreen.profiles(goal)) + "。",
        f"5 确定候选池　{scope}，运行时检查几何并按 {goal['dedup']['mode']} 去重。",
        f"6 多目标筛选　{preparation}。{criteria}。",
        f"7 输出结构　最多 {goal['shortlist']} 个 CIF，附名单、全量记录和六节报告。",
    ]
    if pending:
        for item in goal.get("controls", []):
            lines.append(f"{ROLES[item['role']]}　{item['name']}　待测试")
    missing = False
    for control in controls:
        coverage = "已提交 " + "、".join(control["submitted_ids"]) if control["submitted_ids"] else missing_reason(control)
        lines.append(f"{ROLES[control['role']]}　{control['name']}　{coverage}")
        if not control["submitted_ids"] and control["role"] != "reference":
            missing = True
    if missing:
        issues = [*issues, "部分正负对照未确认进入提交集，按上列去向检查取材与来源证据。"]
    lines.append("预检结论　" + ("需核对下列问题" if issues else "配置检查通过。建池许可由典型材料实测结果决定。"))
    lines.extend("需核对　" + item for item in issues)
    return "\n".join(lines)


def metric_value(quality, key):
    if not quality:
        return "—"
    if quality[key] is None:
        return "无法计算"
    if key == "compression":
        total = quality["total"]
        hits = total - quality["shortlisted"]
    else:
        group = quality["groups"]["positive" if key == "recall" else "negative"]
        hits, total = group["hits"], group["total"]
    return f"{hits}/{total}（{quality[key]:.1%}）"


def quality_table(before, final):
    """Use the same three denominators in single runs and project summaries."""
    current = final or before
    if before and final and before["limits"] != final["limits"]:
        raise ValueError("前测与正式筛选的验收标准不一致")
    heading = "最终判断" if final else "前测判断"
    lines = [f"| 指标 | 验收标准 | 典型材料测试 | 最终筛选 | {heading} |",
             "|---|---:|---:|---:|---|"]
    for key, label, bound in prescreen.METRICS:
        symbol = "≤" if bound.startswith("max") else "≥"
        verdict = {True: "达标", False: "未达标", None: "证据不足"}[current["checks"][key]]
        lines.append(f"| {label} | {symbol} {current['limits'][bound]:.1%} | {metric_value(before, key)} | "
                     f"{metric_value(final, key)} | {verdict} |")
    return lines


def review_lines(assessment, rows, pilot=None, trial=False):
    if not assessment:
        return []
    metrics = assessment["metrics"]
    lines = [f"**方案自检　{assessment['verdict']}**", ""]
    if "quality" in assessment:
        q = assessment["quality"]
        before, final = (q, None) if trial else (pilot, q)
        lines += [f"初筛方案为 **{clean(assessment['profile'])}**。本组入围 {q['shortlisted']}/{q['total']}，"
                  f"待核 {q['pending']} 个。", "", *quality_table(before, final)]
        lines += ["", "正负对照的分母含缺席和待核项。压缩率按未入围数除以实际提交数计算。"
                  "分项判断按当前计数，待核项对通过结论的影响见方案自检。", ""]
    if assessment["controls"]:
        by_id = {r["id"]: r for r in rows}
        if metrics["positives"]:
            lines += [f"正对照共 {metrics['positives']} 个，进池 {metrics['positive_in_pool']} 个，"
                      f"可判定 {metrics['positive_evaluated']} 个，达标 {metrics['positive_passed']} 个"
                      f"（达标召回率 {metrics['pass_recall']:.1%}）。"
                      f"**Recall@{metrics['k']} = {metrics['positive_shortlisted']}/{metrics['positives']}**"
                      f"（{metrics['recall_at_k']:.1%}），分母含缺席的正对照。", ""]
            if metrics["last_positive_rank"] and metrics["last_positive_rank"] > metrics["k"]:
                lines += [f"按本轮排序，最后一个达标正对照位于第 {metrics['last_positive_rank']} 名。", ""]
        if metrics["negatives"]:
            rate = metrics["negative_pass_rate"]
            fraction = (f"{metrics['negative_passed']}/{metrics['negative_evaluated']}（{rate:.1%}）"
                        if rate is not None else "无法估计")
            lines += [f"负对照共 {metrics['negatives']} 个，可判定 {metrics['negative_evaluated']} 个，"
                      f"误过门槛 {fraction}，入围 {metrics['negative_shortlisted']} 个。", ""]
        lines += ["| 对照晶相 | 角色 | 本轮代表 | 排名 | 去向与依据 |", "|---|---|---|---:|---|"]
        for item in assessment["controls"]:
            name = clean(item["name"])
            identity = item.get("mp_id") or item["sha256"][:12]
            representative = clean(item.get("representative", "—"))
            cif = by_id.get(representative, {}).get("cif")
            if cif:
                representative = f"[{representative}]({cif})"
            lines.append(f"| {name} ({identity}) | {ROLES[item['role']]} | {representative} | "
                         f"{item.get('rank', '—')} | {clean(item['detail'])} |")
        lines += ["", "对照仅用于本轮回测。缺值和晶相未确认项单列。名次基于可判定的候选。", "",
                  "<details><summary>对照预测、选择依据与来源</summary>", ""]
        for item in assessment["controls"]:
            predictions = by_id.get(item.get("representative"), {}).get("predictions", {})
            values = "，".join(f"{a} {p['value']:.6g} {p['unit']}" for a, p in predictions.items())
            result = f"本轮预测为 {values}。" if item["evaluated"] else "本轮未判定。"
            lines += [f"- {clean(item['name'])}　{clean(result)}{clean(item['reason'])}　{clean(item['source'])}"]
        lines += ["", "</details>", ""]
    for advice in assessment["advice"]:
        lines += [advice, ""]
    added = assessment["additional_passes_without"]
    if added:
        gains = "，".join(f"{alias} +{count}" for alias, count in added.items())
        lines += [f"**门槛敏感性**　逐项撤去一个性质的硬条件，其余条件固定，可判定候选中新增达标数为 {gains}。", ""]
    frontier = assessment["pareto_ids"]
    if frontier:
        labels = "、".join(map(clean, frontier[:8])) + (" 等" if len(frontier) > 8 else "")
        lines += [f"**多目标权衡**　达标者中有 {len(frontier)} 个 Pareto 非支配解（{labels}）。"
                  "按任务卡优先级确定最终名单。", ""]
    return lines


def database_lines(context, provenance, rows):
    db = provenance.get("database")
    if not db:
        return ["数据库版本与 MP 匹配统计未记录。", ""]
    release = db["mp_release"]
    version = f"发布版 `{release['version']}`，关联快照 `{clean(release['dataset'])}`" if release["version"] else "数据未安装"
    lines = [f"**数据库版本**　SQLite 结构版本 {db['schema_version']}，MP {version}。", ""]
    snapshot = context.get("source_snapshot")
    if snapshot and db["datasets"].get(snapshot["name"]) != snapshot["sha256"]:
        lines += [f"材料池声明的来源快照 `{clean(snapshot['name'])}`，SHA-256 `{snapshot['sha256']}`。", ""]
    for role, key in (("来源", "datasets"), ("查重参考", "reference_datasets")):
        for name, checksum in db.get(key, {}).items():
            detail = f"SHA-256 `{checksum}`" if checksum else "本轮数据库未登记"
            lines += [f"{role}快照 `{clean(name)}`，{detail}。", ""]
    summary = provenance["mp_matching"]
    counts = Counter(row["mp"]["match_status"] for row in rows)
    strict = sum(row["mp"]["mp_id"] is not None for row in rows)
    if dict(counts) != summary["counts"] or strict != summary["strict"]:
        raise ValueError("MP 匹配统计与逐条记录不符")
    detail = "，".join(f"{MP_STATUS.get(k, k)} (`{k}`) {v} 个" for k, v in sorted(counts.items()))
    lines += [f"**MP 匹配**　提交的 {len(rows)} 个候选中，来源结构严格匹配 **{strict}** 个。"
              + (f"{detail}。" if detail else ""), "",
              "MP 编号仅标识输入来源结构。元素替换和弛豫后的结构需另行匹配。", ""]
    return lines


def weight_lines(provenance):
    if not provenance.get("weights"):
        return ["模型权重哈希未记录。", ""]
    lines = ["**本轮配置并校验的权重**", "",
             "| 用途 | 模型 / 调用名 | 文件（相对模型目录） | SHA-256 |", "|---|---|---|---|"]
    for key, weight in provenance["weights"].items():
        role = "弛豫" if key == provenance.get("potential") else "预测"
        for path, checksum in weight["files"].items():
            lines.append(f"| {role} | {clean(weight['model'])} / `{clean(key)}` | `{clean(path)}` | `{checksum}` |")
    return [*lines, ""]


def report(goal, selected, rows, queue, seconds, stages=None, checkpoint=None, provenance=None, assessment=None):
    provenance = provenance or {}
    if stages is None:
        stages = screening_stages(goal, selected, rows, queue)
    context = goal.get("context", {})
    counts = Counter(row["status"] for row in rows)
    direct = sum("cif" in item for item in goal["candidates"])
    pool = stages[0]["input"]
    lines = [
        f"# {clean(goal['name'])} · 筛选报告", "",
        "## 1 筛选背景", "",
        clean(context.get("background", "任务卡未提供筛选背景。")), "",
        "## 2 目标和应用场景", "",
        "**筛选目标**　" + clean(context.get("objective", "按下列物理指标和优先顺序筛选有序体相晶体。")), "",
        "**应用场景**　" + clean(context.get("application", "任务卡未提供应用场景。")), "",
        "| 物理量 | 原始目标 | 实际初筛条件与排序偏好 |", "|---|---|---|",
    ]
    original = {r["alias"]: r for r in goal["targets"]}
    for rule in prescreen.active(goal)[1]:
        prop = selected[rule["alias"]]["property"]
        lines.append(f"| {clean(prop)} | {clean(criterion(original[rule['alias']]))} | {clean(criterion(rule))} |")
    lines += [
        "", "## 3 筛选总材料池", "",
        "**来源**　" + clean(context.get("pool_source", "本轮任务卡中的候选清单。")), "",
        f"起始池共 **{pool}** 条记录。本轮提交 **{len(rows)}** 个候选，其中直接输入 CIF {direct} 个，"
        f"母相替换 {len(rows) - direct} 个。提交上限 {goal['max_candidates']} 个。", "",
        *database_lines(context, provenance, rows),
        "## 4 筛选流程", "",
    ]
    phases = screening_phases(goal, selected, stages)
    if "trial" in provenance:
        lines += ["**建池前典型材料测试**　按正式判据运行，名次仅限对照样本。", ""]
    if "pilot" in provenance:
        proof = provenance["pilot"]
        m = proof["metrics"]
        heading = "建池前典型材料测试通过"
        if proof.get("selected_from"):
            q = proof["quality"]
            heading = f"人工选定 {proof['selected_from']} · 探索性正式筛选"
            lines += [f"固定方案复核　{q['verdict']}。{'、'.join(q['reasons'])}", ""]
        lines += [f"**{heading}**　共测试 {proof['attempts']} 版，"
                  f"正对照入围 {m['positive_shortlisted']}/{m['positives']}，"
                  f"负对照入围 {m['negative_shortlisted']}/{m['negatives']}，"
                  f"测试集压缩率 {prescreen.percent(m.get('compression'))}。"
                  f"典型材料测试运行 ID `{proof['run_id']}`。"
                  "选模对照属于校准集，正式池排名另见第 5 节。", ""]
    if phases:
        lines += ["| 筛选部分 | 方法与模型 | 输入 | 移出 | 剩余 |", "|---|---|---:|---:|---:|"]
        for phase in phases:
            method = clean(phase["method"]) if phase["input"] else "无输入，跳过"
            lines.append(f"| {phase['name']} | {method} | {phase['input']} | {phase['removed']} | {phase['remaining']} |")
        lines += ["", "<details><summary>逐项判据、数量、权重哈希与运行记录</summary>", ""]
    lines += ["| 步骤 | 模型、权重或方法 | 判据 | 输入 | 本步移出 | 剩余 |", "|---|---|---|---:|---:|---:|"]
    predicted = any(s.get("key") == "prediction" and s["input"] for s in stages)
    for index, step in enumerate(stages, 1):
        method = clean(step["method"])
        if not step["input"]:
            if predicted and step.get("key", "").startswith("target:"):
                method += "（已预测，无剩余项需判定）"
            else:
                method = "无输入，跳过"
        lines.append(f"| {index}. {clean(step['name'])} | {method} | {clean(step['criterion'])} | "
                     f"{step['input']} | {step['removed']} | {step['remaining']} |")
    lines.append("")
    if checkpoint:
        cache = checkpoint["cache"]
        lines += [f"登记表版本 {checkpoint['version']}，轮次 {checkpoint['run_id']}。本次执行复用 "
                  f"{cache['relax_hits']} 条弛豫、{cache['prediction_hits']} 条标量预测。"
                  "重复项的代表 ID、匹配阶段与方法见完整记录。", ""]
    lines += weight_lines(provenance)
    if predicted:
        lines += ["各性质对同一批结构预测。先移出缺值与异常项，再按表中顺序用未舍入值判定。"
                  "一个候选仅在首次未通过时计入移出数。", ""]
    if phases:
        lines += ["</details>", ""]
    lines += [
        "## 5 筛选结果", "",
        f"提交的 {len(rows)} 个候选中，达标 **{counts['pass']}** 个，未达标 {counts['fail']} 个，"
        f"重复 {counts['duplicate']} 个，待处理 {counts['review']} 个。按名额入围 **{len(queue)}** 个，"
        f"另有 {counts['pass'] - len(queue)} 个达标候选排在名额之外。本次执行耗时 {seconds:.2f} 秒。", "",
        *review_lines(assessment, rows, provenance.get("pilot", {}).get("quality"), "trial" in provenance),
    ]
    ranked = sorted((row for row in rows if row["status"] == "pass"), key=lambda row: row["rank"])
    if len(rows) <= 30:
        display = ranked + [row for row in rows if row["status"] != "pass"]
    else:
        display = ranked[:min(len(queue), 30)]
        if display:
            lines += [f"表中列出排名前 {len(display)} 个入围候选。完整名单和逐项去向见文末文件。", ""]
    if display:
        labels = [clean(f"{spec['property']} ({spec['unit']})") for spec in selected.values()]
        lines += ["| 排名 | 候选 ID | 化学式 | 来源 MP 编号 | 匹配状态 | " + " | ".join(labels) + " | 状态 | 依据 |",
                  "|---:|---|---|---|---|" + "---:|" * len(selected) + "---|---|"]
        for row in display:
            predictions = row["predictions"]
            values = [f"{predictions[a]['value']:.6g}" if a in predictions else "—" for a in selected]
            name = row["id"]
            if row.get("cif"):
                name = f"[{name}]({row['cif']})"
            state = STATUS[row["status"]]
            if row["status"] == "pass":
                state = "入围" if row["rank"] <= len(queue) else "达标未入围"
            reason = clean("，".join(row["reasons"])) or "满足全部筛选条件"
            mp = row.get("mp", {})
            match_status = mp.get("match_status", "未记录")
            lines.append("| " + " | ".join([str(row.get("rank", "—")), name, row.get("formula", "—"),
                                             clean(mp.get("mp_id") or "—"), clean(MP_STATUS.get(match_status, match_status)),
                                             *values, state, reason]) + " |")
        lines.append("")
    if not rows:
        feedback = "上游筛选后没有可提交的结构。请核对材料来源和材料池条件。"
    elif counts["duplicate"] == len(rows):
        feedback = "全部候选均匹配到已有代表结构，详见逐项映射。"
    elif not counts["pass"] and not counts["fail"]:
        feedback = "本轮没有可判定的候选。先根据逐项记录处理输入、收敛或预测异常。"
    elif not queue:
        feedback = "本轮没有达标候选。结合对照去向和各条件单独造成的损失核查原因。"
    else:
        feedback = f"首位候选为 {ranked[0]['id']}。"
    losses = [s for s in stages if s.get("key") not in (None, "shortlist", "legacy") and s["removed"]]
    if losses:
        largest = max(losses, key=lambda step: step["removed"])
        feedback += f"本轮提交后，{clean(largest['name'])}环节移出最多，共 {largest['removed']} 个候选。"
    if counts["review"] and counts["pass"] + counts["fail"]:
        feedback += "待处理项按记录中的原因单独跟进。"
    lines += [
        "## 6 补充说明", "",
        "**证据与适用范围**　各性质均为当前结构与所列权重的模型输出。入围表示优先复核。"
        + ("典型材料用于设计和筛选自检，同组复测不能估计独立样本精度。" if goal.get("controls") else "本轮缺少典型材料对照。"), "",
        "**本轮反馈**　" + feedback, "",
        "**复核建议**　优先核查临界值、异常预测及结构匹配状态，再用独立晶相检查方案的迁移性。", "",
        "[任务卡](goal.json) · [完整数值、结构来源和筛选记录](results.json) · [入围名单](queue.json)", "",
    ]
    return "\n".join(lines)
