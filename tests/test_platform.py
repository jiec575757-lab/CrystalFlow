"""Regression checks for the teaching site and the invitation-only workspace."""
import hashlib
import json
import os
from pathlib import Path
import secrets
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import access
import app as site
import archive_sync
import bayes
from engine_bridge import prescreen, review, screen
import planner
import project_runs
import screening_report
import validation


class PlatformTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.enterContext(patch.object(access, "STATE", Path(temp.name)))
        self.enterContext(patch.object(site, "READY", False))
        self.enterContext(patch.object(site, "buckets", {}))
        access.initialize()
        self.origin = f"http://127.0.0.1:{site.PORT}"
        self.client = site.app.test_client()

    def get(self, path):
        return self.client.get(path, base_url=self.origin)

    def post(self, action, data):
        return self.send("/api/auth/" + action, data)

    def send(self, path, data):
        return self.client.post(path, base_url=self.origin,
                                headers={"Origin": self.origin}, json=data)

    def register(self, name):
        _, code = access.issue(1)
        data = dict(name=name, code=code, password=secrets.token_urlsafe(18))
        self.assertEqual(self.post("register", data).status_code, 200)
        return data

    def test_tutorial(self):
        summary = self.get("/api/summary").get_json()
        self.assertFalse(summary["configured"])
        self.assertIsNone(summary["user"])
        data = self.get("/api/tutorial").get_json()
        rounds = data["rounds"]
        self.assertIn("TPE", rounds[-1]["engine"])
        for trial in rounds:
            scores = data["scores"][trial["model"]]
            eligible = {i for i, score in enumerate(scores) if score >= trial["threshold"]}
            self.assertEqual(set(trial["selected"]), eligible)
        quality = rounds[2]["quality"]
        self.assertEqual(quality["status"], "failed")
        self.assertAlmostEqual(quality["recall"], 1)
        self.assertAlmostEqual(quality["negative_rate"], 2/8)
        self.assertAlmostEqual(quality["compression"], 1-8/14)

    def test_all_passes_count_regardless_of_order_or_legacy_limit(self):
        controls = [dict(role="positive", submitted_ids=["1"]),
                    dict(role="negative", submitted_ids=["2"])]
        selected = {"gap": dict(property_id="gap", model="m", property="gap")}
        qualities = []
        for direction in ("max", "min"):
            rules = [dict(alias="gap", unit="eV", min=1, prefer=direction)]
            rows = [dict(id=str(i), predictions={"gap": dict(value=i, flags=[])}, reasons=[])
                    for i in range(24)]
            for row in rows:
                row["order_key"] = screen.decide(row, rules)
            passed = prescreen.rank_passed(rows)
            for rank, row in enumerate(passed, 1):
                row["rank"] = rank
            self.assertEqual(rows[1]["rank"], 23 if direction == "max" else 1)
            goal = dict(candidates=[{"id": r["id"]} for r in rows], relax=None,
                        controls=controls, targets=rules)
            if direction == "max":
                goal["shortlist"] = 1
            quality = review.assess(goal, selected, rows, controls, Path("."))["quality"]
            self.assertEqual(quality["shortlisted"], 23)
            self.assertEqual(quality["recall"], 1)
            self.assertEqual(quality["negative_rate"], 1)
            self.assertAlmostEqual(quality["compression"], 1/24)
            qualities.append(quality)
            stages = screening_report.screening_stages(goal, selected, rows, passed)
            self.assertEqual(stages[-1]["removed"], 0)
            with self.assertRaises(ValueError):
                screening_report.screening_stages(goal, selected, rows, passed[:1])
        self.assertEqual(qualities[0], qualities[1])
        self.assertNotIn("shortlist", planner.suggested("name", "", "demo"))

    def test_tpe_and_pilot_do_not_optimize_display_order(self):
        rules = [dict(alias="gap", min=1, prefer="max"), dict(alias="kv", prefer="max")]
        card = dict(targets=rules)
        with patch.object(bayes.models, "catalog", return_value={}), \
                patch.object(bayes.model_loop, "options", return_value=({}, [])):
            study, _ = bayes.space_for(card, {"mp": {"criteria": {"gap": True}}}, [])
        self.assertEqual(set(study["dims"]), {"margin_0"})
        plans = [("base", rules), ("reorder", rules[::-1]), ("lower", [dict(rules[0], min=0.9), rules[1]])]
        self.assertEqual(list(prescreen.screening_profiles(plans, 0)), [0, 2])

    def test_invitation_and_logout(self):
        for path in ["/api/workspace", "/api/projects", "/api/projects/work1/download/report"]:
            self.assertEqual(self.get(path).status_code, 401)
        data = self.register("first")
        self.assertEqual(self.post("logout", {}).status_code, 200)
        self.assertEqual(self.get("/api/projects").status_code, 401)
        self.assertEqual(self.post("register", dict(data, name="second")).status_code, 400)
        self.assertEqual(self.post("login", data).status_code, 200)
        self.assertEqual(self.get("/api/summary").get_json()["user"]["name"], "first")

    def test_project_ownership(self):
        self.register("first")
        folder = access.workspace(1) / "work1"
        folder.mkdir()
        (folder / ".studio.json").write_text(json.dumps(dict(name="Sample", status="complete")))
        (folder / "project.md").write_text("Project")
        (folder / "统一筛选报告.md").write_text("Report")
        self.assertIn("work1", self.get("/api/projects").get_json())
        self.post("logout", {})
        self.register("second")
        self.assertEqual(self.get("/api/projects").get_json(), {})
        self.assertEqual(self.get("/api/projects/work1/download/report").status_code, 404)

    def test_job_limits(self):
        self.register("first")
        self.enterContext(patch.object(access, "DAILY", 2))
        job = access.admit(1, "work1")
        with self.assertRaises(ValueError):
            access.admit(1, "work2")
        access.job_status(job, "complete")
        access.job_status(access.admit(1, "work2"), "complete")
        self.assertEqual(access.quota(1)["remaining"], 0)
        with self.assertRaises(ValueError):
            access.admit(1, "work3")

    def test_choose_previous_round_requires_matching_preview_and_one_submission(self):
        self.register("operator")
        self.enterContext(patch.object(site, "READY", True))
        folder = access.workspace(1) / "work1"
        folder.mkdir()
        state = dict(name="Example", status="blocked", phase="paused", round="r24", revision=5,
                     messages=[], validation={"status": "reserved"}, automation={"rounds": 6})
        project_runs.atomic(folder / ".studio.json", state)
        card = dict(name="Example", pool={}, controls=[], targets=[dict(alias="gap", min=3)],
                    max_candidates=100, shortlist=10, prescreen=dict(max_trials=1, variants=[]))
        choice = dict(source="r10/v01", confirmation="preview", quality={"status": "incomplete"})
        self.enterContext(patch.object(validation, "historical", return_value=(card, choice)))
        self.enterContext(patch.object(project_runs.planner, "validate"))
        submit = self.enterContext(patch.object(project_runs.jobs, "submit"))
        self.enterContext(patch.object(project_runs, "active", {}))
        route = "/api/workspace/work1"
        remaining = access.quota(1)["remaining"]
        preview = self.get(route + "?report=choice&round=r10&trial=v01").get_json()
        self.assertEqual(preview["source"], "r10/v01")
        data = dict(action="select_screen", round="r10", trial="v01", revision=preview["revision"],
                    confirmation="outdated", card={"targets": []})
        self.assertEqual(self.send(route, data).status_code, 400)
        self.assertEqual(project_runs.read(folder / ".studio.json"), state)
        self.assertEqual(access.quota(1)["remaining"], remaining)
        data["confirmation"] = preview["confirmation"]
        result = self.send(route, data)
        self.assertEqual(result.status_code, 202)
        saved = result.get_json()
        self.assertEqual(saved["round"], "r25")
        self.assertEqual(saved["selection"], choice)
        self.assertEqual(saved["card"]["targets"], card["targets"])
        self.assertIsNone(saved["approved"])
        self.assertNotIn("validation", saved)
        self.assertEqual(self.send(route, data).status_code, 409)
        submit.assert_called_once()
        self.assertEqual(access.quota(1)["remaining"], remaining - 1)

    def test_only_original_pilots_can_be_selected(self):
        folder = access.STATE / "work1"
        run = folder / "rounds/r10"
        (run / "pilot").mkdir(parents=True)
        project_runs.atomic(run / "pilot/pilot.json", dict(attempts=[dict(trial="v01")]))
        for version in ("blind", "screen", "v02", None):
            with self.subTest(version=version), self.assertRaises(ValueError):
                validation.historical(folder, "r10", version)
        project_runs.atomic(run / "selection.json", dict(source="r09/v01"))
        with self.assertRaisesRegex(ValueError, "原始经典材料测试"):
            validation.historical(folder, "r10", "v01")

    def test_derived_pilot_reuses_defaults_in_a_fresh_pool(self):
        run = access.STATE / "work1/rounds/r01"
        path = str(run / "pool/pool.json")
        card = dict(candidates=path, targets=[dict(alias="gap", min=4)], prescreen={"active": 1})
        fixed = validation.replay_card(card, run, "放宽初筛边界 10%")
        self.assertEqual(fixed["candidates"], "pool/pool.json")
        self.assertEqual(fixed["prescreen"], {"active": 1, "max_trials": 1})
        self.assertEqual(validation.prescreen.active(fixed)[1][0]["min"], 3.6)
        self.assertIsNone(validation.prescreen.rank_weights(fixed))
        self.assertEqual(card["candidates"], path)
        with self.assertRaises(ValueError):
            validation.replay_card(card, run.parent / "r02", "放宽初筛边界 10%")
        with self.assertRaises(ValueError):
            validation.replay_card(card, run, "原始判据")

    def test_optimization_pauses_before_blind_and_screen(self):
        state = dict(approved={"profile": "baseline"},
                     automation=dict(optimize_only=True, rounds=1, study={"observations": []}))
        worker = project_runs.ProjectRun(access.STATE, None, state, object())
        self.enterContext(patch.object(worker, "prepare"))
        blind = self.enterContext(patch.object(worker, "blind_test"))
        screen = self.enterContext(patch.object(worker, "screen"))
        with self.assertRaises(project_runs.Handoff):
            worker.automatic()
        blind.assert_not_called()
        screen.assert_not_called()
        with self.assertRaisesRegex(ValueError, "独立盲测"):
            validation.verify(access.STATE, {"validation": {"status": "reserved"}}, None)

    def test_manual_selection_still_requires_identifiable_controls(self):
        positive = dict(role="positive", evaluated=True)
        negative = dict(role="negative", evaluated=True)
        pending = dict(role="negative", evaluated=False, outcome="prediction")
        validation.pilot.check_exploratory(dict(controls=[positive, negative, pending]))
        for controls in ([positive, pending], [negative], [positive, negative, dict(pending, outcome="missing")]):
            with self.subTest(controls=controls), self.assertRaises(ValueError):
                validation.pilot.check_exploratory(dict(controls=controls))

    def activate(self):
        path = access.STATE / "activation.txt"
        access.bootstrap_admin("owner", path)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        code = path.read_text().split("一次性激活码  ")[1].splitlines()[0]
        data = dict(name="owner", code=code, password=secrets.token_urlsafe(18))
        self.assertEqual(self.post("activate", data).status_code, 200)
        self.assertTrue(self.get("/api/auth/me").get_json()["user"]["admin"])
        self.assertEqual(self.post("activate", data).status_code, 400)
        return data

    def test_cmsg_planning_access_and_default(self):
        self.enterContext(patch.dict(os.environ, CRYSTALFLOW_ENABLE_CMSG="admin", CMSG_API_KEY="test-only"))
        self.assertFalse(self.get("/api/summary").get_json()["assistant"]["cmsg"]["configured"])
        self.activate()
        with patch.dict(os.environ, CMSG_API_KEY=""):
            self.assertEqual(self.get("/api/summary").get_json()["assistant"]["default_provider"], "local")
        assistant = self.get("/api/summary").get_json()["assistant"]
        self.assertEqual(assistant["default_provider"], "cmsg")
        self.assertEqual(assistant["model"], "gpt-6.3-astra")
        self.assertEqual(assistant["local"]["model"], site.advisor.ENGINE)

        self.enterContext(patch.object(site, "READY", True))
        self.enterContext(patch.object(planner.models, "catalog", return_value={"weights": {}}))
        proposal = self.enterContext(patch.object(site.advisor, "proposal", side_effect=ValueError("dry run")))
        route = "/api/workspace"
        data = dict(kind="auto", name="Example")
        for fields, expected in [({}, "cmsg"), ({"provider": "local"}, "local")]:
            response = self.send(route, dict(data, **fields))
            self.assertEqual(response.get_json()["error"], "dry run")
            self.assertEqual(proposal.call_args.args[2], expected)

        self.post("logout", {})
        self.register("member")
        proposal.reset_mock()
        for kind in ("auto", "autopilot"):
            response = self.send(route, dict(data, kind=kind, provider="cmsg"))
            self.assertEqual(response.status_code, 400)
            self.assertIn("未开放 CMSG", response.get_json()["error"])
        proposal.assert_not_called()
        self.assertEqual(access.quota(2)["remaining"], access.DAILY)
        self.send(route, data)
        self.assertEqual(proposal.call_args.args[2], "local")

    def test_autopilot_uses_authorized_planner(self):
        self.activate()
        self.enterContext(patch.dict(os.environ, CRYSTALFLOW_ENABLE_CMSG="admin", CMSG_API_KEY="test-only"))
        self.enterContext(patch.object(site, "READY", True))
        self.enterContext(patch.object(planner.models, "catalog", return_value={"weights": {}}))
        self.enterContext(patch.object(project_runs, "active", {}))
        submit = self.enterContext(patch.object(project_runs.jobs, "submit"))
        response = self.send("/api/workspace", dict(kind="autopilot", name="Example", optimizer="stepwise"))
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.get_json()["automation"]["provider"], "cmsg")
        submit.assert_called_once()

    def test_admin_access_and_account_controls(self):
        with self.get("/admin") as page:
            self.assertEqual(page.status_code, 200)
        self.assertEqual(self.get("/api/admin/projects").status_code, 401)
        self.assertEqual(self.send("/api/admin/sync", {}).status_code, 401)
        data = self.activate()
        self.assertEqual(self.send("/api/admin/accounts/1", {"enabled": False}).status_code, 400)
        invite = self.send("/api/admin/invitations", {"hours": 2}).get_json()
        self.assertNotIn(invite["code"], self.get("/api/admin/accounts").get_data(as_text=True))
        self.assertEqual(self.send(f"/api/admin/invitations/{invite['id']}/revoke", {}).status_code, 200)
        self.assertEqual(self.post("register", dict(data, name="member", code=invite["code"])).status_code, 400)
        second = site.app.test_client()
        invite = self.send("/api/admin/invitations", {"hours": 24}).get_json()
        registration = dict(name="member", code=invite["code"], admin=True, password=secrets.token_urlsafe(18))
        self.assertEqual(second.post("/api/auth/register", base_url=self.origin,
                                     headers={"Origin": self.origin}, json=registration).status_code, 200)
        with self.assertRaises(ValueError):
            access.bootstrap_admin("member", access.STATE / "another.txt")
        self.assertEqual(second.get("/api/admin/accounts", base_url=self.origin).status_code, 403)
        self.assertEqual(self.send("/api/admin/accounts/2", {"daily": 0}).status_code, 200)
        self.assertEqual(access.quota(2)["daily"], 0)
        with self.assertRaises(ValueError):
            access.admit(2, "work1")
        self.assertEqual(self.send("/api/admin/accounts/2", {"enabled": False}).status_code, 200)
        self.assertEqual(second.get("/api/projects", base_url=self.origin).status_code, 401)
        self.assertEqual(self.send("/api/admin/accounts/2", {"enabled": True}).status_code, 200)
        self.assertEqual(second.get("/api/projects", base_url=self.origin).status_code, 401)
        self.post("logout", {})
        self.assertEqual(self.post("login", dict(data, code=None)).status_code, 200)
        self.assertTrue(self.get("/api/auth/me").get_json()["user"]["admin"])

    def source(self, name):
        folder = access.STATE / "source" / name
        run = folder / "rounds/r01"
        (run / "screen").mkdir(parents=True)
        (run / "round.md").write_text("Round record")
        (folder / "project.md").write_text("Task")
        body = "\n".join("## " + title for title in archive_sync.HEADINGS)
        (folder / archive_sync.REPORT).write_text(f"# {name}\n{body}\n[下载](rounds/r01/screen/入围结构.zip)")
        package = run / "screen/入围结构.zip"
        with ZipFile(package, "w") as archive:
            content = b"data_example"
            row = dict(id="A", cif="inputs/A.cif", sha256=hashlib.sha256(content).hexdigest())
            archive.writestr(row["cif"], content)
            archive.writestr("queue.json", json.dumps([row]))
        return package

    def test_archive_batch_is_private_atomic_and_idempotent(self):
        self.enterContext(patch.dict(os.environ, CRYSTALFLOW_PROJECT_ROOT=str(access.STATE / "source"),
                                     CRYSTALFLOW_SYNC_PROJECTS="work1,work2"))
        self.activate()
        first = self.source("work1")
        second = self.source("work2")
        folder = access.workspace(1) / "work1"
        folder.mkdir()
        (folder / ".studio.json").write_text(json.dumps(dict(name="Personal", status="complete")))
        (folder / "project.md").write_text("Personal")
        (folder / archive_sync.REPORT).write_text("My report")
        sync = "/api/admin/sync"
        self.assertEqual(self.send(sync, {"root": "."}).status_code, 400)
        self.assertEqual(self.send(sync, {}).get_json()["result"], dict(added=2, updated=0, unchanged=0))
        self.assertEqual(self.send(sync, {}).get_json()["result"]["unchanged"], 2)
        self.assertEqual(set(self.get("/api/projects").get_json()), {"work1","archive-work1","archive-work2"})
        doc = "/api/projects/archive-work1?file=project.md"
        download = "/api/projects/archive-work1/download/bundle"
        self.assertEqual(self.get(download).data, first.read_bytes())
        (access.STATE / "source/work1/project.md").write_text("Revised")
        original = second.read_bytes()
        second.write_bytes(b"incomplete")
        self.assertEqual(self.send(sync, {}).status_code, 400)
        self.assertIn("Task", self.get(doc).get_json()["html"])
        second.write_bytes(original)
        self.assertEqual(self.send(sync, {}).get_json()["result"], dict(added=0, updated=1, unchanged=1))
        self.assertIn("Revised", self.get(doc).get_json()["html"])
        self.post("logout", {})
        self.register("ordinary")
        self.assertEqual(self.get("/api/projects").get_json(), {})
        self.assertEqual(self.get(doc).status_code, 404)
        self.assertEqual(self.get(download).status_code, 404)
        self.assertEqual(self.send(sync, {}).status_code, 403)
