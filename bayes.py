"""Multi-objective selection from a frozen, mixed, development-only search space."""
from itertools import islice, product
import math
import warnings

import autopilot
from engine_bridge import models, prescreen
import model_loop

SEED = 1729
METRICS = ("recall", "negative_rate", "compression")


def library():
    try:
        import optuna
    except ImportError as exc:
        raise ValueError("当前服务环境缺少 Optuna，请安装 optuna==4.9.0 或选择逐项调整。") from exc
    optuna.logging.set_verbosity(optuna.logging.WARNING)
    return optuna


def margin(rule, step):
    if step == 0:
        return {}
    patch = {}
    for bound, direction in (("min", -1), ("max", 1)):
        value = rule.get(bound)
        if value:
            changed = value + direction * step * abs(value) / 20
            if not math.isfinite(changed):
                return None
            patch[bound] = float(f"{changed:.12g}")
    if patch.get("min", rule.get("min", -math.inf)) > patch.get("max", rule.get("max", math.inf)):
        return None
    return patch


def space_for(card, analysis, formulas):
    """Only model-compatible slots, MP-suggested bounds and potentially competitive ranks."""
    optuna = library()
    ranked = [i for i, t in enumerate(card["targets"]) if "prefer" in t]
    if len(card["controls"]) <= card["shortlist"]:
        ranked = []
    relevant = {r["alias"] for i, r in enumerate(card["targets"]) if i in ranked or {"min", "max"} & r.keys()}
    choices, notes = model_loop.options(models.catalog(), card, relevant, [{"formula": f} for f in formulas], {})
    dims, initial = {}, {}
    fixed = set(autopilot.aliases(card))
    suggested = autopilot.adjustable(analysis)
    for i, rule in enumerate(card["targets"]):
        alias = rule["alias"]
        alternatives = [k for k in choices.get(alias, []) if k not in fixed]
        if alternatives:
            dims[f"model_{i}"] = [alias, *alternatives]
            initial[f"model_{i}"] = alias
        if alias in suggested and (rule.get("min") or rule.get("max")):
            steps = [s for s in range(-4, 5) if margin(rule, s) is not None]
            if len(steps) > 1:
                dims[f"margin_{i}"] = steps
                initial[f"margin_{i}"] = 0
    # Divide 10 units among the preferred slots. -1 retains the original lexicographic ranking.
    for j in range(len(ranked) - 1):
        dims[f"rank_{j}"] = list(range(-1 if j == 0 else 0, 11))
        initial[f"rank_{j}"] = -1 if j == 0 else 0
    return dict(seed=SEED, version=optuna.__version__, dims=dims, initial=initial, ranked=ranked,
                limits=prescreen.thresholds(card.get("prescreen", {})), observations=[]), notes


def weights(params, ranked):
    if params.get("rank_0", -1) < 0:
        return None
    remaining, shares = 10, []
    for j in range(len(ranked) - 1):
        share = min(remaining, params[f"rank_{j}"])
        remaining -= share
        shares.append(share / 10)
    return [*shares, remaining / 10]


def proposal(card, study, params, source):
    aliases = autopilot.aliases(card)
    changes, overrides = [], []
    for i, rule in enumerate(card["targets"]):
        model = params.get(f"model_{i}", aliases[i])
        if model != aliases[i]:
            changes.append(f"{aliases[i]} → {model}")
            aliases[i] = model
        step = params.get(f"margin_{i}", 0)
        overrides.append(margin(rule, step))
        if step:
            changes.append(f"{model} {'放宽' if step > 0 else '收紧'} {abs(step)*5}%")
    if len(set(aliases)) != len(aliases):
        return None
    variant = {}
    if any(overrides):
        variant["overrides"] = overrides
    shares = weights(params, study["ranked"])
    if shares:
        variant["rank_weights"] = shares
        changes.append("排序权重 " + " / ".join(f"{w:.0%}" for w in shares))
    label = "，".join(changes) or "固定目标 · 开发集基线"
    if variant:
        variant["name"] = label[:100]
    n = len(study["observations"])
    reason = (f"依据 {n} 组开发实测，联合优化 Recall@K、负对照入围率和压缩率。"
              if n else "冻结开发组与独立盲组，先按原始判据测量开发组。")
    return dict(models=aliases, profile=int(bool(variant)), variant=variant, params=params,
                engine=source, label=label, reason=reason)


def observe(study, params, quality, run):
    if quality["limits"] != study["limits"] or any(quality[k] is None for k in METRICS):
        raise ValueError("开发回测缺少有效分母或验收线变化，请核对分组。")
    study["observations"].append(dict(params=params, values=[quality[k] for k in METRICS],
                                      incomplete=quality["status"] == "incomplete", round=run))


def sampler(study):
    optuna = library()
    limits = study["limits"]
    if study["version"] != optuna.__version__:
        raise ValueError("Optuna 版本已变更，请按原版本继续该研究。")

    def constraints(trial):
        recall, negative, compression = trial.user_attrs["metrics"]
        return (limits["min_recall"] - recall, negative - limits["max_negative"],
                limits["min_compression"] - compression, int(trial.user_attrs["incomplete"]))

    distributions = {}
    for key, values in study["dims"].items():
        if key.startswith("model_"):
            distributions[key] = optuna.distributions.CategoricalDistribution(values)
        else:
            distributions[key] = optuna.distributions.IntDistribution(min(values), max(values))
    history = study["observations"]
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", optuna.exceptions.ExperimentalWarning)
        tpe = optuna.samplers.TPESampler(seed=study["seed"] + len(history), n_startup_trials=2,
                                         multivariate=True, constraints_func=constraints)
    search = optuna.create_study(directions=["maximize", "minimize", "maximize"], sampler=tpe)
    # Re-tell only completed development observations, including constraints, on every restart.
    for obs in history:
        search.enqueue_trial(obs["params"])
        trial = search.ask(distributions)
        trial.set_user_attr("incomplete", obs["incomplete"])
        trial.set_user_attr("metrics", obs["values"])
        search.tell(trial, obs["values"])
    return search, distributions


def grid(study):
    dims = study["dims"]
    for values in product(*dims.values()):
        yield dict(zip(dims, values, strict=True))


def recommend(card, study):
    history = study["observations"]
    if not history:
        return proposal(card, study, study["initial"], "Optuna · 基线")
    if not study["dims"]:
        return None

    def key(params):
        # Distinct raw allocations can realize identical weights. Score a physical plan once.
        return (tuple(sorted((k, v) for k, v in params.items() if not k.startswith("rank_"))),
                tuple(weights(params, study["ranked"]) or []))

    used = {key(o["params"]) for o in history}
    if len(used) >= math.prod(map(len, study["dims"].values())):
        return None
    search, distributions = sampler(study)
    source = "Optuna · 探索" if len(history) < 2 else "Optuna · 多目标 TPE"
    for _ in range(16):
        trial = search.ask(distributions)
        choice = proposal(card, study, trial.params, source)
        if choice and key(trial.params) not in used:
            return choice
        search.tell(trial, state=library().trial.TrialState.FAIL)
    # Bound enumeration, in particular when several slots share the same proxy family.
    for params in islice(grid(study), 10000):
        if key(params) not in used:
            choice = proposal(card, study, params, "Optuna · 去重补点")
            if choice:
                return choice
    return None
