"""Compare ordered bulk structures within a round and against frozen references."""
from collections import defaultdict
import math
from pymatgen.analysis.structure_matcher import StructureMatcher
from pymatgen.core import Structure

from materials import atoms_from_record, composition, dataset, records
from structures import geometry_key

DEFAULTS = dict(mode="global", ltol=0.005, stol=0.02, angle_tol=0.3,
                reference_runs=[], reference_datasets=[])


def settings(options):
    if not isinstance(options, dict) or options.keys() - DEFAULTS.keys():
        raise ValueError("请核对 dedup 字段")
    values = {**DEFAULTS, **options}
    if values["mode"] not in ("global", "exact"):
        raise ValueError("dedup.mode 应为 global 或 exact")
    for key in ("ltol", "stol", "angle_tol"):
        v = values[key]
        if type(v) not in (float, int) or not math.isfinite(v) or not v > 0:
            raise ValueError(f"dedup.{key} 应为有限正数")
    for key in ("reference_runs", "reference_datasets"):
        refs = values[key]
        if not isinstance(refs, list) or any(not isinstance(s, str) or not s.strip() for s in refs):
            raise ValueError(f"dedup.{key} 应为 ID 列表")
        if len(refs) != len(set(refs)):
            raise ValueError(f"dedup.{key} 出现重复 ID")
    return values


def references(db, options):
    result = {"runs": {}, "datasets": {}}
    for name in options["reference_datasets"]:
        result["datasets"][name] = dataset(db, name)["sha"]
    for run in options["reference_runs"]:
        row = db.execute("SELECT signature,state FROM runs WHERE id=?", (run,)).fetchone()
        if not row or row["state"] != "complete":
            raise ValueError(f"参考轮次缺失或未完成 {run}")
        result["runs"][run] = row["signature"]
    return result


def crystal(atoms):
    return Structure(atoms.cell.array, atoms.get_chemical_symbols(), atoms.get_scaled_positions())


class Index:
    """First matching representative wins. Historical references apply to final states only."""

    def __init__(self, options, db=None):
        self.db = db
        self.options = options
        self.exact = {}
        self.buckets = defaultdict(list)
        self.loaded = set()
        self.matcher = None
        if options["mode"] == "global":
            self.matcher = StructureMatcher(ltol=options["ltol"], stol=options["stol"],
                                            angle_tol=options["angle_tol"], primitive_cell=True,
                                            scale=False, attempt_supercell=True)

    def history(self, formula):
        for run in self.options["reference_runs"]:
            rows = self.db.execute("""
                SELECT c.id,c.final FROM structures t INDEXED BY by_formula
                CROSS JOIN candidates c INDEXED BY by_final ON c.final=t.sha
                WHERE t.formula=? AND c.run=? AND c.state IN ('pass','fail') ORDER BY c.id
            """, (formula, run))
            for row in rows:
                yield f"run:{run}/{row['id']}", row["final"]
        for name in self.options["reference_datasets"]:
            for row in records(self.db, name, formula):
                if not row["error"]:
                    yield f"dataset:{name}/{row['id']}", row["sha"]

    def add(self, atoms, name):
        formula = composition(atoms.get_chemical_symbols())
        if self.db is not None and formula not in self.loaded:
            for ref, sha in self.history(formula):
                reference = atoms_from_record(self.db, sha)
                key = geometry_key(reference)
                if key not in self.exact:
                    self.exact[key] = ref
                    if self.matcher:
                        self.buckets[formula].append((ref, crystal(reference)))
            self.loaded.add(formula)
        key = geometry_key(atoms)
        if key in self.exact:
            return dict(representative=self.exact[key], method="same_cell_8dp")
        if self.matcher:
            structure = crystal(atoms)
            for ref, representative in self.buckets[formula]:
                if self.matcher.fit(structure, representative):
                    self.exact[key] = ref
                    return dict(representative=ref, method="StructureMatcher")
            self.buckets[formula].append((name, structure))
        self.exact[key] = name
        return None
