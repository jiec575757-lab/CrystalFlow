"""Build the optional local MP transport index from Figshare file 28231785.

Source: https://ndownloader.figshare.com/files/28231785 (matminer ricci_boltztrap_mp_tabular).
Run python build_transport.py PATH_TO_DOWNLOADED_JSON_GZ from the repository root.
"""
import argparse
from contextlib import closing
import gzip
import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

from engine_bridge import ROOT, materials
import matching


SHA256 = "b45b0806d4ee5e027323bb8021b157c1e91f8b19083342f83d2c84acaee356ef"
INDEX = ROOT / "DATABASE/sources/ricci_boltztrap_mp.sqlite3"


def mass(row, index):
    mean, *axes = row[index:index + 4]
    if not all(isinstance(x, (int, float)) and math.isfinite(x) and x > 0 for x in [mean, *axes]):
        return None
    if math.isclose(mean, sum(axes) / 3, rel_tol=1e-6):
        return mean


def build(source):
    with source.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != SHA256:
            raise ValueError("Ricci 源数据校验失败")
    with gzip.open(source, "rt") as stream:
        data = json.load(stream)
    col = data["columns"].index
    hole, electron = col("mₑᶜ.p.ε̄ [mₑ]"), col("mₑᶜ.n.ε̄ [mₑ]")
    matcher = matching.Index(matching.DEFAULTS).matcher
    rows = []
    with closing(sqlite3.connect(f"file:{ROOT}/DATABASE/materials.sqlite3?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        release = materials.mp_release(db)
        linked = dict(db.execute("""SELECT mp_id, sha FROM mp_screening
                                  WHERE match_status IN ('same_cell_8dp','equivalent') AND mp_id IS NOT NULL"""))
        for mp_id, row in zip(data["index"], data["data"], strict=True):
            sha = linked.get(mp_id)
            structure = row[col("structure")]
            if not sha or row[col("is_metal")] != "No" or not isinstance(structure, dict):
                continue
            if any(len(site["species"]) != 1 or site["species"][0]["occu"] != 1 for site in structure["sites"]):
                continue
            mh, me = mass(row, hole), mass(row, electron)
            if mh is None and me is None:
                continue
            local = matching.crystal(materials.atoms_from_record(db, sha))
            ricci = matching.crystal(materials.matbench_atoms(structure))
            if matcher.fit(local, ricci):
                rows.append((mp_id, sha, row[col("task")], row[col("functional")], mh, me))
    if not rows:
        raise ValueError("没有匹配到同晶相的输运数据")
    INDEX.parent.mkdir(exist_ok=True, parents=True)
    with TemporaryDirectory(dir=INDEX.parent) as tmp:
        output = Path(tmp) / INDEX.name
        with closing(sqlite3.connect(output)) as out:
            out.execute("""CREATE TABLE transport(mp_id TEXT PRIMARY KEY, sha TEXT NOT NULL,
                        task TEXT, functional TEXT, mh REAL, me REAL) WITHOUT ROWID""")
            out.executemany("INSERT INTO transport VALUES(?,?,?,?,?,?)", rows)
            out.execute("CREATE TABLE source(sha256 TEXT, mp_version TEXT, doi TEXT)")
            out.execute("INSERT INTO source VALUES (?,?,?)", (SHA256, release["version"], "10.1038/sdata.2017.85"))
            out.commit()
        os.replace(output, INDEX)
    print(f"{len(rows)} verified structures → {INDEX}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    build(parser.parse_args().source)
