"""Parse explicit instructions and validate public-library screening cards."""
from copy import deepcopy
import re
import os
import unicodedata

from ase.data import atomic_numbers
from engine_bridge import APP_DIR, models, read, review, screen
import model_loop
from screening_report import criterion

LABELS = {
    "高介电常数": "eps_static", "静态介电常数": "eps_static", "介电常数": "eps_static",
    "HSE带隙": "snumat_hse", "PBE带隙": "pbe_gap", "mBJ带隙": "mbj_gap", "带隙": "mbj_gap",
    "剪切模量": "gv", "体积模量": "kv", "凸包上方能量": "alex_hull", "凸包能": "alex_hull",
    "形成能": "mp_formation", "临界温度": "alex_tc", "密度": "density", "压电系数": "eij",
    "德拜温度": "debye", "功率因子": "pf", "光伏效率": "slme", "泊松比": "poisson",
    "静态相对介电常数": "eps_static", "相对介电常数": "eps_static",
    "空穴有效质量": "mh", "空穴的有效质量": "mh", "电子有效质量": "me",
    "压电应变系数": "dij", "压电应力系数": "eij", "剥离能": "exfoliation",
    "超导临界温度": "alex_tc", "p型功率因子": "pf_p", "n型功率因子": "pf",
    "p型Seebeck系数": "seebeck_p", "n型Seebeck系数": "seebeck",
    "光谱限制最大效率": "slme", "VRH体积模量": "matten_k_vrh", "VRH剪切模量": "matten_g_vrh",
}
MAX_CANDIDATES = int(os.getenv("CRYSTALFLOW_MAX_CANDIDATES", "1000"))
NUM = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"
CONTROL_ROLES = {"正对照":"positive", "负对照":"negative", "参照":"reference"}
CONTROL_HELP = "每条消息登记一个晶相，例如“正对照 | GaAs | mp-2534 | 室温带隙 1.424 eV | Ioffe”。分组可用正对照、负对照、参照。用“移除对照 mp-2534”删除。"
COMMANDS = {
    "pilot": r"(?:请|帮我|现在)?(?:开始|运行|开展|做|重新|启动)?(?:经典材料测试|典型材料测试|前测|复测)",
    "screen": r"(?:请|帮我|现在)?(?:开始|运行|开展|启动|继续|恢复)?正式筛选(?:并生成报告)?",
}

def command(text):
    for key, pattern in COMMANDS.items():
        if re.fullmatch(pattern, text.strip(" ，。！!")):
            return key


def shortcut(text):
    """Keep project operations and help independent of model inference."""
    if "\n" in text:
        return False
    if re.match(r"^(?:添加|登记)?(?:正对照|负对照|参照)\s*[|｜]", text):
        return True
    if len(text) > 80:
        return False
    return bool(re.fullmatch(
        r"(?:(?:请|帮我)?(?:查看|说明|使用|用了|用|有哪些|怎么|如何|显示|解释|看一下|当前|匹配|列出){0,3}"
        r"(?:哪些模型|匹配模型|模型|权重|三项指标|方案|流程|下一步|添加对照|登记对照|对照格式)|"
        r"(?:移除|删除|去掉|删掉)[^，。；]+|(?:将|把)?[^，。；]+(?:换成|换为|改用|切换到|替换为)[^，。；]+|"
        r"(?:取前|保留前|入围名额|保留|取材上限|每胞|预算|元素范围|允许元素|必含|用途|应用场景|背景)[^，。；]+)"
        r"[?？。！!]*", text))


def plain(value, size=1200):
    if not isinstance(value, str) or len(value) > size or not value.strip():
        raise ValueError(f"请输入 1–{size} 字的有效文本。")
    return " ".join(value.split())


def brief(value):
    # Newlines delimit pasted table rows. Preserve them in the project transcript.
    if not isinstance(value, str) or len(value) > 3000 or not value.strip():
        raise ValueError("请填写 1–3000 字的材料需求。")
    return value.strip()


def elements(values):
    if not isinstance(values, list) or any(z not in atomic_numbers or z == "X" for z in values):
        raise ValueError("请用规范元素符号，多个元素以空格分隔。")
    return list(dict.fromkeys(values))


