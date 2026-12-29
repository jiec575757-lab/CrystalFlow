"""Persistent project workspace. All calculations use the Skill's own pilot/approval boundary."""
from contextlib import closing
from copy import deepcopy
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Event, Lock
import logging
import shutil
import signal
import access
from types import SimpleNamespace
from zipfile import ZipFile, ZIP_DEFLATED

from flask import abort, jsonify, request, g
import advisor
import autopilot
import bayes
import cmsg
import mp_plan
import planner
import validation
from archive_sync import HEADINGS
from engine_bridge import SCRIPTS, prescreen, read
from pilot import sqlite_controls

RUNNING = {"planning", "testing", "screening"}
PUBLISHING = "核验结果 · 生成报告"
state_lock = Lock()
active = {}
jobs = ThreadPoolExecutor(max_workers=1, thread_name_prefix="screen")
STEP_TIMEOUT = int(os.getenv("CRYSTALFLOW_STEP_SECONDS", "3600"))


def atomic(path, value):
    tmp = path.with_suffix(path.suffix + ".part")
    if not isinstance(value, str):
        value = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)
    tmp.write_text(value, encoding="utf-8")
    tmp.replace(path)


def save(folder, state):
    # Recommendations can already reveal a phase and its reference label before anyone runs it.
    exposed = set(state.get("seen_mp_ids", []))
    for field in ("card", "proposal", "saved_proposal", "messages"):
        exposed.update(re.findall(r"mp-\d+", json.dumps(state.get(field), ensure_ascii=False)))
    state["seen_mp_ids"] = sorted(exposed)
    state["revision"] += 1
    state["updated"] = datetime.now().isoformat(timespec="seconds")
    atomic(folder / ".studio.json", state)


def say(state, text, role="assistant", engine=None):
    message = dict(role=role, text=text)
    if engine:
        message["engine"] = engine
    state["messages"].append(message)


def ratios(q):
    return "，".join(name + (f" {q[key]:.1%}" if q[key] is not None else " 缺少对照")
                    for name,key in [("正对照召回率","recall"), ("负对照入围率","negative_rate"), ("候选池压缩率","compression")])


def round_summary(folder):
    lines = []
    logs = (folder / "rounds").glob("r*/pilot/pilot.json")
    for item in sorted(logs, key=lambda path: int(path.parent.parent.name[1:])):
        pilot = read(item)
        if not pilot["attempts"]:
            continue
        run = item.parent.parent
        blind = run / "blind/pilot.json"
        line = f"- {run.name}　前测 {len(pilot['attempts'])} 版，"
        if (run / "selection.json").is_file():
            line = f"- {run.name}　人工选定 {read(run / 'selection.json')['source']}，固定复核"
        line += "通过" if pilot["passed"] else "未通过"
        if (run / "decision.json").exists():
            decision = read(run / "decision.json")
            line += f"。{decision['engine']} · {decision['label']}。{ratios(pilot['attempts'][-1]['quality'])}"
        if blind.is_file():
            score = read(blind)["attempts"][0]["quality"]
            line += f"。独立盲测 {ratios(score)}，{score['verdict']}"
        quality = autopilot.formal_quality(run)
        if quality:
            line += (f"。正式筛选 {quality['total']} 个，入围 {quality['shortlisted']} 个，"
                     f"{ratios(quality)}，{quality['verdict']}")
        lines.append(line)
    return "\n".join(lines)


def completed_run(out, database):
    """Recognize a finished Skill run after a pause between calculation and publication."""
    if not all((out / f).is_file() for f in ("checkpoint.json", "queue.json", "results.json", "report.md")):
        return None
    checkpoint = read(out / "checkpoint.json")
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
        row = db.execute("SELECT path,signature,state FROM runs WHERE id=?", (checkpoint["run_id"],)).fetchone()
    if (row and row[:2] == (str(out), checkpoint["signature"]) and checkpoint["db"] == str(database)
            and row[2] in ("complete", "retryable")):
        return checkpoint["run_id"]


def portable_report(report, included=()):
    """Keep only external references and relative links to files in the download."""
    def link(match):
        return match[0] if match[2] in included else match[1]
    return re.sub(r"\[([^\]]+)\]\((?!https?://|#)([^)]+)\)", link, report)


