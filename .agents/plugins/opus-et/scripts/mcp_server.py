#!/usr/bin/env python3
"""Stdlib-only MCP (Model Context Protocol) stdio server for the OPUS-ET plugin.

TOOLS defines the typed interface across the five OPUS-ET skills.
Session filters that registry by host role before listing or dispatching tools.

Uses newline-delimited JSON-RPC 2.0 over stdin/stdout (MCP stdio transport).
Requires zero third-party packages to run; scientific tools invoke the workspace
`.venv/bin/python` (or `OPUS_ET_PYTHON` / `sys.executable`) via subprocess.
"""
from __future__ import annotations

import argparse
import csv
import importlib.util
import hashlib
import json
import math
import os
import re
import shlex
import socket
import subprocess
import uuid
import sys
from pathlib import Path
from typing import Any

SERVER_INFO = {"name": "opus-et", "version": "1.0.0"}
SUPPORTED_PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
HOST = socket.gethostname()

PLUGIN_ROOT = Path(os.environ.get("PLUGIN_ROOT") or Path(__file__).resolve().parent.parent).resolve()
SKILLS_DIR = PLUGIN_ROOT / "skills"


def _skill_path(skill_name: str, *parts: str) -> Path:
    return (SKILLS_DIR / skill_name).resolve().joinpath(*parts)


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load module {name} from {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _sci_python() -> str:
    override = os.environ.get("OPUS_ET_PYTHON")
    if override:
        return override
    # Check repo root relative to .agents/plugins/opus-et and current working dir
    candidates = [
        PLUGIN_ROOT.parent.parent.parent / ".venv" / "bin" / "python",
        Path.cwd() / ".venv" / "bin" / "python",
    ]
    for cand in candidates:
        if cand.is_file():
            return str(cand)
    return sys.executable


# Lazily cached stdlib helper modules from sibling skills & plugin scripts
_MOD_CACHE: dict[str, Any] = {}


def _mod(key: str):
    if key not in _MOD_CACHE:
        targets = {
            "run_state": _skill_path("opus-et-conductor", "scripts", "run_state.py"),
            "preflight": _skill_path("opus-et-conductor", "scripts", "preflight.py"),
            "diagnose_log": _skill_path("opus-et-conductor", "scripts", "diagnose_log.py"),
            "guard_sbatch": PLUGIN_ROOT / "scripts" / "guard_sbatch.py",
        }
        _MOD_CACHE[key] = _load_module(f"_opus_mcp_{key}", targets[key])
    return _MOD_CACHE[key]


def _run_cmd(argv: list[str], *, cwd: str | Path | None = None, env: dict[str, str] | None = None,
             timeout: int = 60):
    """Injectable subprocess wrapper for SLURM commands (`sbatch`, `squeue`)."""
    return subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)


def _gate_summary(state: dict[str, Any], species: str | None = None) -> dict[str, bool]:
    rs = _mod("run_state")
    return {gate: bool(rs.gate_approved(state, gate, species=species)) for gate, _ in rs.GATES}


def _all_species_gates(state: dict[str, Any]) -> dict[str, dict[str, bool]]:
    rs = _mod("run_state")
    species_list = list((state.get("project") or {}).get("species") or [])
    for cp in state.get("checkpoints") or []:
        sp = rs.normalize_species(cp.get("species")) if isinstance(cp, dict) else None
        if sp and sp not in species_list:
            species_list.append(sp)
    return {sp: _gate_summary(state, species=sp) for sp in species_list}


# ---------------------------------------------------------------------------
# Tool handlers
# ---------------------------------------------------------------------------

def _tool_preflight(args: dict[str, Any]) -> dict[str, Any]:
    pf = _mod("preflight")
    known = {
        k: args[k]
        for k in ("warp_dir", "warp_env", "opuset_env", "pytom_env")
        if args.get(k)
    }
    result = pf.probe(known)
    result["environment"]["scientific_python"] = pf.check_scientific_python(_sci_python())
    work_dir = args.get("work_dir")
    if work_dir:
        rs = _mod("run_state")
        with rs.edit_state(work_dir) as state:
            state["environment"] = result["environment"]
            state["cluster"] = result["cluster"]
            state["preflight"] = {
                "status": "done" if not result["missing"] else "pending",
                "missing": list(result["missing"]),
            }
            state["environment"]["execution_host"] = HOST
        result["state_saved"] = str(rs.state_path(work_dir))
    return result


def _tool_get_run_state(args: dict[str, Any]) -> dict[str, Any]:
    rs = _mod("run_state")
    work_dir = args["work_dir"]
    species = rs.normalize_species(args.get("species"))
    if args.get("create_if_missing", False):
        state = rs.init_state(work_dir)
    else:
        state = rs.load_state(work_dir)
    rs._check_project(state, work_dir)
    out = {
        "stale_phases": rs.stale_phases(state),
        "state_path": str(rs.state_path(work_dir)),
        "gate_approvals": _gate_summary(state, species=species),
        "state": state,
    }
    if species is not None:
        out["species"] = species
    species_gates = _all_species_gates(state)
    if species_gates:
        out["species_gates"] = species_gates
    return out


def _phase_script(phase, script=None):
    return _mod("guard_sbatch").resolve_phase(phase, script)[1]


def _tool_next_action(args):
    rs = _mod("run_state")
    work = Path(args["work_dir"]).resolve()
    state = rs.load_state(work) if rs.state_path(work).exists() else rs.new_state(work)
    rs._check_project(state, work)
    phase = args["phase"]
    guard = _mod("guard_sbatch")
    canonical, script = guard.resolve_phase(phase, args.get("script"))
    joint = script == "warp_m_refine.slurm"
    species = rs.normalize_species(args.get("species"))
    if not species and phase not in rs.SHARED_PHASES and not joint:
        return {"phase": phase, "next_action": "select_species"}
    tracked = phase if "members" in guard.PHASES[phase] else canonical
    key = "M" if joint else rs.phase_key(tracked, species)
    gates = _mod("guard_sbatch").SCRIPT_REQUIRED_GATES[script]
    return rs.next_action(state, key, gates, species, joint=joint)


def _review_inputs(state, args, species):
    rs = _mod("run_state")
    skill = args.get("skill_dir")
    default = _skill_path("opus-et-warp")
    work = Path(state["project"]["work_dir"])
    if not skill and not (work / state["project"].get("pipeline_conf", "pipeline.conf")).is_file() and (default / "pipeline.conf").is_file():
        skill = default
    return rs.checkpoint_inputs(state, args["gate"], species, skill_dir=skill,
                                species_conf=args.get("species_conf"))


def _evidence(args):
    evidence = args.get("evidence", {})
    if set(evidence) & {"gate", "decision", "phase", "species", "confirmation", "reviewed_inputs"}:
        raise ValueError("Checkpoint evidence contains reserved fields")
    return evidence


def _tool_open_checkpoint(args: dict[str, Any]) -> dict[str, Any]:
    rs = _mod("run_state")
    work_dir = args["work_dir"]
    species = rs.normalize_species(args.get("species"))
    sp = None if args["gate"] in rs.SHARED_GATES else species
    key = rs.phase_key(args["next_phase"], sp)
    with rs.edit_state(work_dir) as state:
        rs.record_checkpoint(state, args["gate"], "pending", args["next_phase"], species=sp,
                             reviewed_inputs=_review_inputs(state, args, sp))
    path = rs.state_path(work_dir)
    out = {
        "state_path": str(path),
        "gate": args["gate"],
        "phase": key,
        "status": state["phases"][key]["status"],
        "gate_approvals": _gate_summary(state, species=sp),
    }
    if sp is not None:
        out["species"] = sp
    return out


def _tool_record_checkpoint(args: dict[str, Any]) -> dict[str, Any]:
    rs = _mod("run_state")
    work_dir = args["work_dir"]
    if args["decision"] != "pending":
        raise ValueError("A human must confirm this decision")
    species = rs.normalize_species(args.get("species"))
    sp = None if args["gate"] in rs.SHARED_GATES else species
    with rs.edit_state(work_dir) as state:
        rs.record_checkpoint(state, args["gate"], "pending", args.get("next_phase"),
                             species=sp, reviewed_inputs=_review_inputs(state, args, sp), **_evidence(args))
    return _checkpoint_result(args, state)