def suggested(name, text, kind):
    if kind == "demo" or (kind == "auto" and re.search(r"GaAs.*InP|Ga[–-]In[–-]As[–-]P|III[–-]V", text, re.I)):
        card = read(APP_DIR / "examples/semiconductor.json")
        card["max_candidates"] = min(card["max_candidates"], MAX_CANDIDATES)
        card["shortlist"] = min(6, MAX_CANDIDATES)
        card["context"]["objective"] = "检验光电半导体带隙窗口及力学门槛，按所列初筛条件和排序复核经典相。"
        card["name"] = name
        if text:
            card["context"]["background"] = text
        return card
    pool = dict(dataset="matbench_mp_e_form", max_atoms=16, allow=[], contains=[])
    targets = []
    if kind == "auto" and re.search(r"栅介质|栅极|高介电|高\s*[κkK]", text):
        pool.update(allow="O Hf Zr Ta Nb Ti Ba Sr Al Si Mg Ca K La".split(), contains=["O"])
        targets = [dict(alias="eps_static", min=25, prefer="max"),
                   dict(alias="snumat_hse", min=4, prefer="max"), dict(alias="alex_hull", max=.05, prefer="min")]
    elif kind == "auto" and "超导" in text:
        targets = [dict(alias="alex_tc", min=4.2, prefer="max"), dict(alias="alex_hull", max=.05, prefer="min")]
    elif kind == "auto" and re.search("光伏|顶电池", text):
        targets = [dict(alias="mbj_gap", min=1.65, max=1.8, prefer=1.725),dict(alias="slme", min=20, prefer="max")]
    elif kind == "auto" and "压电" in text:
        targets = [dict(alias="eij", min=1, prefer="max"),dict(alias="snumat_hse", min=3, prefer="max")]
    aliases = models.screen_catalog(models.catalog())
    for target in targets:
        target["unit"] = aliases[target["alias"]]["unit"]
    return dict(name=name, context={"background": text or name, "objective": text or name, "application": text or name},
                domain="bulk", max_candidates=MAX_CANDIDATES, shortlist=min(20, MAX_CANDIDATES), pool=pool, candidates="pool/pool.json",
                relax=None, targets=targets, controls=[])


def validate(card, require_ready=False):
    if not isinstance(card, dict) or set(card) != {"name","context","domain","pool","max_candidates",
                                                   "candidates","relax","targets","shortlist","controls"}:
        raise ValueError("请核对项目方案字段。")
    if card["candidates"] != "pool/pool.json" or card["relax"] is not None or card["domain"] != "bulk":
        raise ValueError("当前入口按公共库有序体相原构型筛选。")
    card["name"] = plain(card["name"], 90)
    if set(card["context"]) != {"background","objective","application"}:
        raise ValueError("请补全背景、目标和应用场景。")
    card["context"] = {k:plain(v, 3000) for k,v in card["context"].items()}
    pool = card["pool"]
    if set(pool) - {"dataset","allow","contains","max_atoms"} or pool["dataset"] != "matbench_mp_e_form":
        raise ValueError("请使用本地公共材料库。")
    for key in ("allow","contains"):
        pool[key] = elements(pool.get(key, []))
    if pool["allow"] and not set(pool["allow"]) >= set(pool["contains"]):
        raise ValueError("必含元素需要包含在允许元素范围中。")
    for value,maximum in ((card["max_candidates"], MAX_CANDIDATES), (card["shortlist"], MAX_CANDIDATES), (pool["max_atoms"], 128)):
        if type(value) is not int or not 1 <= value <= maximum:
            raise ValueError(f"请输入 1–{maximum} 范围内的整数。")
    if card["shortlist"] > card["max_candidates"]:
        raise ValueError("入围名额不能超过取材上限。")
    if not isinstance(card["targets"],list) or not isinstance(card["controls"],list):
        raise ValueError("请核对筛选条件和对照。")
    if len(card["targets"]) > 10 or len(card["controls"]) > 32:
        raise ValueError("每个方案最多 10 项性质、32 个对照。")
    for t in card["targets"]:
        if not isinstance(t,dict) or set(t)-{"alias","unit","min","max","prefer","weight"} or not isinstance(t.get("alias"),str):
            raise ValueError("请从模型登记表选取标量目标。")
    review.validate_controls(card["controls"])
    for c in card["controls"]:
        if "mp_id" not in c:
            raise ValueError("公共库对照需使用 MP 编号。")
        for key in ["source","reason","name"]:
            c[key] = plain(c[key])
    if card["targets"]:
        sample = deepcopy(card)
        del sample["pool"]
        sample["candidates"] = []
        screen.check_goal(sample, models.catalog(), before_pool=True)
    elif require_ready:
        raise ValueError("请先添加性质与阈值。")
    if require_ready and not {"positive","negative"} <= {c["role"] for c in card["controls"]}:
        raise ValueError("请在编辑方案中登记正、负对照的晶相编号、依据与来源。")
    return card


