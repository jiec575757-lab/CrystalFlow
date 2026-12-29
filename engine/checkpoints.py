"""Versioned method identities, atomic run checkpoints and exact-input result reuse."""
from contextlib import contextmanager
import fcntl
from importlib import metadata
import json
from pathlib import Path
import shutil
import subprocess
import sys
import uuid

import materials
import models
from structures import BIN, sha256


def save(path, obj):
    body = json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(body, encoding="utf-8")
    tmp.replace(path)


@contextmanager
def locked(out, resume):
    if not resume:
        out.mkdir(parents=True, exist_ok=False)
    with (out / ".lock").open("a") as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("此轮正在运行") from exc
        yield


def runtime(model, folder):
    env = model["environment"]
    code = ("import importlib.metadata as m,json,sys\n"
            "sys.path.insert(0,sys.argv.pop(1))\n"
            "print(json.dumps([sys.version.split()[0],{p:m.version(p) for p in sys.argv[1:]}]))")
    command = [env["executable"], "-B"]
    if model["name"] == "ALIGNN":
        command.append("-I")
    python, packages = models.invoke([*command, "-c", code, folder / "environment/python", *env["packages"]])
    return dict(executable=env["executable"], python=python, packages=packages)


def provenance(data, selected, potential):
    scripts = Path(__file__).resolve().parent
    commit = None
    if shutil.which("git"):
        git = subprocess.run(["git", "-C", scripts, "rev-parse", "HEAD"], text=True, capture_output=True)
        if git.returncode == 0:
            commit = git.stdout.strip()
    info = dict(device="cpu", python=sys.version.split()[0], executable=sys.executable,
                packages={p: metadata.version(p) for p in ("numpy", "ase", "pymatgen", "scipy", "spglib")},
                git_commit=commit, version=data["version"], registry_sha256=sha256(models.REGISTRY),
                code_sha256={p.name: sha256(p) for p in sorted(scripts.glob("*.py"))}, weights={})
    if potential:
        info["code_sha256"]["check_alloys.py"] = sha256(BIN / "15-tabGAP/benchmark/hea/check_alloys.py")
    keys = {s["weight"] for s in selected.values()}
    if potential:
        keys.add(potential)
    envs = {}
    for key in sorted(keys):
        weight, model = models.lookup(data, key)
        family = weight["model"]
        if family not in envs:
            envs[family] = runtime(model, BIN / family)
        detail = dict(model=family, version=weight["version"], files=weight["files"],
                      revision_sha256=weight["revision_sha256"],
                      entrypoint_sha256=models.verify(data, key), environment=envs[family])
        if family == "04-ALIGNN":
            detail["adapter"] = {p: sha256(models.ALIGNN / p) for p in (
                "scripts/alignn_local.py", "model_card.yaml", "additional_properties.yaml",
                "weights/manifest.json", "weights/additional_manifest.json", "environment/requirements.lock")}
        info["weights"][key] = detail
    if potential:
        info["potential"] = potential
    return info


def method(info, key, options):
    # Ranking preferences and other requested models cannot change this calculation.
    code = info["code_sha256"]
    settings = dict(weight=key, identity=info["weights"][key], device=info["device"], options=options,
                    code={p: code[p] for p in ("models.py", "screen.py", "structures.py", "check_alloys.py") if p in code},
                    packages=info["packages"], python=info["python"])
    return materials.fingerprint(settings), materials.encode(settings)


