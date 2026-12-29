#!/usr/bin/env python3
"""Import immutable structure snapshots, query source records and track screening runs."""
import argparse
from collections import Counter
import hashlib
from io import BytesIO
import json
import math
from pathlib import Path
import re
import sqlite3
import zlib

from ase import Atoms
from ase.io import read, write
from structures import BIN, read_bulk, sha256

DEFAULT_DB = BIN.parents[1] / "DATABASE/materials.sqlite3"
SCHEMA = 1
DDL = """
CREATE TABLE IF NOT EXISTS structures(
    sha TEXT PRIMARY KEY, format TEXT NOT NULL, formula TEXT, elements TEXT,
    natoms INTEGER, payload BLOB NOT NULL
);
CREATE INDEX IF NOT EXISTS by_formula ON structures(formula);
CREATE TABLE IF NOT EXISTS datasets(
    name TEXT PRIMARY KEY, path TEXT NOT NULL, sha TEXT NOT NULL, created TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS sources(
    dataset TEXT REFERENCES datasets(name), id TEXT, location TEXT, sha TEXT REFERENCES structures(sha),
    error TEXT, PRIMARY KEY(dataset,id)
);
CREATE INDEX IF NOT EXISTS by_structure ON sources(sha);
CREATE TABLE IF NOT EXISTS runs(
    id TEXT PRIMARY KEY, path TEXT, name TEXT, signature TEXT NOT NULL, state TEXT,
    metadata TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP, finished TEXT
);
CREATE TABLE IF NOT EXISTS candidates(
    run TEXT REFERENCES runs(id), id TEXT, parent TEXT, initial TEXT REFERENCES structures(sha),
    final TEXT REFERENCES structures(sha), state TEXT, details TEXT, PRIMARY KEY(run,id)
);
CREATE INDEX IF NOT EXISTS by_initial ON candidates(initial);
CREATE INDEX IF NOT EXISTS by_final ON candidates(final);
CREATE TABLE IF NOT EXISTS matches(
    run TEXT, id TEXT, stage TEXT, representative TEXT, method TEXT, settings TEXT,
    PRIMARY KEY(run,id,stage), FOREIGN KEY(run,id) REFERENCES candidates(run,id)
);
CREATE TABLE IF NOT EXISTS relaxations(
    input TEXT REFERENCES structures(sha), method TEXT, output TEXT REFERENCES structures(sha),
    settings TEXT NOT NULL, result TEXT NOT NULL, PRIMARY KEY(input,method)
);
CREATE TABLE IF NOT EXISTS predictions(
    input TEXT REFERENCES structures(sha), method TEXT, alias TEXT, property TEXT, unit TEXT,
    value REAL, settings TEXT NOT NULL, result TEXT NOT NULL, PRIMARY KEY(input,method)
);
CREATE INDEX IF NOT EXISTS by_property ON predictions(property,unit,value);
"""


def connect(path=DEFAULT_DB, *, create=False):
    path = Path(path).expanduser().resolve()
    if not create and not path.is_file():
        raise ValueError(f"找不到材料数据库 {path}")
    if create:
        path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=60)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version == 0 and create and not db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript(f"BEGIN IMMEDIATE;\n{DDL}\nPRAGMA user_version={SCHEMA};\nCOMMIT;")
    elif version != SCHEMA or not db.execute("SELECT 1 FROM sqlite_master WHERE name='datasets'").fetchone():
        raise ValueError(f"无法识别的库或 schema 版本 {version}")
    return db


def encode(obj):
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def fingerprint(obj):
    return digest(encode(obj).encode())