def display_criterion(rule, preference=True):
    if rule["unit"] == "1":
        rule = dict(rule, unit="")
    return criterion(rule, preference).replace(" ，", "，").strip()


def describe(card):
    pool = card["pool"]
    names = " ".join(pool.get("allow",[])) or "全部元素"
    required = "，必含 " + " ".join(pool["contains"]) if pool.get("contains") else ""
    rules = "，再按".join(t["alias"] + " " + display_criterion(t) for t in card["targets"])
    missing = []
    if not rules:
        missing.append("添加性质，例如“带隙 1–2 eV，体积模量至少 50 GPa”")
    if not {"positive","negative"} <= {c["role"] for c in card["controls"]}:
        missing.append("登记正负对照、理由和来源，可发送“如何添加对照”或打开“编辑方案”")
    next_step = "请" + "，并".join(missing) + "。" if missing else "可在左侧全自动运行，或在右侧仅测试当前方案。"
    return (f"候选池筛选　{names}{required}，每胞 ≤ {pool['max_atoms']} 原子，按库内顺序最多取 {card['max_candidates']} 个，检查几何并去重。\n"
            f"多目标筛选　{rules or '待设定'}。按条件顺序排名，最多保留 {card['shortlist']} 个。\n{next_step}")


def normalize(text):
    text = unicodedata.normalize("NFKC", text).replace("−","-")
    text = re.sub(r"\\(?:[()[\],]|mathrm|text|,|;)|[$*{}|]", " ", text)
    text = re.sub(r"\\ge(?:qslant|q)?(?![a-zA-Z])", "≥", text)
    text = re.sub(r"\\le(?:qslant|q)?(?![a-zA-Z])", "≤", text)
    text = re.sub(r"\s+", "", text)
    return (text.replace("毫电子伏特", "meV").replace("毫电子伏", "meV")
            .replace("电子伏特", "eV").replace("电子伏", "eV")
            .replace("每原子", "/atom").replace("/原子", "/atom")
            .replace("吉帕", "GPa").replace("千帕", "kPa").replace("兆帕", "MPa"))


def property_names(card, catalog):
    names = {normalize(r["property"]): k for k, r in catalog.items()}
    names.update(LABELS)
    names.update({k:k for k in catalog})
    gaps = [t["alias"] for t in card["targets"] if t["alias"] in model_loop.proxy_group("mbj_gap")]
    if len(gaps) == 1:
        names["带隙"] = gaps[0]
    return {k.lower():v for k,v in names.items()}


def condition_pattern(lookup):
    names = "|".join(re.escape(k) for k in sorted(lookup, key=len, reverse=True))
    return re.compile(
        rf"(?P<name>{names})(?:的)?(?P<bound>范围|下限|上限)?"
        r"(?:需要|要求|应当|希望|要|应|需)?(?:改为|改成|设为|控制在|限制在|提高到|降低到|降到|调整到|调整为|为|在|介于|:)?"
        r"(?P<op>不低于|不小于|不超过|不高于|不大于|至少|最多|达到|≥|≤|>=|<=|=|大于等于|小于等于|大于|小于|高于|低于|>|<)?"
        rf"(?P<a>{NUM})(?:[-–—~至到](?P<b>{NUM}))?", re.I)


