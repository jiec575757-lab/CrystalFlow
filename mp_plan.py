"""Build reviewable development controls from the same local records the pilot can reach."""
from collections import Counter
from contextlib import closing
from copy import deepcopy
import json
import math
import re
import sqlite3

import numpy as np

import advisor
import build_transport
import planner
from engine_bridge import materials, models


# Map only quantities with a defensible physical correspondence. Other model
# outputs can be screened, but a missing reference must never count as a pass.
FIELDS = {
    "pbe_gap": ("mp_band_gap_ev", "MP GGA 带隙，仅取 GGA 任务"),
    "mf_pbe": ("mp_band_gap_ev", "MP GGA 带隙，仅取 GGA 任务"),
    "mp_formation": ("mp_formation_ev_atom", "MP 校正形成能"),
    "alex_hull": ("mp_hull_ev_atom", "MP 凸包上方能量，作 Alexandria 的跨库初筛参照，两库竞争相与能量修正可能不同"),
    "density": ("density_g_cm3", "本地晶胞质量与体积计算的密度"),
    "poisson": ("mp_poisson", "MP 泊松比"),
    "matten_k_vrh": ("mp_bulk_vrh_gpa", "MP 体积模量 VRH"),
    "matten_g_vrh": ("mp_shear_vrh_gpa", "MP 剪切模量 VRH"),
    "kv": ("mp_cij_ieee_gpa", "MP 刚度张量计算的 Voigt 体积模量"),
    "gv": ("mp_cij_ieee_gpa", "MP 刚度张量计算的 Voigt 剪切模量"),
    "eps_static": ("mp_epsilon_tensor", "MP 静态总介电张量最大主值，作最大介电响应的初筛参照"),
    "eij": ("mp_piezo_tensor_c_m2", "MP 压电应力张量的最大绝对分量，依赖坐标约定"),
    "mh": (None, "Ricci 空穴电导有效质量"),
    "me": (None, "Ricci 电子电导有效质量"),
}
MASS_NOTE = "BoltzTraP 在 300 K、10¹⁸ cm⁻³ 下的电导有效质量主值均值，供跨数据集初筛，需核对模型训练口径。"
GAPS = set(planner.model_loop.proxy_group("pbe_gap"))
P_TYPE = re.compile(r"p\s*型.{0,12}透明|透明.{0,10}p\s*型|p[- ]type.{0,15}transparent", re.I)
P_FAMILIES = ("CuI", "LaCuSO", "LaAgSO", "LaCuSeO", "AlCuO2", "CuGaO2", "SnO", "Cu2O", "AgI", "AgBr", "AgCl", "CuBr", "CuCl")
# These are search priorities only. Each phase still has to be present in the
# project's snapshot and is classified by its measured or calculated values.
DIELECTRICS = ("HfO2", "ZrO2", "BaTiO3", "TiO2", "LaAlO3", "Ta2O5", "SrTiO3", "Al2O3", "SiO2", "MgO")
PIEZOELECTRICS = ("AlN", "ZnO", "BaTiO3", "KNbO3", "LiNbO3", "LiTaO3", "SiO2", "GaN", "ZnS")
SEMICONDUCTORS = ("Si", "Ge", "GaAs", "InP", "GaP", "InAs", "GaN", "SiC", "ZnO", "CdTe", "ZnS", "AlN")
CERAMICS = ("SiC", "Si3N4", "BN", "TiN", "TiC", "ZrN", "AlN", "Al2O3", "WC", "ZrO2", "MgO")


def family(card, p_type):
    if p_type:
        return P_FAMILIES
    aliases = {t["alias"] for t in card["targets"]}
    if "eps_static" in aliases:
        return DIELECTRICS
    if aliases & {"eij", "dij"}:
        return PIEZOELECTRICS
    if aliases & (GAPS | {"mh", "me"}):
        return SEMICONDUCTORS
    if aliases & {"kv", "gv", "matten_k_vrh", "matten_g_vrh"}:
        return CERAMICS
    return ()


def hard(rule):
    return "min" in rule or "max" in rule


