#!/usr/bin/env python3
"""Compare explicit PyTOM template variants at one fixed pick budget."""
import argparse
import json
import math
import os
from pathlib import Path
import re
import shlex
import subprocess

from tm_eval_agreement import agreement_at_threshold, read_star_coords


def plan(spec):
    if not re.fullmatch(r"[\w][\w.-]*", spec["tomo"]) or (type(spec["budget"]) != int or spec["budget"] <= 0):
        raise ValueError("Expected one tomogram basename and a positive pick budget")
    if not Path(spec["species_conf"]).is_absolute() or not Path(spec["species_conf"]).is_file():
        raise ValueError("Supply an absolute existing species_conf")
    variants = spec["variants"]
    if not variants:
        raise ValueError("Supply variants, beginning with your baseline")
    for v in variants:
        if type(v["invert"]) != int or v["invert"] not in (0, 1) or (
                v["lowpass_A"] is not None and not (0 < float(v["lowpass_A"]) < math.inf)):
            raise ValueError("Expected integer invert 0/1 and positive lowpass_A or null for the PyTOM default")
        if not Path(v["angles"]).is_absolute() or not Path(v["angles"]).is_file():
            raise ValueError(f"Missing angle list: {v['angles']}")
    for name in ("reference", "species_conf"):
        if spec.get(name) and not (Path(spec[name]).is_absolute() and Path(spec[name]).is_file()):
            raise ValueError(f"Missing {name}: {spec[name]}")
    if spec.get("reference") and not (0 < float(spec["radius_A"]) < math.inf):
        raise ValueError("Supply a positive reference match radius_A")
    if spec.get("holdout") and (spec["holdout"] == spec["tomo"] or
                                  not re.fullmatch(r"[\w][\w.-]*", spec["holdout"])):
        raise ValueError("holdout must be a distinct tomogram basename")
    if spec.get("reference"):
        for series in filter(None, (spec["tomo"], spec.get("holdout"))):
            ref = read_star_coords(spec["reference"], tomo=series, angpix=spec.get("ref_angpix"))
            if ref.empty or not all(ref[c].map(math.isfinite).all() for c in ("x_A", "y_A", "z_A")):
                raise ValueError(f"Expected finite reference particles for {series}")
    return {"variants": variants, "tomo": spec["tomo"], "budget": spec["budget"],
            "metric": "reference F1" if spec.get("reference") else "peak-to-background SNR proxy"}


def score(spec, tomo, star):
    candidates = read_star_coords(star, tomo=tomo, require_score=True)
    picks = candidates.nlargest(spec["budget"], "score")
    if not picks.score.map(math.isfinite).all():
        raise ValueError("Non-finite candidate score")
    if spec.get("reference"):
        ref = read_star_coords(spec["reference"], tomo=tomo, angpix=spec.get("ref_angpix"))
        if ref.empty:
            raise ValueError(f"No reference particles for {tomo}")
        stats = agreement_at_threshold(picks, ref, float(spec["radius_A"]), float(picks.score.min()) if len(picks) else 0)
        return dict(stats, rank_score=stats["f1"])
    bg = json.loads((star.parent / "background.json").read_text())
    if len(picks) != spec["budget"] or not (0 < bg["std"] < math.inf) or not math.isfinite(bg["mean"]):
        raise ValueError("SNR comparison needs the full pick budget and finite nonconstant score-map background")
    snr = (float(picks.score.mean()) - bg["mean"]) / bg["std"]
    return {"rank_score": snr, "n_candidate": len(picks), "proxy": True}


def run(spec, scripts, out):
    summary = plan(spec)
    out.mkdir(parents=True, exist_ok=False)
    report = dict(summary, trials=[])
    def trial(index, tomo):
        variant = spec["variants"][index]
        folder = out / f"{tomo}-{index}"
        folder.mkdir()
        conf = folder / "species.conf"
        settings = {"TEMPLATE_INVERT": variant["invert"], "LPF_RESOLUTION": variant["lowpass_A"] or "",
                    "ANGLE_LIST": Path(variant["angles"]).resolve(), "NUM_CANDIDATES": spec["budget"],
                    "TEMPLATES_DIR": folder, "MIN_SCORE": spec.get("min_score", -1)}
        conf.write_text("source " + shlex.quote(str(Path(spec["species_conf"]).resolve())) + " || return 1\n"
                        + "".join(f"{k}={shlex.quote(str(v))}\n" for k, v in settings.items())
                        + 'TEMPLATE="${TM_LABEL}_tm"\nTEMPLATE_MRC="$TEMPLATES_DIR/${TEMPLATE}.mrc"\n')
        env = dict(os.environ, SKILL_DIR=str(scripts.parent), SPECIES_CONF=str(conf),
                   OPUS_PILOT_RESULT=str(folder / "result"), OPUS_PILOT_BACKGROUND="0" if spec.get("reference") else "1")
        for cmd in ([scripts / "gen_template_from_mrc.slurm"], [scripts / "tm_pilot.slurm", tomo]):
            with (folder / "pilot.log").open("a") as log:
                subprocess.run(["bash", *cmd], env=env, check=True, stdout=log, stderr=subprocess.STDOUT)
        star = Path((folder / "result").read_text().strip())
        return dict(variant=index, tomo=tomo, candidate=str(star), **score(spec, tomo, star))

    for i in range(len(spec["variants"])):
        report["trials"].append(trial(i, spec["tomo"]))
    winner = max(report["trials"], key=lambda r: r["rank_score"])["variant"]
    report["recommended"] = spec["variants"][winner]
    if spec.get("holdout"):
        report["holdout"] = [trial(i, spec["holdout"]) for i in dict.fromkeys((0, winner))]
    (out / "report.json").write_text(json.dumps(report, indent=2, allow_nan=False))
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("plan", "run"))
    parser.add_argument("spec", type=Path)
    parser.add_argument("--scripts", type=Path, default=Path(__file__).resolve().parents[2] / "opus-et-warp/scripts")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    spec = json.loads(args.spec.read_text())
    if args.action == "run" and not args.out:
        parser.error("run requires a new --out directory")
    result = plan(spec) if args.action == "plan" else run(spec, args.scripts.resolve(), args.out.resolve())
    print(json.dumps(result, indent=2, allow_nan=False))
