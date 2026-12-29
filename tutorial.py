"""Deterministic teaching example using the same TPE optimizer and quality checks as live projects."""
from functools import lru_cache

import bayes
from engine_bridge import prescreen

# Two synthetic prediction columns. The first six rows are positives, the remaining eight negatives.
SCORES = {
    "A": [92, 87, 72, 69, 64, 61, 94, 86, 76, 68, 66, 55, 51, 38],
    "B": [97, 93, 89, 86, 81, 77, 82, 74, 62, 58, 51, 43, 39, 32],
}


@lru_cache(maxsize=1)
def example():
    top = 6
    baseline = 80
    card = {"targets": [{"alias": "A", "min": baseline}]}
    study = dict(seed=bayes.SEED, version=bayes.library().__version__,
                 dims={"model_0": list(SCORES), "margin_0": list(range(-4, 5))},
                 initial={"model_0": "A", "margin_0": 0}, ranked=[],
                 limits=prescreen.DEFAULTS, observations=[])
    rounds = []
    for number in range(1, 7):
        choice = bayes.recommend(card, study)
        model = choice["models"][0]
        threshold = baseline * (1 - choice["params"]["margin_0"] / 20)
        scores = SCORES[model]
        ordered = sorted(range(len(scores)), key=scores.__getitem__, reverse=True)
        selected = [i for i in ordered if scores[i] >= threshold][:top]
        controls = [dict(role="positive" if i < 6 else "negative", evaluated=True, shortlisted=i in selected)
                    for i in range(len(scores))]
        quality = prescreen.evaluate(controls, len(scores), len(selected), 0, study["limits"])
        bayes.observe(study, choice["params"], quality, number)
        rounds.append(dict(number=number, model=model, threshold=round(threshold), engine=choice["engine"],
                           quality=quality, selected=selected))
        if quality["status"] == "passed":
            break
    return dict(version=study["version"], seed=study["seed"], rounds=rounds, scores=SCORES, top=top)