def auto_control(item, previous):
    # The editor may have stripped individual expectations for changed bounds.
    return any(all(item.get(k) == old[k] for k in ("mp_id", "role", "name", "reason", "source"))
               for old in previous.get("generated", []))


def edited(before, card, info):
    """Keep human choices. Never silently carry old development labels to new gates."""
    mp = info.get("mp") if info else None
    if not mp:
        return
    kept = {c["mp_id"] for c in card["controls"]}
    removed = {c["mp_id"] for c in before["controls"]} - kept
    mp["excluded"] = sorted(set(mp.get("excluded", [])) | removed)
    aliases = {r["alias"] for r in card["targets"]}
    deleted = {t["alias"] for t in before["targets"]} - aliases
    mp["removed"] = sorted(set(mp.get("removed", [])) | deleted)
    if before["pool"]["allow"] != card["pool"]["allow"]:
        mp["all_elements"] = not card["pool"]["allow"]
        mp.pop("pool_suggested", None)
    if any(before[k] != card[k] for k in ("targets", "pool", "max_candidates", "shortlist")):
        card["controls"] = [c for c in card["controls"] if not auto_control(c, mp)]
        mp["stale"] = True
    mp["generated"] = [c for c in card["controls"] if auto_control(c, mp)]
    mp["criteria"] = {k: v for k, v in mp["criteria"].items()
                      if any(t in before["targets"] and t["alias"] == k for t in card["targets"])}


def suggest_pool(card, info, mp, text, p_type, preset):
    pool = card["pool"]
    if not pool["allow"] and not mp.get("all_elements") and not re.search("不限元素|所有元素|全元素|全部元素", text):
        specified = advisor.pool_elements({}, text)
        # Prefer a known application family to an unconstrained model guess.
        # A user-defined allow list or an explicit candidate space takes precedence.
        elements = (specified if len(specified) > 1 else preset["pool"]["allow"]) or info["elements"]
        if p_type:
            elements = list(dict.fromkeys((elements or "Cu Ag Sn O S Se F Cl Br I".split()) + ["La", "Al", "Ga"]))
        elif len(specified) < 2 and "压电" in text:
            elements = "Al N Zn O Si Ga K Na Li Ba Ti Nb Ta".split()
        elif not elements and re.search(r"半导体|光电|光伏|PBE\s*带隙", text, re.I):
            elements = "Si Ge Ga In Al As P N C Zn S Se Cd Te".split()
        elif not elements and re.search(r"刚度|模量|耐磨|硬质|陶瓷", text):
            elements = "Al Ti Mg Zr Hf Ta Si B C O N W".split()
        elif not elements and "超导" in text:
            elements = "Nb Ti Al Ga Ge Sn V Mg B N Si Mo Ta Pb".split()
        if re.search("无铅|不含铅|禁用铅", text):
            elements = [z for z in elements if z != "Pb"]
        if elements and set(elements) >= set(pool["contains"]):
            pool["allow"] = elements
            if not pool["contains"] and set(preset["pool"].get("contains", [])) <= set(elements):
                pool["contains"] = preset["pool"].get("contains", [])
            mp["pool_suggested"] = True
    if mp.get("pool_suggested"):
        mp["notes"].append("允许元素为建议体系的并集，材料只需在该范围内选取组分。另按必含元素、每胞原子数与取材上限筛选。")