class Checkpoint:
    def __init__(self, db, db_path, out, resume, goal, info, inputs, refs):
        self.db = db
        self.path = out / "checkpoint.json"
        self.cache = dict(relax_hits=0, relax_computed=0, prediction_hits=0, prediction_computed=0)
        self.options = goal["dedup"]
        self.methods = {}
        self.info = info
        if goal["relax"]:
            self.relax_method = method(info, info["potential"], goal["relax"])
        identity = dict(goal=goal, inputs=inputs, references=refs,
                        runtime={k: v for k, v in info.items() if k != "git_commit"})
        signature = materials.fingerprint(identity)
        if resume:
            old = json.loads(self.path.read_text())
            self.id = old["run_id"]
            row = db.execute("SELECT * FROM runs WHERE id=?", (self.id,)).fetchone()
            if (not row or row["path"] != str(out) or old["db"] != str(db_path)
                    or old["signature"] != signature or row["signature"] != signature):
                raise ValueError("数据库、任务卡、原始输入、参考范围或计算版本变化，请用 --out 新目录")
            if row["state"] == "complete":
                raise ValueError("此轮已完成，复跑请用 --out 新目录")
        else:
            self.id = uuid.uuid4().hex
        self.record = dict(run_id=self.id, signature=signature, db=str(db_path), state="running",
                           version=info["version"], database=info["database"], cache=self.cache)
        with db:
            if resume:
                db.execute("UPDATE runs SET state='running',finished=NULL WHERE id=?", (self.id,))
            else:
                db.execute("INSERT INTO runs(id,path,name,signature,state,metadata) VALUES(?,?,?,?,?,?)",
                           (self.id, str(out), goal["name"], signature, "running", materials.encode(identity)))
        save(self.path, self.record)

    def store_structure(self, path, atoms, expected):
        raw = path.read_bytes()
        if materials.digest(raw) != expected:
            raise ValueError(f"运行期间结构发生变化 {path}")
        with self.db:
            materials.put(self.db, raw, atoms.get_chemical_symbols())

    def relaxed(self, sha, path):
        method_id, config = self.relax_method
        row = self.db.execute("SELECT * FROM relaxations WHERE input=? AND method=?", (sha, method_id)).fetchone()
        if not row:
            return None
        result = json.loads(row["result"])
        fmt, raw = materials.payload(self.db, row["output"])
        if fmt != "cif" or not result["converged"] or row["settings"] != config:
            raise ValueError("弛豫缓存校验失败")
        path.write_bytes(raw)
        self.cache["relax_hits"] += 1
        return result

    def save_relaxation(self, entry):
        method_id, config = self.relax_method
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO relaxations VALUES(?,?,?,?,?)",
                            (entry["initial_sha256"], method_id, entry["sha256"], config,
                             materials.encode(entry["relax"])))
        self.cache["relax_computed"] += 1

    def prediction_method(self, spec):
        alias = spec["alias"]
        if alias not in self.methods:
            self.methods[alias] = method(self.info, spec["weight"], spec)
        return self.methods[alias]

    def prediction(self, entry, spec):
        method_id, config = self.prediction_method(spec)
        row = self.db.execute("SELECT * FROM predictions WHERE input=? AND method=?",
                              (entry["sha256"], method_id)).fetchone()
        if not row:
            return None
        pred = json.loads(row["result"])
        if pred["flags"] or row["settings"] != config or row["value"] != pred["value"]:
            raise ValueError("预测缓存校验失败")
        self.cache["prediction_hits"] += 1
        return pred

    def save_prediction(self, entry, spec, pred):
        method_id, config = self.prediction_method(spec)
        self.db.execute("INSERT OR IGNORE INTO predictions VALUES(?,?,?,?,?,?,?,?)",
                        (entry["sha256"], method_id, spec["alias"], spec["property_id"],
                         spec["unit"], pred["value"], config, materials.encode(pred)))
        self.cache["prediction_computed"] += 1

    def finish(self, rows):
        state = "retryable" if any(r["status"] == "review" for r in rows) else "complete"
        with self.db:
            self.db.execute("DELETE FROM matches WHERE run=?", (self.id,))
            self.db.execute("DELETE FROM candidates WHERE run=?", (self.id,))
            for row in rows:
                self.db.execute("INSERT INTO candidates VALUES(?,?,?,?,?,?,?)",
                                (self.id, row["id"], row.get("parent"), row.get("initial_sha256") if "formula" in row else None,
                                 row.get("sha256"), row["status"], materials.encode(row)))
                if "match" in row:
                    m = row["match"]
                    self.db.execute("INSERT INTO matches VALUES(?,?,?,?,?,?)",
                                    (self.id, row["id"], row["excluded_at"], m["representative"],
                                     m["method"], materials.encode(self.options)))
            self.db.execute("UPDATE runs SET state=?,finished=CURRENT_TIMESTAMP WHERE id=?", (state, self.id))
        self.record["state"] = state
        save(self.path, self.record)
