#!/usr/bin/env python3
"""从 SQLite 材料库、本地 CIF 目录或 Matbench MP 结构快照生成可追溯的单轮候选池。"""
import argparse
from collections import Counter
from contextlib import closing, nullcontext
import gzip
import json
import os
from pathlib import Path
import sqlite3

from ase.data import atomic_numbers
from structures import read_bulk, sha256, write
import materials

MATBENCH_SHA = "dedcb1d4ba2e3e50dbdd45ba5bc647a00e9c2bcf8f8bf556dc8e92caa39eb21f"
MATBENCH_SIZE = 132752


def matbench_structures(path):
    """Stream the pinned Matbench split-JSON snapshot, reading only structures."""
    decoder = json.JSONDecoder()
    with gzip.open(path, "rt", encoding="utf-8") as stream:
        header, buffer = stream.read(2**20).split('"data": [', 1)
        if '"columns": ["structure", "e_form"]' not in header:
            raise ValueError("Matbench 数据列与结构快照不符")
        offset = 0
        for index in range(MATBENCH_SIZE):
            if len(buffer) - offset < 2**17:
                buffer = buffer[offset:] + stream.read(2**20)
                offset = 0
            while True:
                try:
                    row, end = decoder.raw_decode(buffer, offset)
                    break
                except json.JSONDecodeError:
                    chunk = stream.read(2**20)
                    if not chunk:
                        raise
                    buffer += chunk
            yield f"MPB{index:06}", row[0]
            offset = end + 2
        if (buffer[end:] + stream.read()).strip() != "]}":
            raise ValueError("Matbench 条数与快照不符")


def cif_files(folder):
    files = sorted(p for p in folder.rglob("*") if p.is_file() and p.suffix.lower() == ".cif")
    for index, path in enumerate(files, 1):
        yield f"CIF{index:06}", path


def select(record, raw, required, allowed, max_atoms):
    if isinstance(raw, dict) and "dataset" in raw:
        record.update(source=raw["location"], dataset=raw["dataset"], source_sha256=raw["sha"])
        if raw["error"]:
            record["detail"] = raw["error"]
            return "invalid"
        elements = set(raw["elements"].split())
        natoms = raw["natoms"]
    elif isinstance(raw, Path):
        record["source"] = str(raw)
        try:
            record["sha256"] = sha256(raw)
            symbols = read_bulk(raw).get_chemical_symbols()
        except Exception as exc:
            record["detail"] = f"{type(exc).__name__} {exc}"
            return "invalid"
    else:
        sites = raw["sites"]
        if not sites or any(len(s["species"]) != 1 or s["species"][0]["occu"] != 1 for s in sites):
            return "invalid"
        symbols = [s["species"][0]["element"] for s in sites]
    if isinstance(raw, Path) or "dataset" not in raw:
        elements, natoms = set(symbols), len(symbols)
    if not required <= elements or (allowed and not elements <= allowed):
        return "elements"
    if max_atoms and natoms > max_atoms:
        return "size"
    return "selected"


def check_limits(args):
    required, allowed = set(args.contains), set(args.allow)
    if (required | allowed) - (atomic_numbers.keys() - {"X"}) or (allowed and not required <= allowed):
        raise ValueError("元素符号无效或必含元素超出允许范围")
    for value in (args.limit, args.max_atoms if args.max_atoms is not None else 1):
        if type(value) is not int or value <= 0:
            raise ValueError("取材上限和晶胞原子数上限应为正整数")


def build(args):
    connection = closing(materials.connect(args.source)) if args.dataset else nullcontext()
    with connection as db:
        total, count = write_pool(args, db)
    print(f"总记录 {total}，选取 {count}。{args.out / 'pool.json'}")