def parse_condition(match, tail, alias, unit):
    """Read the comparator and units from the original expression, never from generated text."""
    if match["op"] in (">", "<", "大于", "小于", "高于", "低于"):
        raise ValueError("当前筛选使用含边界的上下限，请确认是否改用 ≥ 或 ≤。")
    suffix = re.match(r"[a-zA-ZμÅ%°/·^³²_0-9⁻()]+", tail)
    written = suffix[0] if suffix else ""
    if written.endswith(")") and "(" not in written:
        written = written.rstrip(")")
    expected = normalize(unit)
    factor = 1
    if written:
        if written.startswith("M") and written[1:].lower() in ("ev", "ev/atom"):
            raise ValueError("请核对能量单位，毫电子伏写作 meV。")
        if written.lower() in ("mev", "mev/atom") and expected.lower() == written[1:].lower():
            factor = .001
        elif unit == "mₑ" and written.lower() in ("m0","m_0","me","m_e"):
            pass
        elif written.lower() != expected.lower():
            raise ValueError(f"{alias} 的单位为 {unit}，请核对原文中的 {written}。")
    value = float(match["a"]) * factor
    if match["b"] is not None:
        high = float(match["b"]) * factor
        if value > high:
            raise ValueError(f"{alias} 的下限不能超过上限。")
        return dict(min=value, max=high, prefer=(value+high)/2)
    op = match["op"]
    ending = tail[len(written):]
    if op in ("≤","<=","最多","不超过","不高于","不大于","小于等于") or match["bound"]=="上限" or ending.startswith("以下"):
        return dict(max=value, prefer="min")
    if op == "=":
        return dict(min=value, max=value, prefer=value)
    if op or match["bound"]=="下限" or ending.startswith("以上"):
        return dict(min=value, prefer="max")
    return dict(prefer=value)