def _checkpoint_result(args, state):
    rs = _mod("run_state")
    path = rs.state_path(args["work_dir"])
    species = rs.normalize_species(args.get("species"))
    sp = None if args["gate"] in rs.SHARED_GATES else species
    out = {
        "state_path": str(path),
        "gate": args["gate"],
        "decision": args["decision"],
        "gate_approvals": _gate_summary(state, species=sp),
    }
    if sp is not None:
        out["species"] = sp
    return out


def _tool_exclude_tomostar(args: dict[str, Any]) -> dict[str, Any]:
    rs = _mod("run_state")
    work_dir = args["work_dir"]
    with rs.edit_state(work_dir) as state:
        rs.exclude_tomostar(state, args["ts_name"], args.get("species"))
    path = rs.state_path(work_dir)
    return {
        "state_path": str(path),
        "excluded_tomostar": rs.exclusions(state, args.get("species")),
    }


_VALIDATION_EXPORTS = {
    "8c": ("ANALYZE_EPOCH", "M_RECON_DIR", "M_AUTO_FRAME", "M_FRAME_JSON", "SYM",
           "DIAMETER", "M_SELECTION_STAR", "M_FOURIER_RADIUS", "M_SPLIT_SEED"),
    "8d": ("M_RECON_DIR", "M_HALFMAP_THRESHOLD"),
    "Mb": ("M_RECON_DIR", "M_VERIFY_ONLY", "SYM", "DIAMETER", "SOURCE_NAME",
           "PROCESSING_DIR", "OPUSET_ENV", "M_DIR", "POPULATION_NAME"),
    "Mc": ("M_DIR", "POPULATION_NAME"),
}


def _tool_validate_phase(args: dict[str, Any]) -> dict[str, Any]:
    validate_sh = _skill_path("opus-et-warp", "validate.sh")
    cmd = ["bash", str(validate_sh), "--json"]
    if args.get("phase") is not None:
        cmd += ["--phase", str(args["phase"])]
    if args.get("species_conf"):
        cmd += ["--species", str(args["species_conf"])]
    if args.get("assume_env"):
        cmd.append("--assume-env")
    if args.get("dry_run"):
        cmd.append("--dry-run")
    if args.get("before_submit"):
        cmd.append("--before-submit")
    if args.get("config_only"):
        cmd.append("--config-only")

    env = os.environ.copy()
    # Never inject arbitrary sbatch exports into the validator process.
    exports = args.get("_phase_exports", {})
    for key in _VALIDATION_EXPORTS.get(args.get("phase"), ()):
        if key in exports:
            env[key] = str(exports[key])
            cmd += ["--expect-export", key]
    if args.get("pipeline_conf"):
        env["PIPELINE_CONF"] = str(args["pipeline_conf"])

    cwd = args.get("work_dir") or None
    proc = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=120)
    report: Any = None
    phase_completion: dict[str, Any] = {}
    if proc.stdout.strip():
        try:
            report = json.loads(proc.stdout)
            if isinstance(report, dict):
                phase_completion = _mod("run_state").phase_status_from_validate(report)
        except json.JSONDecodeError:
            report = {"raw_stdout": proc.stdout}
    return {
        "returncode": proc.returncode,
        "report": report,
        "phase_completion": phase_completion,
        "stderr": proc.stderr.strip(),
    }


def _tool_extract_config(args: dict[str, Any]) -> dict[str, Any]:
    script = _skill_path("opus-et-analysis", "scripts", "extract_config.py")
    proc = subprocess.run([_sci_python(), str(script), args["config_path"]],
                          capture_output=True, text=True, timeout=60)
    if proc.returncode:
        raise RuntimeError(proc.stderr.strip() or f"extract_config exited {proc.returncode}")
    return json.loads(proc.stdout)


def _tool_check_geometry(args):
    work = Path(args["work_dir"]).resolve()
    if not work.is_dir():
        raise FileNotFoundError(work)
    if args.get("action", "read") == "submit":
        submit = {k: v for k, v in args.items() if k != "action"}
        return _tool_submit_phase(dict(submit, phase="5c", script="warp_geometry_qc.slurm"))
    metrics = work / "gate1_qc/geometry_metrics.tsv"
    if not metrics.exists():
        return {"status": "unavailable", "metrics": str(metrics), "series": []}
    numbers = ("warp_scale", "warp_r", "z_direct_r", "z_mirrored_r", "tilt0_scale", "tilt0_r")
    series = []
    names = set()
    with metrics.open(newline="") as stream:
        rows = csv.DictReader(stream, delimiter="\t")
        if not {"TS", "verdict", "problems", *numbers}.issubset(rows.fieldnames or []):
            raise ValueError(f"Unexpected geometry summary header in {metrics}")
        for row in rows:
            ts = row["TS"]
            if not ts or Path(ts).name != ts or ts in names or row["verdict"] not in {"pass", "FAIL"}:
                raise ValueError(f"Invalid or duplicate geometry record: {ts!r}")
            names.add(ts)
            values = {k: float(row[k]) if row[k] else None for k in numbers}
            if any(v is not None and not math.isfinite(v) for v in values.values()):
                raise ValueError(f"Non-finite geometry metrics for {ts}")
            preview = metrics.parent / "geometry" / f"{ts}_geometry.png"
            result = metrics.parent / "geometry" / f"{ts}_geometry.json"
            missing = [name for name, path in (("preview", preview), ("result_json", result))
                       if not path.is_file() or not path.stat().st_size]
            # Older summaries counted the numerical result alone as the verdict.
            numeric = row.get("numeric_verdict", row["verdict"] if values["warp_scale"] is not None else None)
            verdict = "FAIL" if missing else row["verdict"]
            series.append({"tomo": ts, "recorded_verdict": row["verdict"], "numeric_verdict": numeric or None,
                           "verdict": verdict, "problems": row["problems"], "missing_artifacts": missing,
                           **values, "preview": None if "preview" in missing else str(preview)})
    return {"status": "recorded" if series else "empty", "metrics": str(metrics), "series": series,
            "failed_series": [r["tomo"] for r in series if r["verdict"] == "FAIL"]}


def _tool_evaluate_picks(args):
    for key in ("radius_A", "coords_angpix", "ref_angpix"):
        if key in args and args[key] <= 0:
            raise ValueError(f"{key} must be positive")
    script = _skill_path("opus-et-analysis", "scripts", "tm_eval_agreement.py")
    cmd = [_sci_python(), str(script), "--candidate", args["candidate"], "--reference", args["reference"],
           "--radius-A", str(args["radius_A"])]
    for key in ("coords_angpix", "ref_angpix", "tomo", "score_col"):
        if key in args:
            cmd.extend(["--" + key.replace("_", "-"), str(args[key])])
    proc = subprocess.run(cmd, cwd=args.get("work_dir"), capture_output=True, text=True, timeout=300)
    if proc.returncode:
        raise ValueError(proc.stderr.strip() or "Pick evaluation failed")
    result = json.loads(proc.stdout)
    if not result["n_reference"]:
        raise ValueError("No reference particles matched the requested selection")
    return result


def _tool_compute_fsc(args: dict[str, Any]) -> dict[str, Any]:
    script = _skill_path("opus-et-analysis", "scripts", "compute_fsc.py")
    cmd = [
        _sci_python(),
        str(script),
        "--half1", str(args["half1"]),
        "--half2", str(args["half2"]),
        "--apix", str(args["apix"]),
        "-o", str(args["out_prefix"]),
    ]
    if args.get("mask"):
        cmd += ["--mask", str(args["mask"])]
    if args.get("phase_randomize", True) is False:
        cmd.append("--no-phase-randomize")
    if args.get("rand_res") is not None:
        cmd += ["--rand-res", str(args["rand_res"])]
    if args.get("seed") is not None:
        cmd += ["--seed", str(args["seed"])]

    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or proc.stdout.strip() or f"compute_fsc exited {proc.returncode}")
    out_prefix = str(args["out_prefix"])
    return {
        "tsv": f"{out_prefix}_fsc.tsv",
        "png": f"{out_prefix}_fsc.png",
        "stdout": proc.stdout.strip(),
    }