def design(card, info, mp, text, p_type):
    catalog = models.screen_catalog(models.catalog())
    preset = planner.suggested(card["name"], text, "auto")
    suggest_pool(card, info, mp, text, p_type, preset)
    targets = card["targets"]
    seen = {r["alias"] for r in targets}

    def add(alias, note, **limits):
        if alias in seen or alias in mp["removed"] or alias not in catalog:
            return
        if alias in GAPS and (seen | set(mp["removed"])) & GAPS:
            return
        targets.append(dict(alias=alias, unit=catalog[alias]["unit"], **limits))
        mp["criteria"][alias] = note
        seen.add(alias)

    if p_type:
        add("mh", "透明 p 型导体的轻空穴初筛建议。", max=1, prefer="min")
        add("snumat_hse", "透明性代理，仅用于排序。光学吸收边须另核。", prefer="max")
    supported_main = any(r["alias"] in FIELDS and r["alias"] != "alex_hull"
                         for r in targets + preset["targets"])
    template_gates = {r["alias"] for r in preset["targets"] if hard(r) and r["alias"] in FIELDS}
    for choice in info["suggestions"]:
        rule = choice["rule"]
        alias = rule["alias"]
        if not hard(rule) and alias in template_gates:
            continue
        if "代理" in choice["reason"] or (supported_main and alias not in FIELDS and "模板" in choice["reason"]):
            note = "带隙代理，仅用于排序，器件目标另核。" if alias in GAPS else "场景建议，仅用于排序，缺少同口径的 MP 标签。"
            add(alias, note, prefer=rule.get("prefer", "max"))
        else:
            add(alias, choice["reason"], **{k: rule[k] for k in ("min", "max", "prefer") if k in rule})
    for rule in preset["targets"]:
        alias = rule["alias"]
        use_bounds = alias in FIELDS or not supported_main
        limits = {k: rule[k] for k in ("min", "max", "prefer") if k in rule and (use_bounds or k == "prefer")}
        if limits:
            add(alias, "场景模板建议，需按应用工况核对。", **limits)
    if re.search(r"轻质|轻量化|低密度", text):
        add("density", "按轻量化需求优先低密度。", prefer="min")
    if targets and "ehull" not in seen and (p_type or len(targets) == 1):
        if any(t["alias"] in FIELDS and hard(t) for t in targets):
            add("alex_hull", "建议用 50 meV/atom 作为亚稳性初筛上限。", max=.05, prefer="min")
        else:
            add("alex_hull", "初筛优先接近凸包的晶相。", prefer="min")


