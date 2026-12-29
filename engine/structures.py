"""Prepare ordered bulk CIFs and optionally relax them with the library's ASE calculators."""
from pathlib import Path
import math
import sys
import os
import hashlib

BIN = Path(os.environ.get("CRYSTALFLOW_MODEL_ROOT", Path(__file__).resolve().parents[1] / "assets/MODEL")).resolve() / "bin"
MODELS = {1: "01-MACE-MH-1", 2: "02-MatterSim-v1-5M", 3: "03-NEP89"}


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


import numpy as np
from ase import Atoms, units
from ase.data import atomic_numbers
from ase.filters import FrechetCellFilter
from ase.io import read, write
from ase.neighborlist import neighbor_list
from ase.optimize import BFGS

POTENTIALS = {"MatterSim": 2, "MACE-MH-1": 1, "NEP89": 3}


def load_potential(name, hashes):
    sys.path.insert(0, str(BIN / "15-tabGAP/benchmark/hea"))
    from check_alloys import make_calculator
    key = POTENTIALS[name]
    directory = BIN / MODELS[key]
    for relative, expected in hashes.items():
        if sha256(directory / relative) != expected:
            raise ValueError(f"权重校验失败 {relative}")
    return make_calculator(key, directory)


def read_bulk(path):
    images = read(path, format="cif", index=":", do_not_split_by_at_sign=True)
    if len(images) != 1 or not len(images[0]):
        raise ValueError("每份 CIF 需要一个非空结构")
    atoms = images[0]
    for site in atoms.info.get("occupancy", {}).values():
        if len(site) != 1 or not math.isclose(float(next(iter(site.values()))), 1, abs_tol=1e-6):
            raise ValueError("部分占位或混占，请先确定有序构型")
    check_geometry(atoms)
    # Keep geometry and species only. Old occupancy labels cannot follow substitutions.
    return Atoms(numbers=atoms.numbers, cell=atoms.cell, positions=atoms.positions, pbc=True)


def check_geometry(atoms):
    if not atoms.pbc.all() or not np.isfinite(atoms.cell.array).all() or not atoms.cell.volume > 1e-8:
        raise ValueError("需要有效的三维周期晶胞")
    if not np.isfinite(atoms.positions).all() or min(atoms.numbers) <= 0:
        raise ValueError("坐标或元素无效")
    fractional = atoms.get_scaled_positions(wrap=True)
    ordered = np.sort(fractional, axis=0)
    gaps = np.diff(ordered, axis=0, append=ordered[:1] + 1)
    if np.max(gaps / atoms.cell.reciprocal().lengths()) > 10:
        raise ValueError("沿晶面法向的空隙超过 10 Å，需确认体相适用性")
    if len(neighbor_list("d", atoms, cutoff=0.5)):
        raise ValueError("检测到小于 0.5 Å 的周期原子间距，请检查重叠")


def geometry_key(atoms):
    """Conservatively identify copies in the same cell, independent of atom order."""
    coords = np.round(atoms.get_scaled_positions(), 8) % 1
    sites = sorted((int(z), *row) for z, row in zip(atoms.numbers, coords))
    return tuple(atoms.cell.cellpar().round(8)), tuple(sites)


def substitute(parent, mapping):
    symbols = parent.get_chemical_symbols()
    for old, new in mapping.items():
        if old not in symbols or new not in atomic_numbers or new == "X" or old == new:
            raise ValueError(f"请核对母相与替换元素 {old} → {new}")
    new_symbols = [mapping.get(s, s) for s in symbols]
    return Atoms(new_symbols, positions=parent.positions, cell=parent.cell, pbc=True)


def check_species(atoms, calculator, model):
    if model == "NEP89":
        path = BIN / MODELS[3] / "weights/nep89_20250409.txt"
        with path.open() as stream:
            elements = stream.readline().split()[2:]
        supported = {atomic_numbers[symbol] for symbol in elements}
    elif model == "MACE-MH-1":
        supported = set(calculator.z_table.zs)
    else:
        supported = set(range(1, 95))
    if not set(atoms.numbers) <= supported:
        raise ValueError(f"{model} 的元素范围不覆盖此结构")


def relax(atoms, calculator, options, output):
    check_species(atoms, calculator, options["model"])
    atoms.calc = calculator
    opt = BFGS(FrechetCellFilter(atoms), logfile=None)
    # Check physical forces and stress separately, including the initial and final step.
    for _ in opt.irun(fmax=0.0, steps=options["steps"]):
        forces = atoms.get_forces()
        stress = atoms.get_stress(voigt=False) / units.GPa
        energy = float(atoms.get_potential_energy())
        if not (np.isfinite(forces).all() and np.isfinite(stress).all() and math.isfinite(energy)):
            raise ValueError("势函数返回非有限数")
        fmax = float(np.linalg.norm(forces, axis=1).max())
        max_stress = float(np.abs(stress).max())
        converged = fmax <= options["fmax_eV_A"] and max_stress <= options["stress_GPa"]
        if converged:
            break
    check_geometry(atoms)
    write(output, atoms, format="cif")
    return {
        "steps": opt.nsteps, "converged": converged, "energy_eV_cell": energy,
        "fmax_eV_A": fmax, "max_abs_stress_GPa": max_stress,
        "forces_eV_A": forces.tolist(), "stress_GPa": stress.tolist(),
    }