def _tool_gen_gallery_cxc(args: dict[str, Any]) -> dict[str, Any]:
    script = _skill_path("opus-et-visualize", "scripts", "gen_gallery_cxc.py")
    cmd = [
        _sci_python(),
        str(script),
        "--maps-dir", str(args["maps_dir"]),
        "--out", str(args["out"]),
    ]
    if args.get("pattern"):
        cmd += ["--pattern", str(args["pattern"])]
    if args.get("percentile") is not None:
        cmd += ["--percentile", str(args["percentile"])]
    if args.get("level") is not None:
        cmd += ["--level", str(args["level"])]
    if args.get("columns") is not None:
        cmd += ["--columns", str(args["columns"])]
    if args.get("still"):
        cmd += ["--still", str(args["still"])]
    if args.get("movie"):
        cmd += ["--movie", str(args["movie"])]

    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or proc.stdout.strip() or f"gen_gallery_cxc exited {proc.returncode}")
    return {"out_cxc": str(args["out"]), "stdout": proc.stdout.strip()}


def _tool_gen_artiax_scene(args: dict[str, Any]) -> dict[str, Any]:
    script = _skill_path("opus-et-visualize", "scripts", "gen_artiax_scene.py")
    cmd = [
        _sci_python(),
        str(script),
        "--star", str(args["star"]),
        "--tomogram", str(args["tomogram"]),
        "--map", str(args["map_path"]),
        "--coords-angpix", str(args["coords_angpix"]),
        "--out-cxc", str(args["out_cxc"]),
    ]
    opt_value_flags = (
        ("tomo_angpix", "--tomo-angpix"),
        ("origin_angpix", "--origin-angpix"),
        ("stars_dir", "--stars-dir"),
        ("labels", "--labels"),
        ("tomo_name", "--tomo-name"),
        ("contour_level", "--contour-level"),
        ("contour_sd", "--contour-sd"),
        ("bg_color", "--bg-color"),
        ("tilt_x", "--tilt-x"),
        ("still_out", "--still-out"),
        ("movie_out", "--movie-out"),
        ("movie_rock", "--movie-rock"),
        ("movie_step", "--movie-step"),
    )
    for key, flag in opt_value_flags:
        if args.get(key) is not None:
            cmd += [flag, str(args[key])]
    if args.get("silhouettes"):
        cmd.append("--silhouettes")
    if args.get("shadows"):
        cmd.append("--shadows")

    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or proc.stdout.strip() or f"gen_artiax_scene exited {proc.returncode}")
    return {"out_cxc": str(args["out_cxc"]), "stdout": proc.stdout.strip()}


def _tool_check_sbatch(args: dict[str, Any]) -> dict[str, Any]:
    guard = _mod("guard_sbatch")
    work_dir = args.get("work_dir") or str(Path.cwd())
    payload = {
        "hookEventName": "PreToolUse",
        "cwd": work_dir,
        "workspacePaths": [work_dir],
        "toolCall": {
            "id": "mcp_precheck",
            "name": "run_command",
            "args": {"CommandLine": args["command_line"]},
        },
    }
    return guard.evaluate_hook(payload)


def _tool_diagnose_job(args: dict[str, Any]) -> dict[str, Any]:
    diag = _mod("diagnose_log")
    if not any(args.get(k) for k in ("err_path", "out_path", "log_text")) and not (
        args.get("work_dir") and args.get("job_id")
    ):
        raise ValueError("Provide err_path/out_path/log_text or both work_dir and job_id")
    return diag.diagnose_job(
        work_dir=args.get("work_dir"),
        job_id=args.get("job_id"),
        err_path=args.get("err_path"),
        out_path=args.get("out_path"),
        log_text=args.get("log_text"),
        head_lines=int(args.get("head_lines", 80)),
        tail_lines=int(args.get("tail_lines", 120)),
    )


def _tool_tm_auto_tune(args):
    spec = Path(args["spec"]).resolve()
    original = spec.read_bytes()
    if args.get("submit"):
        # The compute job may start long after the caller edits their draft.
        snapshots = Path(args["work_dir"]).resolve() / "tm_pilots/specs"
        snapshots.mkdir(parents=True, exist_ok=True)
        snapshot = snapshots / (hashlib.sha256(original).hexdigest() + ".json")
        staging = snapshots / uuid.uuid4().hex
        staging.write_bytes(original)
        staging.replace(snapshot)
        spec = snapshot
    proc = subprocess.run([_sci_python(), str(_skill_path("opus-et-analysis", "scripts", "tm_auto_tune.py")),
                           "plan", str(spec)], capture_output=True, text=True, timeout=60)
    if proc.returncode:
        raise ValueError(proc.stderr.strip())
    plan = json.loads(proc.stdout)
    if args.get("submit"):
        config = json.loads(spec.read_text())
        plan["submission"] = _tool_submit_phase({
            "work_dir": args["work_dir"], "script": "tm_pilot.slurm", "phase": "tm_pilot",
            "skill_dir": args.get("skill_dir") or str(_skill_path("opus-et-warp")),
            "species_conf": str(Path(config["species_conf"]).resolve()),
            "request_id": args.get("request_id") or hashlib.sha256(spec.read_bytes()).hexdigest(),
        }, sweep_spec=spec)
    return plan


def _submit_scientific_job(args, phase, script, options):
    submit = args.copy()
    label = submit["species"]
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", label):
        raise ValueError("Expected a species label such as ribo or fas")
    skill = Path(submit.get("skill_dir") or _skill_path("opus-et-warp")).resolve()
    if not submit.get("species_conf"):
        named = skill / f"species_{label}.conf"
        submit["species_conf"] = str(named if named.is_file() else skill / "species.conf")
    exports = {}
    for key, variable, minimum in options:
        if key in submit:
            value = submit.pop(key)
            if value < minimum:
                raise ValueError(f"{key} must be at least {minimum}")
            exports[variable] = value
    return _tool_submit_phase(dict(submit, phase=phase, script=script, extra_exports=exports))


def _tool_train(args):
    return _submit_scientific_job(args, "8b", "train_opuset.slurm",
                                  [("epochs", "NUM_EPOCHS_OVERRIDE", 1)])


def _tool_analyze(args):
    return _submit_scientific_job(args, "analysis", "analyze_opuset.slurm",
                                  [("epoch", "ANALYZE_EPOCH_OVERRIDE", 0),
                                   ("clusters", "ANALYZE_NUMK_OVERRIDE", 1)])


_SAFE_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _parse_sbatch_job_id(stdout: str) -> str:
    text = (stdout or "").strip()
    m = re.search(r"Submitted batch job\s+(\d+)", text)
    if m:
        return m.group(1)
    first = text.splitlines()[0].strip() if text else ""
    m = re.match(r"^(\d+)(?:;.*)?$", first)
    if m:
        return m.group(1)
    raise RuntimeError(f"Could not parse SLURM job ID from sbatch output: {text!r}")


def _check_submission_inputs(state, inputs, gates, species, joint):
    """Apply the same checks after validation and when reserving the request."""
    rs = _mod("run_state")
    if state.get("demo_replay"):
        raise ValueError("Replay mode prohibits submission")
    if rs.changed_inputs(inputs):
        raise ValueError("Submission inputs changed during validation")
    labels = state["project"].get("species", []) if joint else [species]
    for gate in gates:
        if not labels or any(not rs.gate_approved(state, gate, label) for label in labels):
            raise ValueError(f"Missing current approval for {gate}")
        for label in labels:
            reviewed = rs.latest_checkpoint(state, gate, label).get("reviewed_inputs", {})
            for kind, item in reviewed.items():
                # Joint M reads a single job config but every participant's
                # own reviewed config must still be current (checked above).
                if joint and kind == "species" and label != species:
                    continue
                if inputs.get(kind) != item:
                    raise ValueError(f"Job {kind} differs from the reviewed configuration for {gate}")