def load_transport(version, mp):
    if not build_transport.INDEX.is_file():
        return {}
    with closing(sqlite3.connect(build_transport.INDEX.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        source = db.execute("SELECT * FROM source").fetchone()
        if source["mp_version"] != version or source["sha256"] != build_transport.SHA256:
            return {}
        mp["transport"] = dict(source)
        return {(row["mp_id"], row["sha"]): row for row in db.execute("SELECT * FROM transport")}


def observed(alias, row, transport):
    if alias not in FIELDS:
        return None
    if alias in ("mh", "me"):
        return transport[alias] if transport else None
    if alias in ("pbe_gap", "mf_pbe") and row["mp_gap_method"] != "GGA":
        return None
    raw = row[FIELDS[alias][0]]
    if raw is None or not isinstance(raw, str):
        return raw
    tensor = np.asarray(json.loads(raw), dtype=float)
    if not np.isfinite(tensor).all():
        return None
    if alias == "eps_static" and tensor.shape == (3, 3):
        return float(np.linalg.eigvalsh((tensor + tensor.T) / 2)[-1])
    if alias == "eij" and tensor.shape == (3, 6):
        return float(abs(tensor).max())
    if alias in ("gv", "kv") and tensor.shape == (6, 6):
        normal = tensor[:3, :3]
        if alias == "kv":
            return float(normal.sum() / 9)
        off = (normal.sum() - normal.trace()) / 2
        return float((normal.trace() - off + 3 * tensor[3:, 3:].trace()) / 15)


def eligible(db, card, mp, p_type, transport):
    pool = card["pool"]
    required, allowed = set(pool["contains"]), set(pool["allow"])
    cations = {"Cu", "Ag", "Sn"}
    anions = {"O", "S", "Se", "F", "Cl", "Br", "I"}
    restrict = p_type and mp.get("pool_suggested") and allowed & cations and allowed & anions
    if restrict:
        mp["notes"].append("对照优先取含 Cu、Ag 或 Sn 且含 O、S、Se 或卤素的晶相。价态、层状结构和可掺杂性另核。")
    aliases = [t["alias"] for t in card["targets"] if t["alias"] in FIELDS]
    columns = {"id", "sha", "elements", "mp_id", "match_status", "mp_sg_symbol", "mp_formula",
               "mp_gap_method", "mp_energy_method", "mp_hull_ev_atom"}
    columns.update(FIELDS[k][0] for k in aliases if FIELDS[k][0])
    # Only internal column names enter SQL. Unlinked structures consume slots too.
    query = f"SELECT {','.join(sorted(columns))} FROM mp_screening WHERE natoms <= ? ORDER BY id"
    entries = []
    for row in db.execute(query, (pool["max_atoms"],)):
        elements = set(row["elements"].split())
        if not required <= elements or (allowed and not elements <= allowed):
            continue
        mp["eligible"] += 1
        if mp["eligible"] > card["max_candidates"]:
            continue
        if not row["mp_id"] or row["match_status"] not in ("same_cell_8dp", "equivalent"):
            continue
        mp["linked"] += 1
        if restrict and not (elements & cations and elements & anions):
            continue
        tr = transport.get((row["mp_id"], row["sha"]))
        values = {}
        for alias in aliases:
            v = observed(alias, row, tr)
            if v is not None and math.isfinite(v):
                values[alias] = v
        entries.append((row, values, tr))
    mp["sampled"] = min(mp["eligible"], card["max_candidates"])
    mp["comparable"] = len(entries)
    return entries


def controls(card, mp, entries, p_type, text, typical_formulas, *, limits=None):
    rules = [t for t in card["targets"] if hard(t)]
    coverage = Counter(k for _, values, _ in entries for k in values)
    mp["coverage"] = {t["alias"]: coverage[t["alias"]] for t in rules}
    mp["methods"] = {t["alias"]: FIELDS[t["alias"]][1] for t in rules if t["alias"] in FIELDS}
    missing = [k for k, n in mp["coverage"].items() if not n]
    if missing:
        mp["notes"].append("缺少同口径对照值的硬条件为 " + "、".join(missing) + "。需补充外部证据才能确认联合正对照。")
    if not rules:
        mp["notes"].append("缺少可判定的硬门槛，请设置目标性质的上下限。")
    families = set(family(card, p_type))
    recommended = set(typical_formulas)
    named_ids = set(re.findall(r"(?<![A-Za-z0-9])mp-\d+", text))
    named_formulas = set(advisor.formulas(text))
    existing = card["controls"]
    ids = {c["mp_id"] for c in existing}
    names = {c["name"] for c in existing}
    reachable = {r["mp_id"] for r, _, _ in entries}
    unavailable = ids - reachable
    if unavailable:
        mp["notes"].append("手工对照未进入本次可比范围，请核对 " + "、".join(sorted(unavailable)))
    if named_ids - reachable:
        mp["notes"].append("点名的晶相未进入本次可比范围，请核对 " + "、".join(sorted(named_ids - reachable)))
    seen = ids | set(mp["excluded"])
    groups = {"positive": [], "negative": [], "reference": []}
    for row, values, tr in entries:
        if row["mp_id"] in seen:
            continue
        expect = {}
        for rule in rules:
            k = rule["alias"]
            if k in values:
                within = rule.get("min", -math.inf) <= values[k] <= rule.get("max", math.inf)
                expect[k] = "pass" if within else "fail"
        role = "reference"
        if "fail" in expect.values():
            role = "negative"
        elif rules and len(expect) == len(rules):
            role = "positive"
        formula = row["mp_formula"]
        named = row["mp_id"] in named_ids or formula in named_formulas
        typical = formula in families or formula in recommended
        mixed_anion = p_type and {"S", "Se"}.intersection(row["elements"].split()) and "O" in row["elements"].split()
        if role == "reference" and not (typical or named):
            continue
        hull = row["mp_hull_ev_atom"]
        # Prefer named families, documented near-stable phases and low-complexity
        # formulas. No model predictions or prior pilot outcomes enter the choice.
        key = (row["mp_id"] not in named_ids, not named, not typical, -len(expect),
               hull is None or hull > .05, formula not in recommended,
               not mixed_anion, len(row["elements"].split()) == 1,
               hull if hull is not None else math.inf, row["id"])
        groups[role].append((key, row, values, tr, expect))
    selected = set()
    counts = Counter(c["role"] for c in existing)
    if limits is None:
        limits = {"positive": min(3, card["shortlist"]), "negative": 4, "reference": 2}
    for role, limit in limits.items():
        group = sorted(groups[role], key=lambda item: item[0])
        # Include different failure modes when several hard gates are active.
        first_fail = {}
        if role == "negative":
            for item in group:
                if item[1]["mp_formula"] in selected:
                    continue
                for alias, expected in item[-1].items():
                    if expected == "fail":
                        first_fail.setdefault(alias, item)
        for _, row, values, tr, expect in [*first_fail.values(), *group]:
            if counts[role] >= limit:
                break
            formula = row["mp_formula"]
            name = f"{formula} · {row['mp_sg_symbol'] or row['mp_id']}"
            if formula in selected or name in names or row["mp_id"] in seen:
                continue
            reason = []
            for rule in rules:
                k = rule["alias"]
                if k in expect:
                    unit = "" if rule["unit"] == "1" else " " + rule["unit"]
                    label = "达标" if expect[k] == "pass" else "未达标"
                    origin = {"alex_hull": "MP 凸包能", "mh": "Ricci 空穴质量", "me": "Ricci 电子质量"}.get(k, k)
                    reason.append(f"{origin} = {values[k]:.6g}{unit}（{label}）")
                else:
                    reason.append(k + " 缺值")
            source = f"MP {mp['version']} · {row['mp_id']} · {row['id']}"
            if "alex_hull" in expect or "mp_formation" in expect:
                source += f" · MP 热力学 {row['mp_energy_method']}"
            if {"me", "mh"} & expect.keys():
                source += f" · Ricci 2017，300 K，10¹⁸ cm⁻³，{tr['task']} {tr['functional']}，doi:10.1038/sdata.2017.85"
            item = dict(name=name, role=role, mp_id=row["mp_id"], expect=expect, source=source,
                        reason="；".join(reason) or "用于观察排序，缺少硬门槛。")
            if len(item["reason"]) > 1200:
                item["reason"] = item["reason"][:1199] + "…"
            existing.append(item)
            mp["generated"].append(item)
            selected.add(formula)
            names.add(name)
            seen.add(row["mp_id"])
            counts[role] += 1
    if not counts["positive"] or not counts["negative"]:
        mp["notes"].append("正负对照尚未齐备，请核对取材范围、上限与硬门槛，或手工补录有来源的晶相。")
    if math.ceil(.8 * counts["positive"]) > card["shortlist"]:
        mp["notes"].append("入围名额不足以达到 80% 正对照召回率，请增加名额。")
    if existing and len(existing) <= card["shortlist"]:
        mp["notes"].append("前测样本数未超过入围名额，只能检验硬门槛。如需验证排名，请补充竞争晶相。")


def validation_groups(db, card, info, exposed=()):
    """Reserve unseen MP compositions before adding development examples. Never read prediction values."""
    release = materials.mp_release(db)
    if release["dataset"] != card["pool"]["dataset"]:
        raise ValueError("当前项目快照与 MP 数据集不一致。")
    old = info.get("mp", {})
    mp = dict(version=release["version"], eligible=0, linked=0, notes=[], generated=[],
              excluded=old.get("excluded", []), pool_suggested=old.get("pool_suggested", False))
    text = " ".join([card["name"], *card["context"].values()])
    p_type = bool(P_TYPE.search(text))
    transport = {}
    if any(t["alias"] in ("me", "mh") for t in card["targets"]):
        transport = load_transport(mp["version"], mp)
    entries = eligible(db, card, mp, p_type, transport)
    # The project database includes historical pilots, previous blind tests and formal runs.
    # Exclude every linked polymorph of those compositions, including prior non-control candidates.
    excluded = {row[0] for row in db.execute(
        "SELECT DISTINCT mp_formula FROM mp_screening WHERE sha IN (SELECT initial FROM candidates)")}
    registered = {c["mp_id"] for c in card["controls"]} | set(mp["excluded"]) | set(exposed)
    if registered:
        excluded.update(row[0] for row in db.execute(
            "SELECT pretty_formula FROM mp_catalog WHERE mp_id IN (SELECT value FROM json_each(?))",
            (json.dumps(sorted(registered)),)))
    available = [item for item in entries if item[0]["mp_formula"] and item[0]["mp_formula"] not in excluded
                 and item[0]["mp_id"] not in registered]
    blind = dict(card, controls=[])
    named = set(advisor.formulas(text)) | set(info.get("typical", []))
    unnamed = [item for item in available if item[0]["mp_formula"] not in named]
    controls(blind, mp, unnamed, p_type, text, info.get("typical", []),
             limits={"positive": min(3, card["shortlist"]), "negative": 4})
    held = {c["mp_id"] for c in blind["controls"]}
    reserved = {r["mp_formula"] for r, _, _ in available if r["mp_id"] in held}
    remaining = [item for item in available if item[0]["mp_formula"] not in reserved]
    development = deepcopy(card)
    controls(development, mp, remaining, p_type, text, info.get("typical", []),
             limits={"positive": min(6, card["shortlist"]), "negative": 8})
    # Never drop an existing user control, even for a low project budget.
    development["controls"] = development["controls"][:max(len(card["controls"]), min(32, card["max_candidates"]))]
    dev_ids = {c["mp_id"] for c in development["controls"]}
    formulas = [r["mp_formula"] for r, _, _ in entries if r["mp_id"] in dev_ids]
    if set(formulas) & reserved or dev_ids & held:
        raise ValueError("开发与盲测的材料组成重叠，请核查 MP 对照。")
    return dict(version=mp["version"], development=development["controls"], blind=blind["controls"],
                formulas=formulas, methods=mp["methods"])


def complete(db, raw, previous=None):
    """Draft a new version without mutating the applied card or invoking a language model."""
    result = deepcopy(raw)
    card, info = result["card"], result["info"]
    old = (previous or info).get("mp", {})
    card["controls"] = [c for c in card["controls"] if not auto_control(c, old)]
    info["rows"] = list({advisor.normalized(r["text"]): r for r in info["rows"]}.values())
    release = materials.mp_release(db)
    mp = dict(version=release["version"], eligible=0, linked=0, sampled=0, comparable=0, notes=[],
              criteria=deepcopy(old.get("criteria", {})), generated=[], **{
                  k: old[k] for k in ("all_elements", "pool_suggested") if k in old},
              excluded=old.get("excluded", []), removed=old.get("removed", []))
    info["mp"] = mp
    context = card["context"]
    text = " ".join(dict.fromkeys([card["name"], context["application"], context["objective"], context["background"]]))
    p_type = bool(P_TYPE.search(text))
    design(card, info, mp, text, p_type)
    for alias in info.get("explicit", []):
        mp["criteria"].pop(alias, None)
    if release["dataset"] != card["pool"]["dataset"]:
        mp["notes"].append("当前快照缺少对应的 MP 晶相映射。")
        return result
    transport = {}
    if any(t["alias"] in ("me", "mh") for t in card["targets"]):
        transport = load_transport(mp["version"], mp)
        mp["notes"].append(MASS_NOTE if transport else "当前 MP 版本缺少已核对结构的 Ricci 输运索引。")
    entries = eligible(db, card, mp, p_type, transport)
    allow = card["pool"]["allow"]
    if p_type and (not allow or {"Cu", "I"} <= set(allow)) and db.execute("SELECT 1 FROM mp_catalog WHERE mp_id='mp-22895' AND pretty_formula='CuI' AND sg_symbol='F-43m'").fetchone():
        if not any(row["mp_id"] == "mp-22895" for row, _, _ in entries):
            mp["notes"].append("经典 γ-CuI（F-43m，mp-22895）在 MP 目录中，但当前取材范围内无严格匹配。其他 CuI 晶相单列。")
    if not any(hard(t) for t in card["targets"]):
        for target in card["targets"]:
            k = target["alias"]
            if k not in mp["criteria"] or k == "alex_hull" or target.get("prefer") not in ("min", "max"):
                continue
            values = [v[k] for _, v, _ in entries if k in v]
            if len(values) >= 20 and min(values) < max(values):
                high = target["prefer"] == "max"
                q = 75 if high else 25
                target["min" if high else "max"] = float(f"{np.percentile(values, q):.5g}")
                mp["criteria"][k] = f"按可比范围内 {len(values)} 个参考值的第 {q} 百分位拟定，供开发初筛。"
                break
    controls(card, mp, entries, p_type, text, info.get("typical", []))
    planner.validate(card)
    return result