def parse(card, message, *, presets=True, evidence=None, issues=None):
    """Parse only explicit commands. Unrecognised text cannot launch a calculation."""
    plan = deepcopy(card)
    if presets and re.match(r"^(?:添加|登记)?(?:正对照|负对照|参照)\s*[|｜]",message):
        fields = [s.strip() for s in re.split(r"[|｜]",message)]
        if len(fields) != 5:
            raise ValueError(CONTROL_HELP)
        role, name, mp_id, reason, source = fields
        role = re.sub(r"^(添加|登记)","",role)
        plan["controls"].append(dict(role=CONTROL_ROLES[role], name=name, mp_id=mp_id,
                                     reason=reason, source=source))
        return validate(plan), f"已将 {name}（{mp_id}）登记为{role}。\n"+describe(plan)
    remove_control = re.fullmatch(r"(?:移除|删除|去掉)对照\s*(mp-\d+)[。]?",message)
    if presets and remove_control:
        mp_id = remove_control[1]
        plan["controls"] = [c for c in plan["controls"] if c["mp_id"] != mp_id]
        if len(card["controls"]) == len(plan["controls"]):
            raise ValueError(f"当前方案没有登记 {mp_id}。")
        return validate(plan), f"已移除对照 {mp_id}。\n"+describe(plan)
    if presets and re.search(r"(?:如何|怎么|格式|添加|登记).{0,8}对照|对照.{0,8}(?:格式|怎么|如何)",message):
        return card, CONTROL_HELP
    changes = []
    catalog = models.screen_catalog(models.catalog())
    lookup = property_names(plan, catalog)
    prop = "|".join(re.escape(k) for k in sorted(lookup,key=len,reverse=True))
    conditions = condition_pattern(lookup)
    message = re.sub(r"(?<=\d),(?=\d{3}(?:\D|$))","",message)
    message = re.sub(r"\n\s*(?=[≥≤<>=])"," ",message)
    message = re.sub(r"([≥≤<>=])\s*\n", r"\1 ", message)
    for chunk in re.split(r"[，,；;。\n]+",message):
        part = chunk.strip()
        if not part:
            continue
        context = re.fullmatch(r"(应用场景|用途|目标|背景)[为是：: ]+(.+)",part)
        if context:
            key = {"用途":"application","应用场景":"application","目标":"objective","背景":"background"}[context[1]]
            plan["context"][key] = context[2]
            changes.append(context[1])
            if presets:
                continue
        for key,pattern in [("max_candidates",r"(?:取材上限|预算|候选池|最多取|取材|筛选)\s*(?:设为|改为|改成|为|上限)?\s*(\d+)"),
                            ("shortlist",r"(?:取前|保留前|前|入围名额|保留|入围)\s*(?:设为|改为|改成|为)?\s*(\d+)"),
                            ("max_atoms",r"(?:每胞|原子数|每个晶胞)\s*(?:最多|不超过|≤|<=|上限|改为|为)?\s*(\d+)")]:
            match = re.search(pattern,part)
            if match:
                if re.match(r"[.，,]\d",part[match.end():]):
                    raise ValueError("数量需要填写整数。")
                dest = plan["pool"] if key=="max_atoms" else plan
                dest[key] = int(match[1])
                changes.append(key)
        pool = re.search(r"(允许元素|元素范围|只含|必含|必须含有|必须含|元素)\s*(?:设为|改为|改成|为|[:：])?\s*([A-Z][A-Za-z、 -]*)",part)
        if pool:
            key = "contains" if pool[1].startswith("必") else "allow"
            plan["pool"][key] = elements(re.split(r"[、 -]+",pool[2].strip()))
            changes.append(key)
        compact = normalize(part)
        switch = re.fullmatch(rf"(?:将|把)?({prop})(?:模型)?(?:换成|换为|改用|切换到|替换为)({prop})",compact,re.I)
        if switch:
            old, new = (lookup[k.lower()] for k in switch.groups())
            target = next((r for r in plan["targets"] if r["alias"] == old),None)
            if not target:
                raise ValueError(f"当前方案中没有 {old}。")
            if model_loop.observable(catalog[old]) != model_loop.observable(catalog[new]):
                raise ValueError("两项性质的定义、适用域或单位不同，请分别设置条件。")
            target["alias"] = new
            target["weight"] = catalog[new]["weight"]
            for control in plan["controls"]:
                expect = control.get("expect",{})
                if old in expect:
                    expect[new] = expect.pop(old)
            if lookup["带隙"] == old:
                lookup["带隙"] = new
            changes.append(new)
            continue
        matches = list(conditions.finditer(compact))
        for index, match in enumerate(matches):
            alias = lookup[match["name"].lower()]
            unit = catalog[alias]["unit"]
            prefix = compact[:match.start()]
            if re.search(r"(?:光学|直接|间接|光子|自旋|校正后|修正后|HSE06|GW|不要求|不考虑|无需|不要|取消)$",prefix,re.I):
                continue
            end = matches[index+1].start() if index+1 < len(matches) else len(compact)
            tail = compact[match.end():end]
            try:
                patch = parse_condition(match,tail,alias,unit)
            except ValueError as error:
                if issues is None:
                    raise
                issues.append(dict(text=match[0]+re.split(r"[\u4e00-\u9fff]",tail)[0][:20], note=str(error)))
                continue
            rule = next((r for r in plan["targets"] if r["alias"]==alias),None)
            if rule is None:
                rule = {"alias":alias,"unit":unit}
                plan["targets"].append(rule)
            if {"min","max"} & patch.keys() and any(rule.get(k) != patch[k] for k in ("min","max") if k in patch):
                for control in plan["controls"]:
                    control.get("expect",{}).pop(alias,None)
            rule.update(patch)
            # An explicitly named estimator is binding. A generic property may use a compatible proxy.
            if match["name"].lower() == alias or re.match("(?i:HSE|PBE|mBJ)带隙", match["name"]):
                rule["weight"] = catalog[alias]["weight"]
            if alias in model_loop.proxy_group("mbj_gap"):
                lookup["带隙"] = alias
            if evidence is not None:
                evidence[alias] = match[0]
            changes.append(alias)
        remove = re.fullmatch(rf"(?:移除|删掉|删除|去掉)({prop})",compact,re.I)
        if remove:
            alias = lookup[remove[1].lower()]
            plan["targets"] = [t for t in plan["targets"] if t["alias"]!=alias]
            for c in plan["controls"]:
                c.get("expect",{}).pop(alias,None)
            changes.append(alias)
    if changes:
        return validate(plan), "已按识别到的条件更新方案，请核对以下取材范围、单位和门槛。\n"+describe(plan)
    if re.search("模型|权重",message):
        return card, "\n".join(f"{t['alias']}　{catalog[t['alias']]['property']} · {catalog[t['alias']]['model']}" for t in card["targets"]) or "请先在方案中选择目标性质。"
    if re.search("指标|召回|压缩|对照",message):
        return card, "正对照召回率 ≥ 80%，负对照入围率 ≤ 25%，候选池压缩率 ≥ 50%。按登记的正、负晶相分别取分母。压缩率为 1 − 入围数 / 提交数。参照相单列。"
    if re.search("方案|流程|下一步|怎么做",message):
        return card, describe(card)
    return card, "支持本地规则指令。可发送“元素范围 Ga In As P，带隙 1–2 eV，取前 6 名”“使用哪些模型”“把带隙换成 HSE 带隙”或“开始经典材料测试”。其他条件请打开“编辑方案”核对。"