def _tool_submit_phase(args: dict[str, Any], *, sweep_spec=None) -> dict[str, Any]:
    rs = _mod("run_state")
    guard = _mod("guard_sbatch")
    work_dir = Path(args["work_dir"]).resolve()
    if not work_dir.is_dir():
        raise FileNotFoundError(f"work_dir does not exist: {work_dir}")

    phase = str(args["phase"])
    species = rs.normalize_species(args.get("species"))
    skill_dir = Path(args["skill_dir"]).resolve() if args.get("skill_dir") else _skill_path("opus-et-warp")
    supplied = Path(args["script"])
    canonical, name = guard.resolve_phase(phase, supplied.name)
    script_path = skill_dir / "scripts" / name
    if supplied != Path(name) and (work_dir / supplied).resolve() != script_path.resolve():
        raise ValueError("Script must match the configured skill_dir/scripts path")
    if not script_path.is_file():
        raise FileNotFoundError(f"SLURM script not found: {script_path}")

    conf = Path(args.get("species_conf") or (skill_dir / "species.conf"))
    if not conf.is_absolute():
        conf = work_dir / conf
    declared = guard._parse_single_conf_scalar(conf, "TM_LABEL") if conf.is_file() else None
    if phase not in rs.SHARED_PHASES and name != "warp_m_refine.slurm" and not declared:
        raise ValueError("Missing TM_LABEL in the species configuration")
    if species and declared != species:
        raise ValueError("species must match the TM_LABEL in the job species configuration")
    species = species or declared
    configured_dir = guard._parse_single_conf_scalar(skill_dir / "pipeline.conf", "WORK_DIR")
    if configured_dir and (work_dir / configured_dir).resolve() != work_dir:
        raise ValueError("Requested work_dir differs from the job pipeline.conf")
    exports = ["ALL", f"SKILL_DIR={skill_dir}"]
    species_conf = args.get("species_conf")
    if species_conf:
        species_conf = str(conf.resolve())
        exports.append(f"SPECIES_CONF={species_conf}")
    if species is not None:
        exports.append(f"TM_LABEL={species}")
    extra_exports = dict(args.get("extra_exports") or {})
    script_args = []
    if "TM_TUNE_SPEC" in extra_exports:
        raise ValueError("Use opus_tm_auto_tune to validate and submit a sweep")
    if canonical == "tm_pilot":
        if sweep_spec is not None:
            extra_exports.update(TM_TUNE_SPEC=str(sweep_spec), OPUS_ET_PYTHON=_sci_python(),
                                 OPUS_TM_TUNER=str(_skill_path("opus-et-analysis", "scripts", "tm_auto_tune.py")))
        else:
            tomo = args.get("tomo", "")
            if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", tomo) or tomo.endswith(".tomostar"):
                raise ValueError("Provide tomo as one tomostar basename without extension")
            script_args.append(tomo)
    elif "tomo" in args:
        raise ValueError("tomo applies only to tm_pilot")
    if canonical == "select_state":
        indices = str(extra_exports.get("SELECT_CLUSTERS", "")).split()
        if (not indices or any(not re.fullmatch(r"0|[1-9][0-9]*", k) for k in indices)
                or len(set(indices)) != len(indices)):
            raise ValueError("SELECT_CLUSTERS requires distinct space-separated nonnegative cluster indices")
        extra_exports["SELECT_CLUSTERS"] = " ".join(indices)
    for k, v in sorted(extra_exports.items()):
        if k in ("TM_LABEL", "SPECIES_CONF", "SKILL_DIR"):
            raise ValueError(f"Use the dedicated setting for {k}")
        if not isinstance(k, str) or not _SAFE_ENV_KEY_RE.match(k):
            raise ValueError(f"Invalid export variable name: {k!r}")
        if not isinstance(v, (str, int, float)) or "," in str(v):
            raise ValueError(f"Export value for {k} must be a scalar without commas")
        exports.append(f"{k}={v}")

    argv = ["sbatch", "--parsable"]
    if args.get("partition"):
        argv += ["--partition", str(args["partition"])]
    if args.get("gres"):
        argv += ["--gres", str(args["gres"])]
    argv += [f"--export={','.join(exports)}", str(script_path), *script_args]
    command_line = shlex.join(argv)

    joint = script_path.name == "warp_m_refine.slurm"
    tracked_phase = phase if "members" in guard.PHASES[phase] else canonical
    key = "M" if joint else rs.phase_key(tracked_phase, species)
    inputs = rs.fingerprint(pipeline=skill_dir / "pipeline.conf", script=script_path,
                            species=conf if phase not in rs.SHARED_PHASES and conf.is_file() else None)
    # Keep the request identity stable when contents change so that a
    # retry cannot silently turn into another GPU submission.
    signature = json.dumps([key, argv], separators=(",", ":"))
    request = args.get("request_id") or hashlib.sha256(signature.encode()).hexdigest()
    prior = (rs.load_state(work_dir).get("submissions", {}).get(request)
             if rs.state_path(work_dir).exists() else None)
    if prior and prior["signature"] != signature:
        raise ValueError("request_id already used for a different submission")
    if prior and prior.get("inputs") != inputs:
        raise ValueError("Submission inputs changed or lack provenance. Reconcile the old job before a new request_id.")
    if not prior or args.get("dry_run"):
        # 1. Always enforce guard_sbatch (demo_replay, ChimeraX local-only, human gates).
        guard_res = guard.evaluate_hook({
            "hookEventName": "PreToolUse",
            "cwd": str(work_dir),
            "workspacePaths": [str(work_dir)],
            "toolCall": {
                "id": "mcp_submit_phase",
                "name": "run_command",
                "args": {"CommandLine": command_line},
            },
        })
        if guard_res.get("decision") != "allow":
            raise RuntimeError(
                f"sbatch blocked ({guard_res.get('decision')}): {guard_res.get('reason', 'guard rejected submission')}"
            )

        # Validate the exact configuration used by the job, including dry runs.
        val_args: dict[str, Any] = {
            "phase": canonical,
            "work_dir": str(work_dir),
            "assume_env": True,
        }
        if species_conf:
            val_args["species_conf"] = str(species_conf)
        val_args["pipeline_conf"] = str(skill_dir / "pipeline.conf")
        if args.get("pipeline_conf") and Path(args["pipeline_conf"]).resolve() != skill_dir / "pipeline.conf":
            raise ValueError("Validate the same pipeline.conf that the submitted script will source")
        if not species_conf and conf.is_file():
            val_args["species_conf"] = str(conf)
        if canonical in {"3c", "3.5", "5c"}:
            val_args["before_submit"] = True
        if canonical in _VALIDATION_EXPORTS:
            val_args["_phase_exports"] = extra_exports
        validation = _tool_validate_phase(val_args)
        if validation["returncode"] != 0:
            checks = (validation.get("report") or {}).get("checks") if isinstance(validation.get("report"), dict) else []
            failures = [c.get("message", "") for c in (checks or []) if c.get("status") == "fail"]
            detail = "; ".join(failures[:5]) or validation.get("stderr") or f"validate.sh exited {validation['returncode']}"
            raise RuntimeError(f"Phase {phase} validation failed: {detail}")

        state = rs.load_state(work_dir)
        rs._check_project(state, work_dir)
        _check_submission_inputs(state, inputs, guard.SCRIPT_REQUIRED_GATES[name], species, joint)

    if args.get("dry_run", False):
        return {
            "dry_run": True,
            "phase": key,
            "species": species,
            "argv": argv,
            "command_line": command_line,
            "inputs": inputs,
            "guard": guard_res,
            "validation": validation,
        }

    # The durable request precedes the external side effect. A retry only
    # reconciles an existing intent, even when the scheduler reply was lost.
    with rs.edit_state(work_dir) as state:
        submissions = state.setdefault("submissions", {})
        fresh = request not in submissions
        if fresh:
            _check_submission_inputs(state, inputs, guard.SCRIPT_REQUIRED_GATES[name], species, joint)
        if fresh and joint:
            running = state["phases"].get(key, {}).get("status") == "running"
            pending = any(entry.get("joint") and not entry.get("job_id") for entry in submissions.values())
            if running or pending:
                raise ValueError("A joint M refinement is running or awaiting scheduler confirmation")
        intent = submissions.setdefault(request, {"signature": signature, "token": uuid.uuid4().hex,
                                                 "inputs": inputs, "phase": key, "host": HOST})
        if intent.get("inputs") != inputs:
            raise ValueError("Submission inputs changed. Reconcile the original request.")
        if signature != intent["signature"]:
            raise ValueError("request_id already used for a different submission")
        token = intent["token"]
        job_id = intent.get("job_id")
        if joint:
            intent["joint"] = True
        participants = intent.setdefault("participants", sorted(state["project"].get("species", []))) if joint else []
    argv[2:2] = [f"--comment=opus-{token}", f"--output=logs/opus_{token}_%j.out",
                 f"--error=logs/opus_{token}_%j.err"]
    if not fresh and not job_id:
        query = _run_cmd(["squeue", "--noheader", "-o", "%i|%k"], cwd=work_dir, timeout=30)
        found = {jid for line in query.stdout.splitlines() for jid, sep, comment in [line.partition("|")]
                 if sep and comment.strip() == "opus-" + token and jid.isdigit()} if not query.returncode else set()
        for log in (work_dir / "logs").glob(f"opus_{token}_*.*"):
            match = re.fullmatch(rf"opus_{token}_(\d+)\.(?:err|out)", log.name)
            if match:
                found.add(match[1])
        if len(found) != 1:
            raise RuntimeError(f"Unconfirmed submission {request} (opus-{token}); inspect scheduler/logs before retrying")
        job_id = found.pop()
    # 3. Ensure logs/ exists and submit.
    (work_dir / "logs").mkdir(parents=True, exist_ok=True)
    if fresh:
        # With --export=ALL, inherited values can supersede explicit exports.
        job_env = dict(os.environ)
        job_env.update(item.split("=", 1) for item in exports[1:])
        if not species_conf:
            job_env.pop("SPECIES_CONF", None)
        proc = _run_cmd(argv, cwd=work_dir, env=job_env, timeout=60)
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.strip() or proc.stdout.strip() or f"sbatch exited {proc.returncode}")
        job_id = _parse_sbatch_job_id(proc.stdout)

    # 4. Atomically record job_id in .opus_run_state.json.
    with rs.edit_state(work_dir) as state:
        if not state["submissions"][request].get("job_id"):
            state["submissions"][request]["job_id"] = job_id
            existing = state["phases"].get(key) or {}
            prior_ids = rs.phase_job_ids(existing) if existing.get("status") == "running" else []
            job_ids = prior_ids + ([job_id] if job_id not in prior_ids else [])
            rs.set_phase(
                state,
                key if joint else tracked_phase,
                "running",
                species=None if joint else species,
                job_ids=job_ids,
                script=script_path.name, inputs=inputs, request_id=request,
                **({"participants": participants} if joint else {}),
            )

    out: dict[str, Any] = {
        "job_id": job_id,
        "phase": key,
        "script": script_path.name,
        "argv": argv,
        "state_path": str(rs.state_path(work_dir)),
    }
    if species is not None:
        out["species"] = species
    return out