def composition(symbols):
    counts = Counter(symbols)
    factor = math.gcd(*counts.values())
    return "".join(k + (str(v // factor) if v > factor else "") for k, v in sorted(counts.items()))


def put(db, raw, symbols, fmt="cif"):
    sha = digest(raw)
    db.execute("INSERT OR IGNORE INTO structures VALUES(?,?,?,?,?,?)",
               (sha, fmt, composition(symbols) if symbols else None,
                " ".join(sorted(set(symbols))), len(symbols), zlib.compress(raw, level=1)))
    return sha


def payload(db, sha):
    row = db.execute("SELECT format,payload FROM structures WHERE sha=?", (sha,)).fetchone()
    if not row:
        raise ValueError(f"结构记录缺失 {sha}")
    raw = zlib.decompress(row["payload"])
    if digest(raw) != sha:
        raise ValueError(f"结构内容校验失败 {sha}")
    return row["format"], raw


def atoms_from_record(db, sha):
    fmt, raw = payload(db, sha)
    if fmt == "cif":
        return read(BytesIO(raw), format="cif")
    return matbench_atoms(json.loads(raw))


def matbench_atoms(data):
    return Atoms([s["species"][0]["element"] for s in data["sites"]],
                 scaled_positions=[s["abc"] for s in data["sites"]],
                 cell=data["lattice"]["matrix"], pbc=True)


def export_cif(db, sha):
    """Use the same bytes to export a snapshot and to verify a claimed origin."""
    fmt, raw = payload(db, sha)
    if fmt == "cif":
        return raw
    if fmt != "matbench_json":
        raise ValueError(f"未知的结构存储格式 {fmt}")
    stream = BytesIO()
    write(stream, matbench_atoms(json.loads(raw)), format="cif")
    return stream.getvalue()


def mp_release(db):
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE name IN ('mp_release','mp_screening')")}
    if not tables:
        return dict(status="not_installed", version=None, dataset=None)
    if len(tables) != 2:
        raise ValueError("MP 发布信息与查询视图不完整")
    rows = db.execute("SELECT version,dataset,metadata FROM mp_release").fetchall()
    if len(rows) != 1:
        raise ValueError("无法确定唯一的 MP 发布版本")
    row = rows[0]
    return dict(status="installed", version=row["version"], dataset=row["dataset"],
                metadata_sha256=digest(row["metadata"].encode()))


def unlinked(status):
    return dict(match_status=status, mp_id=None, matched_to=None)


def mp_link(db, release, origin, cif_sha=None):
    if release["status"] != "installed":
        return unlinked("not_installed")
    if origin["dataset"] != release["dataset"]:
        return unlinked("other_dataset")
    row = db.execute("""SELECT match_status,mp_id,matched_to FROM mp_screening
                        WHERE id=? AND sha=?""", (origin["id"], origin["sha256"])).fetchone()
    if not row:
        return unlinked("source_mismatch")
    if cif_sha is not None and digest(export_cif(db, origin["sha256"])) != cif_sha:
        return unlinked("cif_mismatch")
    if row["match_status"] not in ("same_cell_8dp", "equivalent"):
        return unlinked(row["match_status"])
    if not row["mp_id"]:
        raise ValueError(f"严格匹配缺少 MP 编号 {origin['id']}")
    return dict(row)


def screening_sources(db, goal, inputs):
    """Read the immutable snapshot identities and input links in one read transaction."""
    names = {item["origin"]["dataset"] for item in goal["candidates"] if "origin" in item}
    snapshot = goal.get("context", {}).get("source_snapshot")
    if snapshot:
        names.add(snapshot["name"])
    release = mp_release(db)
    known = dict(db.execute("SELECT name,sha FROM datasets"))
    database = dict(schema_version=db.execute("PRAGMA user_version").fetchone()[0],
                    datasets={name: known.get(name) for name in sorted(names)},
                    mp_release=release)
    links = {}
    for item in goal["candidates"]:
        name, origin = item["id"], item.get("origin")
        if "parent" in item:
            link = unlinked("substitution")
        elif not inputs[name] or inputs[name] != item.get("sha256", inputs[name]):
            link = unlinked("cif_mismatch")
        elif not origin:
            link = unlinked("no_origin")
        elif snapshot and (origin["dataset"] != snapshot["name"]
                           or known.get(snapshot["name"]) not in (None, snapshot["sha256"])):
            link = unlinked("source_mismatch")
        else:
            link = mp_link(db, release, origin, inputs[name])
        links[name] = link
    summary = dict(scope="input_origin", counts=dict(Counter(r["match_status"] for r in links.values())),
                   strict=sum(r["mp_id"] is not None for r in links.values()), sha256=fingerprint(links))
    return dict(database=database, mp_matching=summary), links


def dataset(db, name):
    row = db.execute("SELECT * FROM datasets WHERE name=?", (name,)).fetchone()
    if not row:
        raise ValueError(f"未登记数据集 {name}")
    return dict(row)


def import_set(db, name, source):
    from pool import MATBENCH_SHA, cif_files, matbench_structures

    if not re.fullmatch(r"[A-Za-z0-9][\w.-]{0,79}", name):
        raise ValueError("数据集名称需以英文字母或数字开头，仅使用字母、数字、点、横线、下划线")
    folder = source.is_dir()
    if folder:
        files = list(cif_files(source))
        if not files:
            raise ValueError("未发现 CIF")
        hashes = {str(p.relative_to(source)): sha256(p) for _, p in files}
        checksum = fingerprint(hashes)
        records = files
    else:
        checksum = sha256(source)
        if checksum != MATBENCH_SHA:
            raise ValueError("Matbench 快照 SHA-256 不符")
        records = matbench_structures(source)
    with db:
        db.execute("BEGIN IMMEDIATE")
        old = db.execute("SELECT sha FROM datasets WHERE name=?", (name,)).fetchone()
        if old:
            if old["sha"] != checksum:
                raise ValueError("同名数据集内容变化，请指定新的快照名称")
            return
        db.execute("INSERT INTO datasets(name,path,sha) VALUES(?,?,?)", (name, str(source), checksum))
        for key, item in records:
            error = None
            if folder:
                location = str(item.relative_to(source))
                raw = item.read_bytes()
                try:
                    symbols = read_bulk(item).get_chemical_symbols()
                except Exception as exc:
                    symbols, error = [], str(exc)
                if digest(raw) != hashes[location] or sha256(item) != hashes[location]:
                    raise ValueError(f"导入时结构发生变化 {item}")
                sha = put(db, raw, symbols)
            else:
                location = key[3:]
                sites = item["sites"]
                if sites and all(len(s["species"]) == 1 and s["species"][0]["occu"] == 1 for s in sites):
                    symbols = [s["species"][0]["element"] for s in sites]
                else:
                    symbols, error = [], "空结构或非全占位"
                sha = put(db, encode(item).encode(), symbols, "matbench_json")
            db.execute("INSERT INTO sources VALUES(?,?,?,?,?)", (name, key, location, sha, error))
        if not folder and sha256(source) != checksum:
            raise ValueError("导入时快照发生变化")


def records(db, name, formula=None):
    dataset(db, name)
    query = """SELECT s.id,s.location,s.sha,s.error,t.elements,t.formula,t.natoms
               FROM sources s JOIN structures t ON s.sha=t.sha WHERE s.dataset=?"""
    params = [name]
    if formula:
        query = """SELECT s.id,s.location,s.sha,s.error,t.elements,t.formula,t.natoms
                   FROM structures t INDEXED BY by_formula
                   CROSS JOIN sources s INDEXED BY by_structure ON s.sha=t.sha
                   WHERE s.dataset=? AND t.formula=?"""
        params.append(formula)
    yield from db.execute(query + " ORDER BY s.id", params)


def stats(db):
    rows = db.execute("""SELECT d.name,d.sha,count(*) AS records,count(distinct s.sha) AS contents,
                          count(s.error) AS invalid FROM datasets d JOIN sources s ON s.dataset=d.name
                          GROUP BY d.name ORDER BY d.name""")
    return dict(schema=SCHEMA, datasets=[dict(row) for row in rows], mp_release=mp_release(db),
                **{key: db.execute(f"SELECT count(*) FROM {key}").fetchone()[0]
                   for key in ("structures", "runs", "candidates", "matches", "relaxations", "predictions")})


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", type=Path, default=DEFAULT_DB)
    sub = ap.add_subparsers(dest="command", required=True)
    imp = sub.add_parser("import")
    imp.add_argument("name")
    imp.add_argument("source", type=Path)
    sub.add_parser("stats")
    find = sub.add_parser("find")
    find.add_argument("name")
    find.add_argument("--formula", required=True)
    find.add_argument("--limit", type=int, default=20)
    args = ap.parse_args()
    try:
        db = connect(args.db, create=args.command == "import")
        if args.command == "import":
            import_set(db, args.name, args.source.resolve())
        if args.command == "find":
            from itertools import islice
            from ase.formula import Formula
            formula = composition(list(Formula(args.formula)))
            if args.limit < 1 or not formula:
                raise ValueError("请输入有效化学式和正数上限")
            result = [dict(r) for r in islice(records(db, args.name, formula), args.limit)]
        else:
            result = stats(db)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except (ValueError, OSError, sqlite3.Error) as exc:
        ap.error(str(exc))


if __name__ == "__main__":
    main()
