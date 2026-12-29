"""Regression checks for the teaching site and the invitation-only workspace."""
import json
from pathlib import Path
import secrets
import tempfile
import unittest
from unittest.mock import patch

import access
import app as site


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
        return self.client.post("/api/auth/" + action, base_url=self.origin,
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