def _parse_squeue_rows(stdout: str) -> tuple[set[str], list[dict[str, str]]]:
    rs = _mod("run_state")
    jobs: list[dict[str, str]] = []
    id_lines: list[str] = []
    for raw in (stdout or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        parts = line.split("|")
        jid = parts[0].strip()
        if not jid:
            continue
        id_lines.append(jid)
        jobs.append({
            "job_id": jid,
            "base_id": jid.split("_", 1)[0],
            "state": parts[1].strip() if len(parts) > 1 else "",
            "name": parts[2].strip() if len(parts) > 2 else "",
            "elapsed": parts[3].strip() if len(parts) > 3 else "",
        })
    return rs.parse_squeue_ids("\n".join(id_lines)), jobs


def _tool_poll_jobs(args: dict[str, Any]) -> dict[str, Any]:
    rs = _mod("run_state")
    diag = _mod("diagnose_log")
    work_dir = Path(args["work_dir"]).resolve()
    species_filter = rs.normalize_species(args.get("species"))
    diagnose_finished = bool(args.get("diagnose_finished", True))

    def in_scope(entry):
        return (species_filter is None or entry.get("species") == species_filter
                or species_filter in entry.get("participants", []))

    snapshot = rs.load_state(work_dir)["phases"] if rs.state_path(work_dir).exists() else {}
    try:
        proc = _run_cmd(["squeue", "--noheader", "-o", "%i|%T|%j|%M"], cwd=work_dir, timeout=30)
        query_succeeded = proc.returncode == 0
        stderr = (proc.stderr or "").strip()
        stdout = proc.stdout or ""
    except (OSError, subprocess.SubprocessError) as exc:
        query_succeeded = False
        stderr = str(exc)
        stdout = ""

    if not query_succeeded:
        state = rs.load_state(work_dir)
        running_phases = {
            k: v for k, v in (state.get("phases") or {}).items()
            if isinstance(v, dict) and v.get("status") == "running"
            and in_scope(v)
        }
        return {
            "query_succeeded": False,
            "error": stderr or "squeue query failed",
            "active_jobs": [],
            "running_phases": running_phases,
            "newly_verifying": [],
            "diagnostics": {},
            "state_path": str(rs.state_path(work_dir)),
        }

    active_ids, active_jobs = _parse_squeue_rows(stdout)
    newly_verifying: list[str] = []
    with rs.edit_state(work_dir) as state:
        before_running = {
            k for k, v in (state.get("phases") or {}).items()
            if isinstance(v, dict) and v.get("status") == "running"
        }
        observed = {k: state["phases"][k] for k in before_running
                    if snapshot.get(k) == state["phases"][k]
                    and in_scope(state["phases"][k])}
        rs.reconcile_jobs({"phases": observed}, active_ids, query_succeeded=True)
        for key in sorted(before_running):
            entry = (state.get("phases") or {}).get(key) or {}
            if entry.get("status") == "verifying":
                newly_verifying.append(key)

    phases = state.get("phases") or {}
    if species_filter is not None:
        newly_verifying = [
            k for k in newly_verifying
            if in_scope(phases.get(k) or {})
        ]
    running_phases = {
        k: v for k, v in phases.items()
        if isinstance(v, dict) and v.get("status") == "running"
        and in_scope(v)
    }

    diagnostics: dict[str, list[dict[str, Any]]] = {}
    if diagnose_finished:
        inspect_keys = list(newly_verifying) + [
            k for k, v in phases.items()
            if isinstance(v, dict) and v.get("status") == "failed" and k not in newly_verifying
            and in_scope(v)
        ]
        for key in inspect_keys:
            entry = phases.get(key) or {}
            per_job = []
            for jid in rs.phase_job_ids(entry):
                report = diag.diagnose_job(work_dir=work_dir, job_id=jid)
                if report["files_inspected"] or report["status"] != "clean":
                    per_job.append(report)
            if per_job:
                diagnostics[key] = per_job

    return {
        "query_succeeded": True,
        "active_jobs": active_jobs,
        "running_phases": running_phases,
        "newly_verifying": newly_verifying,
        "diagnostics": diagnostics,
        "state_path": str(rs.state_path(work_dir)),
    }


# ---------------------------------------------------------------------------
# Tool registry (MCP schemas + dispatch)
# ---------------------------------------------------------------------------

GATE_ENUM = ["setup", "alignment_qc", "tm_params", "picks_qc", "state_selection", "refine"]

def _scientific_job_schema(options):
    return {"type": "object", "required": ["work_dir", "species"], "additionalProperties": False,
            "properties": {
                "work_dir": {"type": "string", "description": "Absolute cluster project directory."},
                "species": {"type": "string", "description": "TM_LABEL in the job configuration."},
                "skill_dir": {"type": "string", "description": "Configured opus-et-warp directory."},
                "species_conf": {"type": "string", "description": "Override species_<label>.conf or species.conf."},
                "partition": {"type": "string", "description": "Optional SLURM partition."},
                "gres": {"type": "string", "description": "Optional SLURM resource override."},
                "dry_run": {"type": "boolean", "description": "Validate and preview without submitting."},
                "request_id": {"type": "string", "description": "Reuse on retry. Change for an intentional repeat."},
                **options,
            }}


TOOLS: list[dict[str, Any]] = [
    {
        "name": "opus_preflight",
        "description": "Probe the local/cluster environment for WARP fork, conda envs, cryo-ET tools, and SLURM partitions, optionally persisting results to .opus_run_state.json.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "warp_dir": {"type": "string", "description": "Path to WARP binary directory (alncat fork)."},
                "warp_env": {"type": "string", "description": "WARP conda environment name."},
                "opuset_env": {"type": "string", "description": "OPUS-ET conda environment name."},
                "pytom_env": {"type": "string", "description": "PyTOM conda environment name."},
                "work_dir": {"type": "string", "description": "Optional run directory to persist preflight results."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "opus_next_action",
        "description": "Read-only recommendation for a proposed phase from recorded jobs, approvals and input freshness. Never authorizes submission.",
        "inputSchema": {"type": "object", "properties": {
            "work_dir": {"type": "string"}, "phase": {"type": "string"},
            "species": {"type": "string"}, "script": {"type": "string", "description": "Required basename for grouped phases."}},
            "required": ["work_dir", "phase"], "additionalProperties": False},
    },
    {
        "name": "opus_get_run_state",
        "description": "Read .opus_run_state.json and summarize gate approvals (Gates 0-4 + tm_params), optionally scoped to one species.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "work_dir": {"type": "string", "description": "Run directory containing .opus_run_state.json."},
                "create_if_missing": {"type": "boolean", "default": False},
                "species": {"type": "string", "description": "Optional species label (e.g. 'ribo', 'fas') for species-scoped gate approvals."},
            },
            "required": ["work_dir"],
            "additionalProperties": False,
        },
    },
    {
        "name": "opus_open_checkpoint",
        "description": "Park the next pipeline phase at a human gate checkpoint without recording approval.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "work_dir": {"type": "string"},
                "skill_dir": {"type": "string", "description": "WARP directory containing the pipeline.conf under review."},
                "species_conf": {"type": "string", "description": "Species configuration under review."},
                "gate": {"type": "string", "enum": GATE_ENUM},
                "next_phase": {"type": "string", "description": "Phase id parked at this gate (e.g. '1', '6', '7', '8c', 'M')."},
                "species": {"type": "string", "description": "Optional species label for species-scoped gates (tm_params, picks_qc, state_selection, refine)."},
            },
            "required": ["work_dir", "gate", "next_phase"],
            "additionalProperties": False,
        },
    },
    {
        "name": "opus_record_checkpoint",
        "description": "Record an explicit human decision ('approved', 'rejected', or 'pending') for a scientific gate in .opus_run_state.json.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "work_dir": {"type": "string"},
                "skill_dir": {"type": "string", "description": "WARP directory containing the pipeline.conf under review."},
                "species_conf": {"type": "string", "description": "Species configuration under review."},
                "gate": {"type": "string", "enum": GATE_ENUM},
                "decision": {"type": "string", "enum": ["approved", "rejected", "pending"]},
                "next_phase": {"type": "string", "description": "Optional next phase id to move to 'ready' (approved) or 'checkpoint'."},
                "species": {"type": "string", "description": "Optional species label for species-scoped gates (tm_params, picks_qc, state_selection, refine)."},
                "evidence": {"type": "object", "description": "Optional key-value metadata to attach to the checkpoint record."},
            },
            "required": ["work_dir", "gate", "decision"],
            "additionalProperties": False,
        },
    },
    {
        "name": "opus_exclude_tomostar",
        "description": "Idempotently add a tilt series name to excluded_tomostar in .opus_run_state.json.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "work_dir": {"type": "string"},
                "species": {"type": "string", "description": "Limit this exclusion to this species at export."},
                "ts_name": {"type": "string", "description": "Tilt-series identifier to exclude (e.g. 'TS_026.tomostar')."},
            },
            "required": ["work_dir", "ts_name"],
            "additionalProperties": False,
        },
    },
    {
        "name": "opus_validate_phase",
        "description": "Run opus-et-warp/validate.sh --json and return structured validation checks plus per-phase completion.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "phase": {"type": "string", "description": "Phase id (e.g. '1', '3.5', '6', '8b', 'M')."},
                "species_conf": {"type": "string", "description": "Path to species.conf override."},
                "pipeline_conf": {"type": "string", "description": "Path to pipeline.conf override."},
                "work_dir": {"type": "string", "description": "Working directory in which to run validate.sh."},
                "assume_env": {"type": "boolean", "default": False},
                "before_submit": {"type": "boolean", "description": "Check producer inputs before phases 3c, 3.5 or 5c generate outputs."},
                "dry_run": {"type": "boolean", "default": False},
                "config_only": {"type": "boolean", "default": False},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "opus_extract_config",
        "description": "Extract training_Apix, downfrac, original_Apix, lattice_D, effective_box_size, and dataset paths from an OPUS-ET config.pkl.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "config_path": {"type": "string", "description": "Path to a trusted OPUS-ET config.pkl."},
            },
            "required": ["config_path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "opus_check_geometry",
        "description": "Read the recorded Phase 5c per-series geometry metrics and preview paths. Use submit to run QC.",
        "inputSchema": {"type": "object", "properties": {
            "work_dir": {"type": "string", "description": "Cluster project directory."},
            "action": {"type": "string", "enum": ["read", "submit"], "default": "read"},
            "skill_dir": {"type": "string", "description": "Configured WARP skill directory for submission."},
            "request_id": {"type": "string", "description": "Submission ID. Use a fresh ID for intentional recomputation."},
        }, "required": ["work_dir"], "additionalProperties": False},
    },
    {
        "name": "opus_evaluate_picks",
        "description": "Score an existing candidate STAR against trusted reference picks at a physical match radius.",
        "inputSchema": {"type": "object", "properties": {
            "work_dir": {"type": "string", "description": "Working directory for relative STAR paths."},
            "candidate": {"type": "string"}, "reference": {"type": "string"},
            "radius_A": {"type": "number", "description": "Positive match radius in angstroms."},
            "tomo": {"type": "string", "description": "Optional tomogram name."},
            "coords_angpix": {"type": "number", "description": "Candidate angstroms/pixel if missing from STAR."},
            "ref_angpix": {"type": "number", "description": "Reference angstroms/pixel if missing from STAR."},
            "score_col": {"type": "string", "description": "Candidate STAR score column override."},
        }, "required": ["candidate", "reference", "radius_A"], "additionalProperties": False},
    },
    {
        "name": "opus_compute_fsc",
        "description": "Compute masked half-map FSC with phase-randomization correction by default. Shared-model Phase 8c halves give diagnostic FSC. Gold-standard resolution requires independent refinement.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "half1": {"type": "string", "description": "Path to half-map 1 MRC."},
                "half2": {"type": "string", "description": "Path to half-map 2 MRC."},
                "apix": {"type": "number", "description": "Pixel size in Angstroms."},
                "out_prefix": {"type": "string", "description": "Output prefix (writes <prefix>_fsc.tsv and <prefix>_fsc.png)."},
                "mask": {"type": "string", "description": "Optional molecule mask MRC (auto-derived if omitted)."},
                "phase_randomize": {"type": "boolean", "default": True},
                "rand_res": {"type": "number", "description": "Optional phase-randomization cutoff in Angstroms."},
                "seed": {"type": "integer", "default": 0},
            },
            "required": ["half1", "half2", "apix", "out_prefix"],
            "additionalProperties": False,
        },
    },
    {
        "name": "opus_gen_gallery_cxc",
        "description": "Emit a fair-colored, tiled ChimeraX .cxc script for a Gate-3 k-means state gallery (lighting soft after tile).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "maps_dir": {"type": "string"},
                "out": {"type": "string", "description": "Output .cxc file path."},
                "pattern": {"type": "string", "default": "*.mrc"},
                "percentile": {"type": "number", "description": "Per-map voxel percentile contour (e.g. 98)."},
                "level": {"type": "number", "description": "Common absolute contour level."},
                "columns": {"type": "integer", "default": 5},
                "still": {"type": "string"},
                "movie": {"type": "string"},
            },
            "required": ["maps_dir", "out"],
            "additionalProperties": False,
        },
    },
    {
        "name": "opus_gen_artiax_scene",
        "description": "Generate per-state RELION STAR files and a local ChimeraX/ArtiaX .cxc in-cell scene placing a refined map at every particle pose.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "star": {"type": "string"},
                "tomogram": {"type": "string"},
                "map_path": {"type": "string"},
                "coords_angpix": {"type": "number"},
                "out_cxc": {"type": "string"},
                "tomo_angpix": {"type": "number"},
                "origin_angpix": {"type": "number"},
                "stars_dir": {"type": "string"},
                "labels": {"type": "string", "description": "Optional OPUS-ET labels.pkl (attached before tomo_name filter)."},
                "tomo_name": {"type": "string"},
                "contour_level": {"type": "number"},
                "contour_sd": {"type": "number"},
                "bg_color": {"type": "string"},
                "tilt_x": {"type": "number"},
                "silhouettes": {"type": "boolean"},
                "shadows": {"type": "boolean"},
                "still_out": {"type": "string"},
                "movie_out": {"type": "string"},
                "movie_rock": {"type": "integer"},
                "movie_step": {"type": "integer"},
            },
            "required": ["star", "tomogram", "map_path", "coords_angpix", "out_cxc"],
            "additionalProperties": False,
        },
    },
    {
        "name": "opus_check_sbatch",
        "description": "Pre-check a proposed SLURM sbatch command against the OPUS-ET safety guard (demo_replay, ChimeraX local-only rule, and human gate approvals).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "command_line": {"type": "string", "description": "Shell command line to inspect."},
                "work_dir": {"type": "string", "description": "Directory containing .opus_run_state.json."},
            },
            "required": ["command_line"],
            "additionalProperties": False,
        },
    },
    {
        "name": "opus_diagnose_job",
        "description": "Deterministically diagnose SLURM job .err (HEAD + TAIL) and .out logs against the OPUS-ET failure catalog.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "work_dir": {"type": "string", "description": "Run directory containing logs/."},
                "job_id": {"type": "string", "description": "SLURM job ID to locate logs/*_<job_id>.{err,out}."},
                "err_path": {"type": "string", "description": "Optional explicit .err log path."},
                "out_path": {"type": "string", "description": "Optional explicit .out log path."},
                "log_text": {"type": "string", "description": "Optional inline log snippet to diagnose."},
                "head_lines": {"type": "integer", "default": 80},
                "tail_lines": {"type": "integer", "default": 120},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "opus_train",
        "description": "Submit species-specific OPUS-ET heterogeneity training and return its SLURM job ID.",
        "inputSchema": _scientific_job_schema({
            "epochs": {"type": "integer", "minimum": 1, "description": "Override NUM_EPOCHS."},
        }),
    },
    {
        "name": "opus_analyze",
        "description": "Submit latent-space analysis and cluster-map generation from a trained OPUS-ET checkpoint.",
        "inputSchema": _scientific_job_schema({
            "epoch": {"type": "integer", "minimum": 0, "description": "Zero-based epoch. Script default is latest."},
            "clusters": {"type": "integer", "minimum": 1, "description": "Number of k-means clusters."},
        }),
    },
    {
        "name": "opus_submit_phase",
        "description": "Enforce guard_sbatch + validate.sh, submit a pipeline SLURM script with sbatch, and atomically record its job_id in .opus_run_state.json.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "work_dir": {"type": "string", "description": "Project directory containing .opus_run_state.json."},
                "phase": {"type": "string", "description": "Manifest phase, including tm_pilot, select_state and Ma through Me."},
                "script": {"type": "string", "description": "SLURM script basename (e.g. 'warp_ts_ctf.slurm') or path."},
                "skill_dir": {"type": "string", "description": "Optional absolute opus-et-warp directory (defaults to plugin skill)."},
                "species": {"type": "string", "description": "Optional species label (e.g. 'ribo', 'fas') for multi-species tracking."},
                "species_conf": {"type": "string", "description": "Optional path to species_<label>.conf passed via SPECIES_CONF."},
                "pipeline_conf": {"type": "string", "description": "Optional path to pipeline.conf for pre-submit validation."},
                "partition": {"type": "string", "description": "Optional SLURM --partition override."},
                "gres": {"type": "string", "description": "Optional SLURM --gres override (e.g. 'gpu:4')."},
                "tomo": {"type": "string", "description": "Required for tm_pilot. Active tomostar basename without extension."},
                "extra_exports": {"type": "object", "description": "For select_state supply SELECT_CLUSTERS as approved space-separated indices. For 8c pin ANALYZE_EPOCH and optionally set M_SELECTION_STAR, M_RECON_DIR, M_AUTO_FRAME or M_FRAME_JSON. For Mb use M_VERIFY_ONLY=1 to verify a pending import. Set literal SYM and DIAMETER in species.conf."},
                "request_id": {"type": "string", "description": "Stable logical submission ID. Reuse on retry; use a new ID for an intentional new run."},
                "dry_run": {"type": "boolean", "default": False},
            },
            "required": ["work_dir", "phase", "script"],
            "additionalProperties": False,
        },
    },
    {
        "name": "opus_tm_auto_tune",
        "description": "Plan a single-tomogram parameter sweep, or explicitly submit it to SLURM.",
        "inputSchema": {"type": "object", "properties": {
            "work_dir": {"type": "string"}, "spec": {"type": "string"}, "skill_dir": {"type": "string"},
            "submit": {"type": "boolean", "default": False}, "request_id": {"type": "string"}},
            "required": ["work_dir", "spec"], "additionalProperties": False}
    },
    {
        "name": "opus_poll_jobs",
        "description": "Query squeue, reconcile finished running phases to 'verifying' in .opus_run_state.json, and automatically diagnose logs of finished/failed jobs.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "work_dir": {"type": "string", "description": "Project directory containing .opus_run_state.json."},
                "species": {"type": "string", "description": "Optional species label filter for reported phases."},
                "diagnose_finished": {"type": "boolean", "default": True},
            },
            "required": ["work_dir"],
            "additionalProperties": False,
        },
    },
]