def write_pool(args, db, staging=None):
    source, out = args.source.resolve(), staging or args.out.resolve()
    check_limits(args)
    required, allowed = set(args.contains), set(args.allow)
    snapshot = None
    if args.dataset:
        if not db.in_transaction:
            db.execute("BEGIN")
        info = materials.dataset(db, args.dataset)
        snapshot = dict(name=args.dataset, sha256=info["sha"])
        release = materials.mp_release(db)
        records = ((row["id"], dict(row, dataset=args.dataset)) for row in materials.records(db, args.dataset))
        label = f"材料库 {source.name}，快照 {args.dataset}。"
        method, validity = "SQLite 来源索引", "有效有序结构，提交后再次检查几何"
    elif source.is_dir():
        if out.is_relative_to(source):
            raise ValueError("请将输出放在原始 CIF 目录以外，避免重复取材")
        records = cif_files(source)
        label = f"本地 CIF 目录 {source}，按相对路径排序。"
        method, validity = "ASE", "可读取的有序三维体相 CIF，通过几何检查"
    else:
        if sha256(source) != MATBENCH_SHA:
            raise ValueError("文件与已登记的 Matbench MP 结构快照校验值不符")
        snapshot = dict(name="matbench_mp_e_form", sha256=MATBENCH_SHA)
        records = matbench_structures(source)
        label = f"Matbench MP 结构快照 {source}。MPB 后六位为从零开始的原始行号。"
        method, validity = "Matbench 结构字段", "非空、单元素全占位，几何检查在提交后进行"
    if staging is None:
        out.mkdir(parents=True, exist_ok=False)
    if source.is_file():
        (out / "cifs").mkdir()
    counts = Counter()
    candidates = []
    with (out / "sources.jsonl").open("x", encoding="utf-8") as ledger:
        for name, raw in records:
            record = {"id": name}
            status = select(record, raw, required, allowed, args.max_atoms)
            if status == "selected" and len(candidates) >= args.limit:
                status = "limit"
            if status == "selected":
                if isinstance(raw, Path):
                    path = raw
                else:
                    path = out / "cifs" / f"{name}.cif"
                    if args.dataset:
                        path.write_bytes(materials.export_cif(db, raw["sha"]))
                    else:
                        write(path, materials.matbench_atoms(raw), format="cif")
                        record.update(dataset=snapshot["name"], source_sha256=materials.fingerprint(raw))
                    record["sha256"] = sha256(path)
                candidates.append(dict(id=name, cif=os.path.relpath(path, out), sha256=record["sha256"]))
                if snapshot:
                    origin = dict(dataset=snapshot["name"], id=name, sha256=record["source_sha256"])
                    candidates[-1]["origin"] = origin
                    if args.dataset:
                        record["mp"] = materials.mp_link(db, release, origin)
            counts[status] += 1
            ledger.write(json.dumps({**record, "status": status}, ensure_ascii=False) + "\n")

    stages = []
    current = sum(counts.values())

    def stage(key, name, method, criterion):
        nonlocal current
        stages.append(dict(name=name, method=method, criterion=criterion,
                           input=current, remaining=current - counts[key]))
        current -= counts[key]

    stage("invalid", "材料库取材", method, validity)
    if required or allowed:
        terms = []
        if required:
            terms.append("必含 " + "、".join(sorted(required)))
        if allowed:
            terms.append("仅允许 " + "、".join(sorted(allowed)))
        stage("elements", "元素范围", "元素集合匹配", "，".join(terms))
    if args.max_atoms:
        stage("size", "晶胞规模", "原始晶胞计数", f"每胞 ≤ {args.max_atoms} 个原子")
    stage("limit", "取材名额", "按来源顺序截取", f"最多 {args.limit} 条")
    pool = {"context": {"pool_source": label, "upstream": stages}, "candidates": candidates}
    if snapshot:
        pool["context"]["source_snapshot"] = snapshot
    if args.dataset:
        pool["mp_release"] = release
    path = out / "pool.json"
    path.write_text(json.dumps(pool, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return sum(counts.values()), len(candidates)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="CIF 目录或已登记的 matbench_mp_e_form.json.gz")
    parser.add_argument("--dataset", help="source 为 SQLite 材料库时指定快照名")
    parser.add_argument("--out", required=True, type=Path, help="新建材料池目录")
    parser.add_argument("--limit", required=True, type=int, help="本轮最多取多少条")
    parser.add_argument("--contains", nargs="+", default=[], help="必须同时出现的元素")
    parser.add_argument("--allow", nargs="+", default=[], help="允许出现的全部元素")
    parser.add_argument("--max-atoms", type=int, help="原始晶胞原子数上限")
    try:
        args = parser.parse_args()
        if any((d / "round.md").is_file() or (d / "goal.json").is_file() for d in args.out.resolve().parents):
            raise ValueError("设计轮次须先做典型材料测试，再用 screen.py 任务卡 --build-pool 测试目录")
        build(args)
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
        parser.error(str(exc))
