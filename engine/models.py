#!/usr/bin/env python3
"""Inspect and invoke the local model registry. All successful commands emit JSON."""
import argparse
import hashlib
from collections import Counter
import json
import math
from pathlib import Path
import subprocess
import sys
import time

from ase.formula import Formula
from structures import BIN, read_bulk, sha256

REGISTRY = BIN.parent / "registry/models.json"
ALIGNN = BIN / "04-ALIGNN"
PREDICT = ALIGNN / "predict"


def catalog():
    data = json.loads(REGISTRY.read_text())
    if data["schema_version"] != 1:
        raise ValueError("模型登记表版本不兼容")
    return data


def lookup(data, key):
    if key not in data["weights"]:
        raise ValueError(f"未登记的权重 {key}")
    weight = data["weights"][key]
    return weight, data["models"][weight["model"]]


def sources(data, key):
    weight, model = lookup(data, key)
    directory = model["acquisition"]["directory"]
    paths = [f"{directory}/{name}" for name in weight["files"] if name.startswith("weights/")]
    return dict(weight=key, name=weight["name"], family=weight["model"], version=weight["version"],
                source_commit=model.get("source_commit"),
                model_source=model["acquisition"], weight_source=weight["acquisition"],
                files=weight["files"], revision_sha256=weight["revision_sha256"],
                lfs_pull=["git", "lfs", "pull", "--include=" + ",".join(paths)])


def verify(data, key):
    weight, model = lookup(data, key)
    folder = BIN / weight["model"]
    env = model["environment"]
    if not Path(env["executable"]).is_file():
        raise ValueError(f"{key} 解释器不可用")
    if "python_path" in env and not Path(env["python_path"]).is_dir():
        raise ValueError(f"{key} 本地 Python 依赖目录不可用")
    for path in env.get("external_paths", []):
        if not Path(path).exists():
            raise ValueError(f"{key} 依赖缺失 {path}")
    manifest = json.dumps(weight["files"], sort_keys=True, separators=(",", ":"))
    if hashlib.sha256(manifest.encode()).hexdigest() != weight["revision_sha256"]:
        raise ValueError(f"{key} 文件清单与权重版本不符")
    for name, expected in weight["files"].items():
        if sha256(folder / name) != expected:
            raise ValueError(f"{key} 权重校验失败 {name}")
    return sha256(folder / model["entrypoint"])


def check_elements(model, symbols):
    missing = set(symbols) - set(model["elements"])
    if missing:
        raise ValueError(f"{model['name']} 未覆盖元素 {sorted(missing)}")


def choices(data, prop=None, domain=None):
    if prop and prop not in data["properties"]:
        raise ValueError(f"未登记性质 {prop}")
    for key, w in data["weights"].items():
        if domain and w["domain"] != domain:
            continue
        for field in w["outputs"]:
            if prop and field["property_id"] != prop:
                continue
            yield dict(weight=key, model=w["name"], family=w["model"], domain=w["domain"], **field)


def screen_catalog(data):
    result = {}
    for row in choices(data, domain="bulk"):
        alias = row["screen_alias"]
        if not alias:
            continue
        info = data["properties"][row["property_id"]]
        label = data["weights"][row["weight"]]["label"]
        if row["family"] != "04-ALIGNN":
            label = info["name"] + " " + row["method"]
        result[alias] = dict(alias=alias, property=label, input="bulk", outputs=1, **row)
    return result


def select_rule(rule, available):
    if "alias" in rule:
        key = rule["alias"]
        if key not in available:
            raise ValueError(f"{key} 未登记为体相筛选标量")
        spec = available[key]
        for field in ("property_id", "weight", "method", "unit"):
            if field in rule and rule[field] != spec[field]:
                raise ValueError(f"{key} 的 {field} 应为 {spec[field]}")
        return spec
    if not rule.get("property_id"):
        raise ValueError("请指定 alias 或 property_id")
    found = [r for r in available.values() if all(r[k] == rule[k] for k in
             ("property_id", "weight", "method", "unit") if k in rule)]
    if len(found) != 1:
        raise ValueError(f"筛选输出需唯一，请核对性质、口径和单位，并指定 alias。候选 {[r['alias'] for r in found]}")
    return found[0]


def invoke(cmd):
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode:
        raise ValueError(proc.stderr.strip()[-1200:] or f"运行失败 {cmd[0]}")
    return json.loads(proc.stdout)