HANDLERS = {
    "opus_preflight": _tool_preflight,
    "opus_get_run_state": _tool_get_run_state,
    "opus_next_action": _tool_next_action,
    "opus_open_checkpoint": _tool_open_checkpoint,
    "opus_record_checkpoint": _tool_record_checkpoint,
    "opus_exclude_tomostar": _tool_exclude_tomostar,
    "opus_validate_phase": _tool_validate_phase,
    "opus_check_geometry": _tool_check_geometry,
    "opus_evaluate_picks": _tool_evaluate_picks,
    "opus_extract_config": _tool_extract_config,
    "opus_compute_fsc": _tool_compute_fsc,
    "opus_gen_gallery_cxc": _tool_gen_gallery_cxc,
    "opus_gen_artiax_scene": _tool_gen_artiax_scene,
    "opus_check_sbatch": _tool_check_sbatch,
    "opus_diagnose_job": _tool_diagnose_job,
    "opus_train": _tool_train,
    "opus_analyze": _tool_analyze,
    "opus_submit_phase": _tool_submit_phase,
    "opus_poll_jobs": _tool_poll_jobs,
    "opus_tm_auto_tune": _tool_tm_auto_tune,
}


# ---------------------------------------------------------------------------
# JSON-RPC 2.0 / MCP dispatcher
# ---------------------------------------------------------------------------

