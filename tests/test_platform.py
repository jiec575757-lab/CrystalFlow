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
        rounds = self.get("/api/tutorial").get_json()["rounds"]
        self.assertEqual(len(rounds), 3)
        self.assertIn("TPE", rounds[-1]["engine"])
        self.assertNotEqual(rounds[0]["quality"]["status"], "passed")
        quality = rounds[-1]["quality"]
        self.assertEqual(quality["status"], "passed")
        self.assertAlmostEqual(quality["recall"], 5/6)
        self.assertAlmostEqual(quality["negative_rate"], 1/8)
        self.assertAlmostEqual(quality["compression"], 1-6/14)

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