def run_one(data, key, path=None, domain="bulk", formula=None, artifacts=None, checked=False):
    weight, model = lookup(data, key)
    if domain != weight["domain"] or key == "crystalformer":
        raise ValueError(f"{key} 需匹配输入域 {weight['domain']}，生成请使用 generate")
    if formula and (key != "topogivity" or path):
        raise ValueError("仅 topogivity 可单独按化学式评分")
    if artifacts and key != "hamgnn":
        raise ValueError("--artifacts 仅适用于 hamgnn")
    if not checked:
        verify(data, key)
    folder = BIN / weight["model"]
    t0 = time.perf_counter()
    if path:
        path = Path(path).resolve()
        checksum = sha256(path)
        if domain in ("bulk", "halide", "hydride", "refractory_alloy"):
            atoms = read_bulk(path)
            check_elements(model, atoms.get_chemical_symbols())
        source = {"cif": str(path), "sha256": checksum}
    elif formula:
        source = {"formula": formula}
    else:
        raise ValueError("请提供单结构 CIF")
    if key == "topogivity":
        counts = Formula(formula).count() if formula else Counter(atoms.get_chemical_symbols())
        if not counts or any(x <= 0 for x in counts.values()):
            raise ValueError("化学计量应为正数")
        check_elements(model, counts)
        coefficients = json.loads((folder / "coefficients.json").read_text())
        score = sum(coefficients[el] * count for el, count in counts.items()) / sum(counts.values())
        result = {"formula": formula or atoms.get_chemical_formula(empirical=True), "score": score}
    elif folder == ALIGNN:
        cmd = [PREDICT, "-m", key]
        if domain == "slab":
            cmd.append("--slab")
        result, = invoke([*cmd, path])
        if result["sha256"] != checksum or result["model"] != weight["name"] or result["alias"] != key:
            raise ValueError("ALIGNN 返回的输入或权重不符")
    else:
        cmd = [model["environment"]["executable"], "-B", folder / model["entrypoint"], "--cif", path]
        if key.startswith("vgnn_"):
            cmd.extend(["--variant", key.removeprefix("vgnn_")])
        if artifacts:
            cmd.extend(["--artifacts", artifacts])
        record = invoke(cmd)
        if record["input_sha256"] != checksum or record["model"] != folder.name:
            raise ValueError("模型或输入校验失败")
        result = record["result"]
        if artifacts:
            result["artifacts"] = {f.name: str(f.resolve()) for f in artifacts.iterdir()}
    if path and sha256(path) != checksum:
        raise ValueError("运行期间 CIF 发生变化")
    return dict(registry_version=data["version"], weight=key, revision_sha256=weight["revision_sha256"],
                files=weight["files"], input=source, domain=domain,
                seconds=time.perf_counter() - t0, outputs=weight["outputs"], result=result)


def predict_scalars(data, specs, path, natoms):
    key = specs[0]["weight"]
    response = run_one(data, key, path, checked=True)
    rows = []
    for spec in specs:
        value = response["result"]
        for key_part in spec["field"].split("."):
            value = value[key_part]
        if not isinstance(value, (float, int)) or not math.isfinite(value):
            raise ValueError("标量输出无效")
        flags = []
        if spec["property_id"] == "band_gap" and value < 0:
            flags.append("negative_output")
        if spec["property_id"] in ("bulk_modulus", "shear_modulus") and value <= 0:
            flags.append("nonpositive_modulus")
        rows.append(dict(input=str(path), sha256=response["input"]["sha256"], atoms=natoms,
                         formula=response["result"]["formula"], alias=spec["alias"], model=spec["model"],
                         property=spec["property"], unit=spec["unit"], outputs=1, value=value, flags=flags))
    return rows


def generate(data, args):
    key = "crystalformer"
    verify(data, key)
    weight, model = lookup(data, key)
    cmd = [BIN / weight["model"] / model["entrypoint"], "--out", args.out, "--num", str(args.num),
           "--seed", str(args.seed), "--temperature", str(args.temperature)]
    if args.spacegroup is not None:
        cmd.extend(["--spacegroup", str(args.spacegroup)])
    cmd.extend(["--formula", args.formula] if args.formula else ["--de-novo"])
    if args.out.exists():
        raise ValueError("请给出新的生成目录")
    proc = subprocess.run(cmd, capture_output=True, text=True)
    report = args.out / "results.json"
    if proc.returncode not in (0, 2) or not report.is_file():
        raise ValueError(proc.stderr[-1200:] or "生成失败")
    result = json.loads(report.read_text())
    if [result["weight_sha256"]] != list(weight["files"].values()):
        raise ValueError("生成器权重与登记表不符")
    return dict(registry_version=data["version"], weight=key, revision_sha256=weight["revision_sha256"],
                files=weight["files"], outputs=weight["outputs"],
                report=str(report.resolve()), result=result), proc.returncode


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="action", required=True)
    sub.add_parser("summary")
    sub.add_parser("verify").add_argument("weight", nargs="?", help="仅校验指定权重及其环境路径")
    sub.add_parser("sources", help="查询获取入口、原文件、转换方式和本地权重哈希").add_argument("weight")
    sub.add_parser("show").add_argument("weight")
    find = sub.add_parser("resolve")
    find.add_argument("property_id")
    find.add_argument("--domain")
    find.add_argument("--screen", action="store_true")
    run = sub.add_parser("run")
    run.add_argument("weight")
    run.add_argument("cif", nargs="?", type=Path)
    run.add_argument("--formula")
    run.add_argument("--domain", default="bulk")
    run.add_argument("--artifacts", type=Path)
    gen = sub.add_parser("generate")
    mode = gen.add_mutually_exclusive_group(required=True)
    mode.add_argument("--formula")
    mode.add_argument("--de-novo", action="store_true")
    gen.add_argument("--num", type=int, default=8)
    gen.add_argument("--seed", type=int, default=42)
    gen.add_argument("--temperature", type=float, default=1.0)
    gen.add_argument("--spacegroup", type=int)
    gen.add_argument("--out", required=True, type=Path)
    args = ap.parse_args()
    data, code = catalog(), 0
    try:
        if args.action == "summary":
            result = data["summary"]
        elif args.action == "verify":
            keys = [args.weight] if args.weight else data["weights"]
            for key in keys:
                verify(data, key)
            result = dict(verified=len(keys), sha256=sha256(REGISTRY))
        elif args.action == "sources":
            result = sources(data, args.weight)
        elif args.action == "show":
            weight, model = lookup(data, args.weight)
            result = dict(weight=weight, model=model, definitions={
                o["property_id"]: data["properties"][o["property_id"]] for o in weight["outputs"]})
        elif args.action == "resolve":
            result = [x for x in choices(data, args.property_id, args.domain) if not args.screen or x["screen_alias"]]
        elif args.action == "generate":
            result, code = generate(data, args)
        else:
            result = run_one(data, args.weight, args.cif, args.domain, args.formula, args.artifacts)
        print(json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False))
        return code
    except (OSError, ValueError, KeyError, TypeError) as exc:
        ap.error(str(exc))


if __name__ == "__main__":
    sys.exit(main())