CLUSTER_TOOLS = {"opus_check_sbatch", "opus_next_action", "opus_preflight", "opus_get_run_state", "opus_open_checkpoint",
                 "opus_record_checkpoint", "opus_exclude_tomostar", "opus_validate_phase",
                 "opus_diagnose_job", "opus_submit_phase", "opus_poll_jobs", "opus_tm_auto_tune",
                 "opus_train", "opus_analyze", "opus_check_geometry"}
DESKTOP_TOOLS = {"opus_gen_gallery_cxc", "opus_gen_artiax_scene"}
for tool in TOOLS:
    tool["inputSchema"]["properties"]["expected_host"] = {
        "type": "string", "description": "Optional exact execution hostname from the server handshake."}

INPUT_SCHEMAS = {tool["name"]: tool["inputSchema"] for tool in TOOLS}
JSON_TYPES = {"string": (str,), "object": (dict,), "boolean": (bool,),
              "number": (float, int), "integer": (int,)}


def _validated_arguments(schema, arguments):
    """Validate the flat input schemas published by tools/list before dispatch."""
    if not isinstance(arguments, dict):
        raise ValueError("arguments must be an object")
    properties = schema["properties"]
    missing = set(schema.get("required", ())) - arguments.keys()
    if missing:
        raise ValueError("missing required arguments: " + ", ".join(sorted(missing)))
    extra = arguments.keys() - properties.keys()
    if extra and not schema.get("additionalProperties", True):
        raise ValueError("unexpected arguments: " + ", ".join(sorted(extra)))

    validated = arguments.copy()
    for key, value in arguments.items():
        rule = properties[key]
        kind = rule["type"]
        # JSON Schema treats an integral JSON number such as 2.0 as an integer.
        if kind == "integer" and isinstance(value, float) and value.is_integer():
            validated[key] = value = int(value)
        if type(value) not in JSON_TYPES[kind]:
            raise ValueError(f"{key} must be a JSON {kind}")
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError(f"{key} must be finite")
        if "enum" in rule and value not in rule["enum"]:
            raise ValueError(f"{key} must be one of {rule['enum']}")
    return validated


