"""Load the bundled screening engine and the operator's read-only scientific assets."""
import json
import os
from pathlib import Path
import sys

APP_DIR = Path(__file__).resolve().parent
MODEL = Path(os.getenv("CRYSTALFLOW_MODEL_ROOT", APP_DIR / "assets/MODEL")).resolve()
ROOT = MODEL.parent
SCRIPTS = APP_DIR / "engine"
sys.path.insert(0, str(SCRIPTS))
import materials
import models
import prescreen
import screen
import review


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))