def publish(folder, run, state, run_id):
    out = run / "screen"
    result, queue = read(out / "results.json"), read(out / "queue.json")
    if not run_id or run_id != result["run_id"]:
        raise ValueError("正式计算记录与项目快照不一致。")
    quality = result["review"]["quality"]
    choice = state.get("selection")
    if choice and (result["provenance"]["pilot"].get("selected_from") != choice["source"]
                   or all(c["status"] == "review" for c in result["candidates"])):
        raise ValueError("正式结果与人工选定的版本不符，或全部候选待核。")
    report = (out / "report.md").read_text()
    if re.findall(r"^## (.+)$",report,re.M) != HEADINGS:
        raise ValueError("统一筛选报告章节不齐。")
    if not result["candidates"] or len(queue) != quality["shortlisted"]:
        raise ValueError("缺少可核验的候选，或入围计数不符。")
    expected = sorted((r for r in result["candidates"] if r.get("rank")),key=lambda r:r["rank"])[:len(queue)]
    if [r["id"] for r in expected] != [q["id"] for q in queue]:
        raise ValueError("排名与入围名单不符。")
    atomic(out / "quality.json", quality)
    if state.get("validation") and "### 开发回测与独立盲测" not in report:
        table, note = validation.report_text(state)
        report = report.replace("## 5 筛选结果\n", "## 5 筛选结果\n\n" + table + "\n", 1)
        report = report.replace("## 6 补充说明\n", "## 6 补充说明\n\n" + note + "\n", 1)
        atomic(out / "report.md", report)
    if choice and "### 人工选定方案" not in report:
        source = choice["quality"]
        note = (f"### 人工选定方案\n\n{choice['source']} → {run.name}，探索性正式筛选。"
                f"原前测 {ratios(source)}。{source['verdict']}。{'、'.join(source['reasons'])}\n\n"
                f"所选版本独立盲测　{choice['blind']}。固定复核 {ratios(state['pilot'])}。"
                f"正式筛选三项指标按实际候选池另计。原前测结果 SHA-256 为 {choice['results_sha256']}。\n")
        report = report.replace("## 6 补充说明\n", "## 6 补充说明\n\n" + note + "\n", 1)
        atomic(out / "report.md", report)
    if quality["status"] != "passed" and not choice:
        state.update(status="blocked", phase="正式筛选需调整", final=quality, approved=None)
        say(state, f"正式筛选提交 {quality['total']} 个，入围 {len(queue)} 个。{ratios(quality)}。"
                   f"{quality['verdict']}，{'、'.join(quality['reasons'])}。本轮诊断报告已保存。")
        return None
    bundle = out / "入围结构.zip"
    report = report.replace("## 4 筛选流程\n", "## 4 筛选流程\n\n"+round_summary(folder)+"\n",1)
    tmp = bundle.with_suffix(".part")
    with ZipFile(tmp, "w", ZIP_DEFLATED) as z:
        columns = ("id", "rank", "formula", "sha256", "cif", "mp", "predictions")
        selected = [{k: row[k] for k in columns if k in row} for row in expected]
        summary = dict(run_id=run_id, quality=quality, candidates=selected)
        goal = read(run / ("goal.json" if choice else "pilot/approved.json"))
        for name, value in (("queue", queue), ("results", summary), ("goal", goal)):
            z.writestr(name + ".json", json.dumps(value, ensure_ascii=False, indent=2))
        z.writestr("report.md", portable_report(report, {row["cif"] for row in queue}))
        for rank,row in enumerate(queue,1):
            cif = (out / row["cif"]).resolve()
            if (not cif.is_relative_to(out) or row["rank"]!=rank or
                    sha256(cif.read_bytes()).hexdigest()!=row["sha256"]):
                raise ValueError("入围结构排序或哈希不符。")
            z.write(cif,row["cif"])
    with ZipFile(tmp) as z:
        if z.testzip() or len(z.namelist()) != 4 + len(queue):
            raise ValueError("入围结构包校验失败。")
    tmp.replace(bundle)
    prefix = run.relative_to(folder).as_posix() + "/screen/"
    report = re.sub(r"\]\((?!https?://|#|/)([^)]+)\)",lambda m:"]("+prefix+m[1]+")",report)
    report += f"\n[入围结构包]({prefix}入围结构.zip)\n"
    atomic(folder / "统一筛选报告.md",report)
    phase = "探索性筛选已归档" if choice else "已核验并归档"
    state.update(status="complete", final=quality, run_id=result["run_id"], phase=phase)
    say(state, f"正式筛选完成。提交 {quality['total']} 个，入围 {len(queue)} 个。{ratios(quality)}。"
               f"{quality['verdict']}。六节报告和结构包已归档。")
    label, card = ("人工选定的方案", "goal.json") if choice else ("通过的方案", "pilot/approved.json")
    return f"# {state['name']}\n\n{state['card']['context']['background']}\n\n" + (
        f"应用场景　{state['card']['context']['application']}\n\n目标　{state['card']['context']['objective']}\n\n"
        f"[最终报告](统一筛选报告.md) · [{label}]({run.relative_to(folder)}/{card})\n")


def suggest(result, public_db, folder=None, previous=None):
    snapshot = folder / "inputs/isolated.sqlite3" if folder else None
    source = (sqlite3.connect(snapshot.as_uri() + "?mode=ro", uri=True)
              if snapshot and snapshot.is_file() else public_db())
    with closing(source) as db:
        db.row_factory = sqlite3.Row
        return mp_plan.complete(db, result, previous)


def check_controls(card, folder, public_db):
    planner.validate(card, require_ready=True)
    snapshot = folder / "inputs/isolated.sqlite3"
    with closing(sqlite3.connect(snapshot) if snapshot.is_file() else public_db()) as db:
        db.row_factory = sqlite3.Row
        options = SimpleNamespace(dataset=card["pool"]["dataset"])
        matches = sqlite_controls(db, options, card["controls"])
        missing = {c["mp_id"] for c in card["controls"]} - set(matches.values())
    if missing:
        raise ValueError("公共库中缺少严格匹配的对照晶相，请核对 " + "、".join(sorted(missing)))


def reset_scores(state):
    state.update(pilot=None, approved=None, trials=None, final=None, retry=None)
    state.pop("effective", None)
    state.pop("rank_weights", None)
    state.pop("selection", None)


def select_plan(folder, state, data):
    card, choice = validation.confirm(folder, data.get("round"), data.get("trial"), data.get("confirmation"))
    base = deepcopy(card)
    base.pop("prescreen")
    planner.validate(base, require_ready=True)
    if base["name"] != state["name"]:
        raise ValueError("方案与当前项目名称不符。")
    reset_scores(state)
    for key in ("validation", "automation", "analysis", "proposal", "saved_proposal"):
        state.pop(key, None)
    state.update(selection=choice, card=base, effective=dict(base, targets=prescreen.active(card)[1]),
                 rank_weights=prescreen.rank_weights(card), round=f"r{int(state['round'][1:])+1:02d}")
    say(state, f"选定 {choice['source']}，按该版模型、判据、对照和排序执行探索性正式筛选。", "user")


class Handoff(Exception):
    """The next step requires human input or a new run budget."""