def _error_response(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def _tool_result(req_id, data, *, error=False):
    payload = dict(data, execution_host=HOST)
    return {"jsonrpc": "2.0", "id": req_id, "result": {
        "content": [{"type": "text", "text": json.dumps(payload, indent=2)}], "isError": error}}


class Session:
    def __init__(self, role="all"):
        self.role = role
        excluded = {"all": set(), "desktop": CLUSTER_TOOLS, "cluster": DESKTOP_TOOLS}[role]
        self.tools = {tool["name"]: tool for tool in TOOLS if tool["name"] not in excluded}
        self.version = None
        self.ready = False
        self.can_elicit = False
        self.pending = {}

    def handle(self, msg):
        if isinstance(msg, list):
            if not msg or self.version != "2025-03-26" or not self.ready:
                return _error_response(None, -32600, "Batch unavailable before initialization or for this revision")
            replies = [self._message(item) for item in msg]
            return [r for r in replies if r is not None] or None
        return self._message(msg)

    def _message(self, msg):
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
            return _error_response(None, -32600, "Expected JSON-RPC 2.0 object")
        req_id = msg.get("id")
        if "id" in msg and type(req_id) not in (int, str):
            return _error_response(None, -32600, "Invalid request id")
        if "method" not in msg and ("result" in msg or "error" in msg):
            return self._confirmation_response(req_id, msg)
        method = msg.get("method")
        if not isinstance(method, str):
            return _error_response(req_id, -32600, "Expected method name")
        params = msg.get("params", {})
        if req_id is None:
            if method == "notifications/initialized" and self.version is not None:
                self.ready = True
            if method == "notifications/cancelled" and isinstance(params, dict):
                self.pending = {k: v for k, v in self.pending.items() if v[0] != params.get("requestId")}
            return None
        if not isinstance(params, dict):
            return _error_response(req_id, -32602, "Expected object params")
        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}
        if method == "initialize":
            if self.version is not None:
                return _error_response(req_id, -32600, "Session already initialized")
            version = params.get("protocolVersion")
            caps = params.get("capabilities")
            if not isinstance(version, str) or not isinstance(caps, dict) or not isinstance(params.get("clientInfo"), dict):
                return _error_response(req_id, -32602, "Expected protocolVersion, capabilities and clientInfo")
            self.version = version if version in SUPPORTED_PROTOCOL_VERSIONS else SUPPORTED_PROTOCOL_VERSIONS[0]
            elicitation = caps.get("elicitation")
            self.can_elicit = (self.version == "2025-06-18" and isinstance(elicitation, dict)
                               and (not elicitation or "form" in elicitation))
            return {"jsonrpc": "2.0", "id": req_id, "result": {
                "protocolVersion": self.version, "capabilities": {"tools": {}}, "serverInfo": SERVER_INFO,
                "instructions": f"Execution host {HOST}, role {self.role}. Paths and tools run on this host."}}
        if not self.ready:
            return _error_response(req_id, -32600, "Complete the MCP initialization handshake first")
        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": list(self.tools.values())}}
        if method != "tools/call":
            return _error_response(req_id, -32601, f"Unknown method {method}")
        name = params.get("name")
        if not isinstance(name, str) or name not in self.tools:
            return _error_response(req_id, -32602, f"Unknown tool on {HOST} ({self.role}): {name}")
        try:
            args = _validated_arguments(INPUT_SCHEMAS[name], params.get("arguments", {}))
        except ValueError as exc:
            return _error_response(req_id, -32602, str(exc))
        try:
            expected = args.pop("expected_host", HOST)
            if expected != HOST:
                raise ValueError(f"Requested host {expected}, executing on {HOST}")
            if name == "opus_record_checkpoint" and args["decision"] != "pending":
                return self._ask_scientist(req_id, args)
            return _tool_result(req_id, HANDLERS[name](args))
        except Exception as exc:
            return _tool_result(req_id, {"error": str(exc)}, error=True)

    def _ask_scientist(self, req_id, args):
        rs = _mod("run_state")
        work_dir = Path(args["work_dir"]).resolve()
        state = rs.load_state(work_dir) if rs.state_path(work_dir).exists() else rs.new_state(work_dir)
        rs._check_project(state, work_dir)
        species = None if args["gate"] in rs.SHARED_GATES else rs.normalize_species(args.get("species"))
        if not self.can_elicit:
            sp_flag = f" --species {species}" if species else ""
            raise ValueError("This client cannot request human confirmation. Open the checkpoint and "
                             f"have the scientist run run_state.py confirm WORK_DIR GATE{sp_flag} in a terminal.")
        latest = rs.latest_checkpoint(state, args["gate"], species)
        args = dict(args, evidence=_evidence(args))
        reviewed = _review_inputs(state, args, species)
        if latest.get("decision") == "pending":
            if "reviewed_inputs" in latest:
                previous = latest["reviewed_inputs"]
                if rs.changed_inputs(previous) or ((args.get("skill_dir") or args.get("species_conf")) and previous != reviewed):
                    raise ValueError("Configuration changed. Reopen the checkpoint for review.")
                reviewed = previous
            if "next_phase" not in args and "phase" in latest:
                args["next_phase"] = latest["phase"]
            prior_evidence = {k: v for k, v in latest.items()
                              if k not in ("gate", "decision", "phase", "species", "confirmation", "reviewed_inputs")}
            args["evidence"] = dict(prior_evidence, **args.get("evidence", {}))
        args["reviewed_inputs"] = reviewed
        key = "gate-" + uuid.uuid4().hex
        self.pending[key] = (req_id, args, rs.gate_generation(state, args["gate"], species))
        detail = {k: args[k] for k in ("gate", "species", "decision", "next_phase", "evidence", "reviewed_inputs") if k in args}
        return {"jsonrpc": "2.0", "id": key, "method": "elicitation/create", "params": {
            "message": f"Record this scientific decision on {HOST} for {work_dir}?\n" + json.dumps(detail, indent=2),
            "requestedSchema": {"type": "object", "properties": {
                "reviewer": {"type": "string", "title": "Your name or initials", "minLength": 1}},
                "required": ["reviewer"]}}}

    def _confirmation_response(self, key, msg):
        pending = self.pending.pop(key, None)
        if pending is None:
            return None
        req_id, args, generation = pending
        try:
            result = msg.get("result")
            if "error" in msg or not isinstance(result, dict) or result.get("action") != "accept":
                raise ValueError("Checkpoint decision was not confirmed")
            content = result.get("content")
            reviewer = content.get("reviewer") if isinstance(content, dict) else None
            if not isinstance(reviewer, str) or not reviewer.strip():
                raise ValueError("Missing reviewer in confirmation")
            rs = _mod("run_state")
            species = None if args["gate"] in rs.SHARED_GATES else rs.normalize_species(args.get("species"))
            state = rs.confirm_gate(
                args["work_dir"], args["gate"], args["decision"], args.get("next_phase"),
                dict(args["evidence"], reviewed_inputs=args["reviewed_inputs"]), generation, reviewer.strip(), "mcp_elicitation",
                species=species)
            return _tool_result(req_id, _checkpoint_result(args, state))
        except Exception as exc:
            return _tool_result(req_id, {"error": str(exc)}, error=True)


def serve_stdio(stdin=None, stdout=None, *, role="all") -> int:
    in_stream = stdin if stdin is not None else sys.stdin
    out_stream = stdout if stdout is not None else sys.stdout
    session = Session(role)
    for line in in_stream:
        if not line.strip():
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError as exc:
            response = _error_response(None, -32700, f"parse error: {exc}")
        else:
            response = session.handle(message)
        if response is not None:
            out_stream.write(json.dumps(response) + "\n")
            out_stream.flush()
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--role", choices=("all", "desktop", "cluster"), default="all")
    raise SystemExit(serve_stdio(role=parser.parse_args().role))