class ProjectRun:
    def __init__(self, folder, public_db, state, stop):
        self.folder = folder
        self.public_db = public_db
        self.state = state
        self.stop = stop
        self.database = folder / "inputs/isolated.sqlite3"
        self.auto = state.get("automation") if stop is not None else None
        self.retry = "pilot"
        self.task = None

    @property
    def run(self):
        return self.folder / "rounds" / (self.state["round"] or "r00")

    def checkpoint(self, status, phase, *, started=False):
        if not access.enabled(self.owner):
            raise Handoff("账号计算权限已暂停。")
        with state_lock:
            if not started and self.stop is not None and self.stop.is_set():
                raise Handoff("已按请求暂停，可在右侧接管或继续全自动运行。")
            self.state.update(status=status, phase=phase)
            save(self.folder, self.state)

    def snapshot(self):
        if self.database.is_file():
            return
        self.database.parent.mkdir(exist_ok=True)
        tmp = self.database.with_suffix(".snapshot")
        with closing(self.public_db()) as source, closing(sqlite3.connect(tmp)) as db:
            source.backup(db)
        tmp.replace(self.database)

    def execute(self, card, flag, target):
        with (self.run / "run.log").open("a") as log:
            env = dict(os.environ, OMP_NUM_THREADS="1", MKL_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1")
            env.pop("CMSG_API_KEY", None)
            cmd = [sys.executable, "-B", str(SCRIPTS / "screen.py"), card, flag, target, "--db", str(self.database)]
            if self.state.get("selection") and flag != "--pilot":
                cmd.extend(["--selected-from", self.state["selection"]["source"]])
            with subprocess.Popen(cmd, cwd=self.run, env=env, stdout=log, stderr=subprocess.STDOUT,
                                  start_new_session=True) as proc:
                try:
                    return proc.wait(timeout=STEP_TIMEOUT)
                except subprocess.TimeoutExpired as exc:
                    os.killpg(proc.pid, signal.SIGKILL)
                    raise ValueError("本步骤已达计算时间上限，请缩小范围。") from exc

    def pilot(self, card, decision=None):
        self.retry = "pilot"
        state = self.state
        self.checkpoint("testing", "准备典型材料测试")
        study = self.auto.get("study") if self.auto else None
        # A service restart may fall between writing the pilot log and saving its observation.
        completed = (study and not state.get("pilot") and (self.run / "pilot/pilot.json").is_file()
                     and (self.run / "decision.json").is_file() and read(self.run / "decision.json") == decision
                     and read(self.run / "goal.json") == card)
        if completed:
            record = read(self.run / "pilot/pilot.json")["attempts"]
            if len(record) != 1 or validation.digest(self.run / "pilot/v01/results.json") != record[0]["results_sha256"]:
                raise ValueError("中断前的开发回测结果与记录不一致，请核查。")
        else:
            self.begin_pilot(card, decision)
        stage = "开发回测" if study else "典型材料测试"
        self.checkpoint("testing", f"{state['round']} · {stage}", started=True)
        code = 0 if completed else self.execute("goal.json", "--pilot", "pilot")
        log = read(self.run / "pilot/pilot.json")
        if not log["attempts"] or log["status"] == "testing" or (code and log["passed"]):
            raise ValueError("典型材料计算中断，请查看运行记录。")
        self.record_pilot(log, decision, stage, study)

    def begin_pilot(self, card, decision):
        state = self.state
        number = int((state["round"] or "r00")[1:]) + 1
        state["round"] = f"r{number:02d}"
        reset_scores(state)
        self.run.mkdir(parents=True)
        atomic(self.run / "goal.json", card)
        if decision:
            atomic(self.run / "decision.json", decision)
            self.auto["rounds"] += 1
        else:
            state.pop("validation", None)
        state["effective"] = dict(state["card"], targets=prescreen.active(card)[1], controls=card["controls"])
        state["rank_weights"] = prescreen.rank_weights(card)

    def record_pilot(self, log, decision, stage, study):
        state = self.state
        trial = log["attempts"][-1]
        q = trial["quality"]
        passed = log["passed"] and q["status"] == "passed" and (self.run / "pilot/approved.json").is_file()
        if log["passed"] != passed:
            raise ValueError("通过记录与任务卡不一致。")
        used = "、".join(trial["weights"])
        state.update(pilot=q, trials=len(log["attempts"]), status="ready" if passed else "blocked",
                     phase="前测通过" if passed else "需要调整方案",
                     approved={"models": used, "profile": trial["profile"]} if passed else None)
        if self.auto:
            if study:
                review = read(self.run / "pilot/v01/results.json")["review"]
                if any(c["role"] != "reference" and not c["evaluated"] and c["outcome"] != "prediction"
                       for c in review["controls"]):
                    state["validation"]["status"] = "invalid"
                    raise Handoff("开发组有晶相不可达或身份冲突，已停止调参。请核查分组与取材范围。")
                bayes.observe(study, decision["params"], q, self.run.name)
                study["observations"][-1].update(engine=decision["engine"], label=decision["label"])
                if passed:
                    state["validation"].update(round=self.run.name, goal_sha256=validation.digest(self.run / "goal.json"))
            else:
                autopilot.record_trial(self.auto, read(self.run / "goal.json"), q, "前测")
            self.auto.pop("next", None)
        if passed:
            effective = read(self.run / "pilot/approved.json")
            state["effective"] = dict(state["card"], targets=prescreen.active(effective)[1], controls=effective["controls"])
        note = "前测通过。" if passed else "未通过，" + "、".join(q["reasons"]) + "。"
        say(state, f"{self.run.name} · {stage} {len(log['attempts'])} 版。{ratios(q)}。\n"
                   f"{used} · {trial['profile']}。{note}", engine="本机 Skill")
        atomic(self.run / "round.md", f"# {state['name']} · {self.run.name}\n\n{state['messages'][-1]['text']}\n\n[前测记录](pilot/report.md)\n")

    def replay_selection(self):
        choice = self.state["selection"]
        number, version = choice["source"].split("/")
        card, _ = validation.confirm(self.folder, number, version, choice["confirmation"])
        self.run.mkdir(parents=True, exist_ok=True)
        for filename, value in (("selection.json", choice), ("goal.json", card)):
            path = self.run / filename
            if path.exists() and read(path) != value:
                raise ValueError("接续记录与选定版本不一致。")
            if not path.exists():
                atomic(path, value)
        self.checkpoint("screening", f"固定复核 {choice['source']} · 单版测试")
        if not (self.run / "pilot/pilot.json").is_file():
            if (self.run / "pilot").exists():
                raise ValueError("固定复核曾中断，请重新选择原方案，在新轮次复核。")
            # A completed pilot can return a nonzero exit code for an unmet quality threshold.
            self.execute("goal.json", "--pilot", "pilot")
        if not (self.run / "pilot/pilot.json").is_file():
            raise ValueError("固定复核未完成，请检查所选模型与项目快照。")
        quality = validation.check_replay(self.run, choice, card)
        self.state.update(pilot=quality, trials=1)
        note = f"人工选定 {choice['source']}，固定复核 {ratios(quality)}。{quality['verdict']}。"
        if not (self.run / "round.md").exists():
            say(self.state, note, engine="探索性正式筛选")
            atomic(self.run / "round.md", f"# {self.state['name']} · {self.run.name}\n\n{note}\n\n[固定复核](pilot/report.md)\n")

    def screen(self):
        self.retry = "screen"
        if self.state.get("selection"):
            self.replay_selection()
            card = "goal.json"
        else:
            card = "pilot/approved.json"
            if not (self.run / card).is_file() or not read(self.run / "pilot/pilot.json")["passed"]:
                raise ValueError("本轮缺少已通过的典型材料测试。")
            validation.verify(self.run, self.state, self.database)
        if not (self.run / "pool/pool.json").is_file():
            self.checkpoint("screening", "核验前测记录 · 公共库取材")
            if self.execute(card, "--build-pool", "pilot"):
                raise ValueError("候选池建立失败。")
        self.checkpoint("screening", "几何去重 · 多目标性质筛选")
        out = self.run / "screen"
        run_id = completed_run(out, self.database)
        if not run_id:
            flag = "--resume" if out.exists() else "--out"
            if self.execute(card, flag, "screen"):
                raise ValueError("正式计算未完成。")
            run_id = completed_run(out, self.database)
        self.checkpoint("screening", PUBLISHING)
        self.task = publish(self.folder, self.run, self.state, run_id)
        if self.auto and not self.task and not self.auto.get("study"):
            autopilot.record_trial(self.auto, read(self.run / card), self.state["final"], "正式")
        link = "[统一筛选报告](../../统一筛选报告.md)" if self.task else "[本轮诊断报告](screen/report.md)"
        path = self.run / "round.md"
        atomic(path, path.read_text() + f"\n{self.state['messages'][-1]['text']}\n\n{link}\n")

    def prepare_study(self):
        state, session = self.state, self.auto
        if "study" not in session:
            self.plan_step("按化学式隔离 MP 对照 · 冻结优化范围")
            split, study, notes = validation.freeze(self.database, state["card"], state.get("analysis", {}),
                                                     state["seen_mp_ids"])
            path = self.folder / "validation" / f"s{session['id']}.json"
            path.parent.mkdir(exist_ok=True)
            atomic(path, split)
            gate = dict(status="reserved", file=path.name, sha256=validation.digest(path),
                        development=validation.counts(split["development"]), blind=validation.counts(split["blind"]))
            reset_scores(state)
            state["validation"] = gate
            session.update(study=study, policy=dict(max_trials=1, variants=[], **study["limits"]))
            summary = validation.describe(gate) + "。按化学式分组，盲组仅验收一次。"
            if gate["development"]["total"] <= state["card"]["shortlist"]:
                summary += "开发组人数未超过 K，无法检验竞争排名，本次固定排序。"
            if min(gate["blind"]["positive"], gate["blind"]["negative"]) < 2:
                summary += "盲组正负对照各需至少 2 个，当前只做开发诊断。"
            say(state, "\n".join([summary, *notes[:3]]), engine="本机 Skill · 冻结分组")
        else:
            split = validation.manifest(self.folder, state)
        gate = state["validation"]
        if gate["status"] in ("failed", "insufficient", "invalid") or state.get("final"):
            raise Handoff("当前研究已封存。请核查报告并提交新方案，重新预留独立材料。")
        self.development = dict(state["card"], controls=split["development"])
        if not session.get("next") and not state.get("approved") and not session["study"]["observations"]:
            session["next"] = bayes.recommend(self.development, session["study"])

    def blind_test(self):
        state = self.state
        gate = state["validation"]
        if gate["status"] == "passed":
            return
        if min(gate["blind"]["positive"], gate["blind"]["negative"]) < 2:
            gate["status"] = "insufficient"
            raise Handoff("开发回测通过，但独立盲组少于 2 正或 2 负。请扩充有依据的对照来源后重新设计。")
        split = validation.manifest(self.folder, state)
        blind = validation.bind(self.run, state, split)
        self.retry = "auto"
        self.checkpoint("testing", "锁定开发方案 · 准备独立盲测")
        path = self.run / "blind-goal.json"
        log = self.run / "blind/pilot.json"
        if gate["status"] == "reserved":
            atomic(path, blind)
            gate["status"] = "running"
            self.checkpoint("testing", f"{self.run.name} · 独立盲测", started=True)
            self.execute(path.name, "--pilot", "blind")
        if not log.is_file() or not path.is_file() or read(path) != blind:
            gate["status"] = "invalid"
            raise Handoff("盲测运行中断或任务卡已变更。本组已封存，请核查运行记录。")
        result = read(log)
        if len(result["attempts"]) != 1 or result["status"] == "testing":
            gate["status"] = "invalid"
            raise Handoff("独立盲测缺少唯一的完成记录，本组已封存。")
        trial, = result["attempts"]
        q = trial["quality"]
        passed = result["passed"] and q["status"] == "passed"
        gate.update(status="passed" if passed else "failed", quality=q,
                    run_id=trial["run_id"], results_sha256=trial["results_sha256"])
        note = "通过，按冻结方案建池。" if passed else "未通过，已封存本组成绩并停止建池。"
        say(state, f"{self.run.name} · 独立盲测。{ratios(q)}。{note}", engine="本机 Skill · 单次验收")
        if not passed:
            raise Handoff("盲测结果仅供独立验收。请核查对照来源、模型适用域与物理目标，新研究需另留盲组。")

    def plan_step(self, phase, remote=False):
        self.retry = "auto"
        self.checkpoint("planning", phase)
        if remote and self.auto["provider"] == "cmsg":
            if self.auto["calls"] >= autopilot.MAX_CALLS:
                raise Handoff("本次 API 调用预算已用完。")
            self.auto["calls"] += 1
            self.checkpoint("planning", phase)

    def prepare(self):
        state, session = self.state, self.auto
        text = session.get("message")
        proposal = state.get("proposal")
        continuing = bool(state.get("pilot") or state.get("validation") or session.get("next")) and not text
        if continuing:
            if proposal:
                state["saved_proposal"] = state.pop("proposal")
                say(state, "按已测试方案继续，保留原对照和三项验收线。右侧待选建议另存。", engine="本机 Skill")
        else:
            source = state if state.get("pilot") or not proposal else proposal
            base = source["card"]
            previous = source.get("info") or state.get("analysis")
            if not text and not base["targets"] and not proposal:
                text = state["messages"][0]["text"]
            if text:
                self.plan_step("识别需求 · 匹配模型", remote=True)
                result = advisor.proposal(base, text, session["provider"])
                if previous:
                    previous = deepcopy(previous)
                    mp_plan.edited(base, result["card"], previous)
                    advisor.retain_review(result, previous)
                proposal = suggest(result, self.public_db, self.folder, previous)
            elif not proposal and not {"positive", "negative"} <= {c["role"] for c in base["controls"]}:
                self.plan_step("匹配本地 MP 对照")
                info = previous or dict(engine="本机规则", rows=[], suggestions=[], pool_hint="", elements=[])
                proposal = suggest(dict(card=base, info=info), self.public_db, self.folder, previous)
            if proposal:
                state.update(card=proposal["card"], analysis=proposal["info"])
                state.pop("proposal", None)
                for key in ("message", "policy", "tested", "scores", "references", "next", "study"):
                    session.pop(key, None)
                state.pop("validation", None)
                reset_scores(state)
                say(state, advisor.explain(proposal, automatic=True), engine=proposal["info"]["engine"] + " · 本地 MP")
        try:
            check_controls(state["card"], self.folder, self.public_db)
        except ValueError as exc:
            raise Handoff(str(exc)) from exc
        if session["optimizer"] == "tpe":
            self.prepare_study()
            return
        if state.pop("validation", None):
            reset_scores(state)
            continuing = False
        if "policy" not in session:
            session["policy"] = autopilot.protocols(state["card"], state.get("analysis", {}))
            session["tested"] = []
            session["references"] = []
            if continuing:
                autopilot.seed(session, self.run)
        if not continuing and not session.get("next"):
            session["next"] = dict(models=autopilot.aliases(state["card"]), profile=0, label="原始判据",
                                   engine="本机 Skill", reason="按已登记的初筛目标和对照进行基线测试。")

    def replan(self):
        state, session = self.state, self.auto
        if session.get("study"):
            self.plan_step("多目标 TPE · 选择未测试的参数组合")
            decision = bayes.recommend(self.development, session["study"])
            if decision is None:
                raise Handoff("当前优化空间已无可推荐的新组合。请核查模型覆盖或在右侧重新设计。")
            session["next"] = decision
            say(state, f"{decision['label']}。\n{decision['reason']}", engine=decision["engine"])
            return
        self.plan_step("诊断未达标项 · 核验兼容权重")
        formal = bool(state.get("final"))
        design, result = autopilot.previous(self.run, formal)
        if formal:
            known = {r["mp_id"] for r in session["references"]}
            refs = [r for r in autopilot.competition(design, result, self.run) if r["mp_id"] not in known]
            if refs:
                session["references"].extend(refs)
                say(state, f"已登记 {len(refs)} 个具有严格 MP 匹配的排名参照。正负对照与名额固定。", engine="本机 Skill")
        options, problems, notes = autopilot.candidates(state["card"], session, design, result)
        if notes:
            say(state, "\n".join(notes[:5]), engine="本机 Skill · 兼容性核验")
        if not options:
            raise Handoff("当前约束下没有可继续测试的新组合。请核查错项、补充可用权重或在右侧重新设计方案。")
        self.plan_step(f"从 {len(options)} 个未试方案中选择下一版", remote=True)
        decision = autopilot.choose(session["provider"], options, problems, result, session)
        if decision["id"] == "stop":
            say(state, decision["reason"], engine=decision["engine"])
            raise Handoff("助手判断现有方案不足以改善结果，已暂停。")
        session["next"] = decision
        say(state, f"{decision['label']}。\n{decision['reason']}", engine=decision["engine"])

    def automatic(self):
        self.prepare()
        session, state = self.auto, self.state
        while True:
            if session.get("optimize_only") and session["rounds"] and state.get("approved"):
                raise Handoff("发现通过前测的方案。可继续优化，或选定已测版本开展正式筛选。")
            if state.get("approved") and not session.get("optimize_only"):
                if session.get("study"):
                    self.blind_test()
                self.screen()
                if self.task:
                    return
                if session.get("study"):
                    raise Handoff("正式池复核未达标。该研究已封存，请另行设计并预留新盲组。")
            if session["rounds"] >= autopilot.MAX_ROUNDS:
                raise Handoff(f"已完成本次 {autopilot.MAX_ROUNDS} 轮预算，三项尚未全部通过。可继续优化或手动接管。")
            if not session.get("next"):
                self.replan()
            decision = session["next"]
            base = self.development if session.get("study") else state["card"]
            if session.get("study"):
                decision["split_sha256"] = state["validation"]["sha256"]
            card = autopilot.protocol_card(base, session["policy"], decision)
            card["controls"].extend(session.get("references", []))
            self.pilot(card, decision)

    def work(self, action, job, owner):
        self.owner = owner
        state = self.state
        try:
            if not access.enabled(owner) or self.stop is not None and self.stop.is_set():
                raise Handoff("任务已在排队阶段停止。")
            access.job_status(job, "running")
            if action == "screen":
                self.screen()
            else:
                self.checkpoint("planning" if self.auto else "testing", "准备项目数据库快照")
                self.snapshot()
                if self.auto:
                    self.automatic()
                else:
                    card = deepcopy(state["card"])
                    if action == "manual":
                        card["prescreen"] = {"max_trials": 1, "variants": []}
                    self.pilot(card)
        except Handoff as exc:
            ready = state.get("approved") and state.get("validation", {}).get("status", "passed") == "passed"
            status = "ready" if ready else "blocked" if state.get("pilot") else "draft"
            state.update(status=status, phase="已暂停 · 可接管")
            say(state, str(exc), engine="全自动运行")
        except Exception as exc:
            logging.exception("Calculation %s failed", job)
            state.update(status="failed", phase="运行中断", retry=self.retry)
            message = str(exc) if isinstance(exc, ValueError) else "计算未完成，请联系管理员检查任务日志。"
            say(state, f"{message}\n已保留记录。可继续运行或手动调整。", engine="本机 Skill")
        finally:
            with state_lock:
                try:
                    if self.task and state["status"] == "complete":
                        state.pop("saved_proposal", None)
                        atomic(self.folder / "project.md", self.task)
                    elif state.get("saved_proposal"):
                        state["proposal"] = state.pop("saved_proposal")
                    save(self.folder, state)
                finally:
                    active.pop(self.folder, None)
                    access.job_status(job, state["status"])


def register(app, root, public_db, render_report):
    def load(key):
        folder = root() / key
        path = folder / ".studio.json"
        if not re.fullmatch(r"work[1-9]\d*",key) or not path.is_file():
            abort(404)
        state = read(path)
        if state["status"] in RUNNING and folder not in active:
            retry = {"planning":"auto", "testing":"pilot", "screening":"screen"}[state["status"]]
            state.update(status="failed",phase="服务曾中断",retry=retry)
            if state.get("saved_proposal"):
                state["proposal"] = state.pop("saved_proposal")
            say(state,"已保留本轮记录。请在左侧继续运行或在右侧手动接管。")
            save(folder,state)
        return folder,state

    def start(folder, state, action, provider="local", message=None, optimizer="tpe"):
        """Called under state_lock. Persist ownership before returning control to the browser."""
        automatic = action in ("auto", "optimize")
        if automatic:
            if optimizer not in ("tpe", "stepwise"):
                raise ValueError("请选择贝叶斯优化或逐项调整。")
            if provider not in ("local", "cmsg"):
                raise ValueError("请选择本机助手或 CMSG。")
            if provider == "cmsg" and not cmsg.configured():
                raise ValueError("服务端未配置 CMSG，请选择本机助手。")
        owner = g.user["id"]
        if shutil.disk_usage(access.STATE).free < 5 * 1024**3:
            raise ValueError("服务器工作盘空间不足，已暂停新任务。")
        job = access.admit(owner, folder.name)
        try:
            stop = Event() if automatic else None
            previous = state.get("automation", {})
            if automatic:
                session = dict(id=state["revision"]+1, provider=provider, optimizer=optimizer, rounds=0, calls=0)
                if state.get("selection"):
                    reset_scores(state)
                if action == "optimize":
                    session["optimize_only"] = True
                    previous.pop("message", None)
                    if state.get("validation", {}).get("status", "reserved") != "reserved" or state.get("final"):
                        previous = {}
                        state.pop("validation", None)
                        reset_scores(state)
                if optimizer != previous.get("optimizer", "stepwise"):
                    previous = {}
                for key in ("message", "policy", "tested", "scores", "references", "next", "study"):
                    if key in previous:
                        session[key] = previous[key]
                if message:
                    session["message"] = message
                state.update(automation=session, status="planning", phase="准备全自动筛选")
            elif action == "screen":
                state.update(status="screening", phase="准备正式筛选")
            else:
                state.pop("automation", None)
                state.update(status="testing", phase="准备典型材料测试")
            if not state["revision"]:
                folder.mkdir()
            state["phase"] = "已排队 · 等待本机计算"
            active[folder] = stop
            save(folder, state)
            worker = ProjectRun(folder, public_db, deepcopy(state), stop)
            jobs.submit(worker.work, action, job, owner)
        except Exception:
            active.pop(folder, None)
            access.job_status(job, "cancelled")
            raise
        return jsonify(state),202

    @app.get("/api/workspace")
    def list_runs():
        with state_lock:
            records = []
            for file in root().glob("work[0-9]*/.studio.json"):
                _,state = load(file.parent.name)
                records.append({k:state[k] for k in ("id","name","phase","updated","status")})
            return jsonify(sorted(records,key=lambda item:item["updated"],reverse=True))

    @app.post("/api/workspace")
    def create_run():
        data = request.get_json()
        name = planner.plain(data["name"],90)
        text = planner.brief(data["message"]) if data.get("message") else ""
        kind = data.get("kind","auto")
        if kind not in ("autopilot", "auto", "blank", "demo"):
            raise ValueError("请选择全自动运行、仅拟定方案、示例或手动设置。")
        card = planner.suggested(name,text or name,"demo" if kind == "demo" else "blank")
        result = None
        if kind == "auto":
            result = advisor.proposal(card, text or name, data.get("provider", "local"))
            card = result["card"]
            proposed = suggest(result, public_db)
        elif text and kind == "demo":
            card,_ = planner.parse(card,text)
        planner.validate(card)
        with state_lock:
            existing = [int(p.name[4:]) for p in root().glob("work[0-9]*") if p.name[4:].isdigit()]
            if len(existing) >= access.MAX_PROJECTS:
                raise ValueError(f"每个账号最多保存 {access.MAX_PROJECTS} 个项目。")
            folder = root() / f"work{max([0, *existing]) + 1}"
            state = dict(id=folder.name,name=name,status="draft",messages=[],card=card,
                         revision=0,round=None,phase="方案草稿")
            say(state,text or name,"user")
            if kind == "autopilot":
                return start(folder, state, "auto", data.get("provider", "local"), text or name,
                             data.get("optimizer", "tpe"))
            folder.mkdir()
            if result:
                state["analysis"] = result["info"]
                state["proposal"] = proposed
                say(state, advisor.explain(proposed), engine=result["info"]["engine"] + " · 本地 MP")
            else:
                say(state,planner.describe(card))
            save(folder,state)
            return jsonify(state),201

    @app.get("/api/workspace/<key>")
    def inspect_run(key):
        with state_lock:
            folder,state = load(key)
            stop = active.get(folder)
            state["auto_running"] = stop is not None
            state["pause_requested"] = stop is not None and stop.is_set()
            state["publishing"] = state["phase"] == PUBLISHING
        report = request.args.get("report")
        if not report:
            state["history"] = autopilot.trial_history(folder)
            return jsonify(state)
        number = request.args.get("round") or state["round"]
        if not number or not re.fullmatch(r"r[0-9]+", number):
            abort(404)
        run = folder / "rounds" / number
        if report == "choice":
            design, choice = validation.historical(folder, number, request.args.get("trial"))
            return jsonify(**choice, revision=state["revision"], pool=design["pool"],
                           targets=prescreen.active(design)[1], original=design["targets"],
                           rank_weights=prescreen.rank_weights(design), controls=validation.counts(design["controls"]),
                           shortlist=design["shortlist"], max_candidates=design["max_candidates"])
        if report == "screen" and (run / "screen/report.md").is_file():
            return jsonify(html=render_report(run / "screen/report.md"))
        if report in ("pilot", "blind") and (run / report / "pilot.json").is_file():
            pilot = run / report
            log = read(pilot / "pilot.json")
            if not log["attempts"]:
                abort(404)
            trial = request.args.get("trial") or log["attempts"][-1]["trial"]
            if trial not in [a["trial"] for a in log["attempts"]]:
                abort(404)
            html = render_report(pilot / trial / "report.md")
            if report == "blind":
                html = "<p><strong>独立盲测</strong>　冻结方案仅验收一次，结果不参与调参。</p>" + html
            return jsonify(html=html,
                           trials=[a["trial"] for a in log["attempts"]],trial=trial)
        abort(404)

    def interpret(key, data, text, *, shortcut=False):
        # Inference can take tens of seconds. Other reads, edits and projects must stay available.
        # A stale proposal must never overwrite an edit or a running project.
        with state_lock:
            folder,state = load(key)
            if state["revision"] != data["revision"]:
                return jsonify(error="项目状态已更新，请刷新后核对。"),409
            if state["status"] in RUNNING or state["status"] == "complete":
                raise ValueError("运行中或已归档的方案只读。")
            original = data["action"] == "interpret"
            local = data["action"] == "mp_plan"
            if original:
                text = state["messages"][0]["text"]
            current = state if original or (local and data.get("adopt") is False) else state.get("proposal", state)
            base = current["card"]
            previous = current.get("info") or state.get("analysis")
        if shortcut:
            draft, _ = planner.parse(base, text)
            info = previous or dict(engine="本机规则", rows=[], suggestions=[], pool_hint="", elements=[])
            mp_plan.edited(base, draft, info)
            result = dict(card=draft, info=info)
            engine = "本机规则 · 本地 MP"
        elif local:
            info = previous or dict(engine="本机规则", rows=[], suggestions=[], pool_hint="", elements=[])
            if "card" in data:
                draft = planner.validate(data["card"])
                if draft["name"] != state["name"]:
                    raise ValueError("任务名需要与当前项目一致。")
                mp_plan.edited(base, draft, info)
                base = draft
            if not previous and "card" not in data and not base["targets"]:
                result = advisor.proposal(base, state["messages"][0]["text"], "rules")
            else:
                result = dict(card=base, info=info)
            engine = "本地 MP · 方案补全"
        else:
            result = advisor.proposal(base, text, data.get("provider", "local"))
            if previous:
                mp_plan.edited(base, result["card"], previous)
            if previous and not original:
                advisor.retain_review(result, previous)
            engine = result["info"]["engine"] + " · 本地 MP"
        result = suggest(result, public_db, folder, previous)
        with state_lock:
            folder,state = load(key)
            if state["revision"] != data["revision"]:
                return jsonify(error="识别期间方案已变更，请刷新并重新发送需求。"),409
            state["proposal"] = result
            state.get("automation", {}).pop("message", None)
            if not local:
                say(state,"重新识别原始需求" if original else text,"user")
            say(state,advisor.explain(result),engine=engine)
            save(folder,state)
            return jsonify(state)

    @app.post("/api/workspace/<key>")
    def advance(key):
        data = request.get_json()
        action = data["action"]
        text = planner.brief(data["message"]) if action == "message" else None
        if text:
            action = planner.command(text) or action
            if re.fullmatch(r"(?:请|帮我)?(?:用|从)?\s*MP\s*(?:数据库)?\s*(?:补全|匹配|推荐|生成)(?:筛选)?(?:方案|对照|典型材料)[。！]?", text, re.I):
                action = data["action"] = "mp_plan"
        if action in ("interpret", "mp_plan") or (action == "message" and not planner.shortcut(text)):
            return interpret(key, data, text)
        if action == "message" and re.search(r"^(?:取前|保留前|入围名额|保留|取材上限|每胞|预算|元素范围|允许元素|必含|用途|应用场景|背景)"
                                             r"|换成|换为|改用|切换到|替换为|^(?:移除|删除|去掉|删掉)(?!对照)", text):
            return interpret(key, data, text, shortcut=True)
        with state_lock:
            folder,state = load(key)
            if action == "pause":
                stop = active.get(folder)
                if stop is None or data.get("session") != state["automation"]["id"]:
                    return jsonify(error="该次运行已结束，请刷新项目。"),409
                if state["phase"] == PUBLISHING:
                    return jsonify(error="正在核验并归档本轮结果，请等待完成。"),409
                stop.set()
                return jsonify(id=key, pause_requested=True),202
            if state["revision"] != data["revision"]:
                return jsonify(error="项目状态已更新，请刷新后核对。"),409
            if state["status"] in RUNNING or state["status"]=="complete":
                raise ValueError("运行中或已归档的方案只读。")
            if action == "select_screen":
                select_plan(folder, state, data)
                return start(folder, state, "screen")
            if action == "optimize":
                if not state.get("round"):
                    raise ValueError("请先完成一轮经典材料测试。")
                say(state, "继续优化经典材料测试方案，完成后由我选择。", "user")
                return start(folder, state, action, data.get("provider", "local"),
                             optimizer=data.get("optimizer", "tpe"))
            if action == "auto":
                message = planner.brief(data["message"]) if data.get("message") else ""
                if re.fullmatch(r"(?:请|帮我)?(?:继续|(?:开始|继续|重新)?(?:全自动|自动)?"
                                r"(?:筛选|优化|运行|前测|换模|测试|换个?模型|更换模型|调整(?:筛选)?(?:流程|方案)?)"
                                r"(?:直到(?:达标|通过)(?:为止)?)?)[。！]?", message):
                    message = ""
                say(state, message or ("继续全自动筛选" if state.get("round") else "开始全自动筛选"), "user")
                return start(folder, state, action, data.get("provider", "local"), message,
                             data.get("optimizer", state.get("automation", {}).get("optimizer", "tpe")))
            if action == "dismiss":
                state.pop("proposal",None)
                say(state,"保留当前方案。","user")
                save(folder,state)
                return jsonify(state)
            if action == "message":
                say(state,text,"user")
                base = state.get("proposal",state)["card"]
                card,reply = planner.parse(base,text)
                info = state["proposal"]["info"] if "proposal" in state else state.get("analysis")
                if base != card:
                    mp_plan.edited(base, card, info)
                    if info and info.get("mp", {}).get("stale"):
                        reply = "条件已变更，请点击「刷新 MP 对照」重新匹配。\n" + planner.describe(card)
                if "proposal" in state:
                    state["proposal"]["card"] = card
                    reply = "待核对方案\n" + reply
                    card = state["card"]
            elif action == "edit":
                card = planner.validate(data["card"])
                if card["name"] != state["name"]:
                    raise ValueError("任务名需要与当前项目一致。")
                before = state["card"]
                if data.get("adopt") and "proposal" in state:
                    before = state["proposal"]["card"]
                    state["analysis"] = state["proposal"]["info"]
                mp_plan.edited(before, card, state.get("analysis"))
                state.pop("proposal",None)
                for key in ("message", "next"):
                    state.get("automation", {}).pop(key, None)
                reply = planner.describe(card)
                if state.get("analysis", {}).get("mp", {}).get("stale"):
                    reply = "条件已变更，旧的自动对照已移除。请点击「刷新 MP 对照」重新匹配。\n" + reply
                say(state,"保存筛选方案与对照。","user")
            elif action in ("manual","pilot","screen"):
                if "proposal" in state:
                    raise ValueError("请先核对并保存建议，或选择保留原方案。")
                say(state,text or {"manual":"仅测试当前方案", "pilot":"开始经典材料测试", "screen":"开始正式筛选"}[action],"user")
            else:
                raise ValueError("未知的项目操作。")
            if action in ("message","edit"):
                if state["card"] != card:
                    if state.get("analysis"):
                        state["analysis"]["edited"] = True
                    reset_scores(state)
                    state.pop("automation", None)
                    state.pop("validation", None)
                    state.update(card=card,status="draft",phase="方案已修改，需前测")
                say(state,reply)
                save(folder,state)
                return jsonify(state)
            planner.validate(state["card"],require_ready=True)
            if action == "screen" and state.get("validation", {}).get("status", "passed") != "passed":
                raise ValueError("当前优化方案尚未通过独立盲测。")
            if action == "screen" and not (state["status"] == "ready" or
                     (state["status"] == "failed" and state.get("retry") == "screen")):
                raise ValueError("请先用当前方案通过经典材料测试。")
            if action != "screen":
                check_controls(state["card"], folder, public_db)
            return start(folder, state, action)
