#!/usr/bin/env python3
"""Persistent run-state for the opus-et-conductor.

A single JSON file at ``$WORK_DIR/.opus_run_state.json`` is the source of truth
for pipeline progress. It is designed to survive Claude Code session restarts:
phase status can be re-derived from disk (Task 4) and live jobs reconciled
against squeue.
"""
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path

SCHEMA_VERSION = 1
STATE_FILENAME = ".opus_run_state.json"

GATES = [
    ('setup', 'Gate 0 - setup'),
    ('alignment_qc', 'Gate 1 - alignment QC'),
    ('tm_params', 'TM parameter selection'),
    ('picks_qc', 'Gate 2 - picks QC'),
    ('state_selection', 'Gate 3 - state selection'),
    ('refine', 'Gate 4 - resolution sign-off'),
]

SHARED_GATES = frozenset({'setup', 'alignment_qc'})
SPECIES_GATES = frozenset({'tm_params', 'picks_qc', 'state_selection', 'refine'})
SHARED_PHASES = frozenset({'1', '2', '3', '3a', '3b', '3c', '3.5', '4', '5', '5a', '5b', '5c'})


def normalize_species(species):
    """Return a clean species label or None for unscoped/shared entries."""
    if species is None:
        return None
    label = str(species).strip()
    return label or None


def phase_key(phase, species=None):
    """Namespace species-scoped phases as '<species>:<phase>'; keep shared phases bare."""
    text = str(phase)
    sp = normalize_species(species)
    if sp and ':' in text and not text.startswith(sp + ':'):
        raise ValueError(f"Phase {text} belongs to another species")
    if sp is None or ':' in text or text in SHARED_PHASES:
        return text
    return f'{sp}:{text}'


def _register_species(state, species):
    sp = normalize_species(species)
    if sp is None:
        return
    project = state.setdefault('project', {})
    names = project.setdefault('species', [])
    if sp not in names:
        names.append(sp)


def _checkpoint_matches(record, gate, species=None):
    if not isinstance(record, dict) or record.get('gate') != gate:
        return False
    if gate in SHARED_GATES:
        return True
    return normalize_species(record.get('species')) == normalize_species(species)


def phase_job_ids(entry):
    """Canonical list, with compatibility for previously documented job keys."""
    values = entry.get('job_ids', entry.get('jobs', entry.get('job_id', [])))
    if values is None:
        return []
    if isinstance(values, (str, int)):
        values = [values]
    return [str(v) for v in values]


def fingerprint(**files):
    """Hash small control files without sourcing shell code or storing settings."""
    result = {}
    for name, path in files.items():
        if path is not None:
            path = Path(path).absolute()
            if not path.is_file():
                raise ValueError(f"Missing {name} file: {path}")
            result[name] = {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
    return result


def changed_inputs(inputs):
    changed = []
    for name, item in inputs.items():
        try:
            current = fingerprint(**{name: item["path"]})
        except (OSError, ValueError):
            changed.append(name)
        else:
            if current[name] != item:
                changed.append(name)
    return sorted(changed)


def checkpoint_inputs(state, gate, species=None, *, skill_dir=None, species_conf=None):
    project = state["project"]
    work = Path(project["work_dir"])
    pipeline = work / project.get("pipeline_conf", "pipeline.conf")
    if skill_dir:
        pipeline = Path(skill_dir).resolve() / "pipeline.conf"
    files = {}
    if skill_dir or pipeline.is_file():
        files["pipeline"] = pipeline
    if gate not in SHARED_GATES:
        if species_conf:
            files["species"] = work / species_conf
        else:
            named = pipeline.parent / f"species_{species}.conf"
            default = pipeline.parent / "species.conf"
            if species and named.is_file():
                files["species"] = named
            elif default.is_file():
                files["species"] = default
    return fingerprint(**files)


def stale_phases(state):
    """Freshness is independent of lifecycle, especially for running jobs."""
    return {key: changed for key, entry in state["phases"].items()
            if (changed := changed_inputs(entry.get("inputs", {})))}


def latest_checkpoint(state, gate, species=None):
    return next((c for c in reversed(state.get("checkpoints", []))
                 if _checkpoint_matches(c, gate, species)), {})


def gate_approved(state, gate, species=None):
    record = latest_checkpoint(state, gate, species)
    if not record or record.get("decision", "approved") != "approved":
        return False
    return not changed_inputs(record.get("reviewed_inputs", {}))


def next_action(state, key, required, species=None, *, joint=False):
    """Recommend a safe next step for an explicit phase. Never authorize sbatch."""
    entry = state["phases"].get(key, {})
    status = entry.get("status", "pending")

    def action(name, **detail):
        return dict(phase=key, status=status, next_action=name, **detail)

    unresolved = [rid for rid, intent in state.get("submissions", {}).items()
                  if intent.get("phase") == key and not intent.get("job_id")]
    if unresolved:
        return action("reconcile_submission", request_ids=unresolved)
    if status == "running":
        return action("poll_jobs", job_ids=phase_job_ids(entry))
    if changed := changed_inputs(entry.get("inputs", {})):
        return action("review_stale", changed_inputs=changed)
    if status == "failed":
        return action("diagnose_job", job_ids=phase_job_ids(entry))
    if status == "verifying":
        return action("verify_outputs")
    if status in ("done", "skipped"):
        return action("check_completion" if status == "done" else "skip")
    if state.get("demo_replay"):
        return action("inspect_replay")
    if state.get("preflight", {}).get("status") != "done":
        return action("preflight")
    labels = state["project"].get("species", []) if joint else [species]
    if joint and not labels:
        return action("select_species")
    for gate in required:
        for label in labels:
            if gate not in SHARED_GATES and not label:
                return action("select_species")
            if not gate_approved(state, gate, label):
                return action("review_gate", gate=gate, species=None if gate in SHARED_GATES else label)
    return action("validate")


def record_checkpoint(state, gate, decision, phase=None, species=None, **evidence):
    """Record an explicit human decision; caller saves state with save_state."""
    if gate not in dict(GATES) or decision not in ('approved', 'rejected', 'pending'):
        raise ValueError('unknown gate or checkpoint decision')
    sp = None if gate in SHARED_GATES else normalize_species(species)
    if "reviewed_inputs" not in evidence:
        evidence["reviewed_inputs"] = checkpoint_inputs(state, gate, sp)
    record = dict(evidence, gate=gate, decision=decision)
    if sp is not None:
        record['species'] = sp
        _register_species(state, sp)
    if phase is not None:
        key = phase_key(phase, sp)
        record['phase'] = key
        # A gate review must not hide a live job from scheduler reconciliation.
        if state["phases"].get(key, {}).get("status") not in ("running", "verifying"):
            set_phase(state, phase, 'ready' if decision == 'approved' else 'checkpoint',
                      species=sp, gate=gate)
    state.setdefault('checkpoints', []).append(record)
    return state


def open_checkpoint(state, gate, phase, species=None):
    """Park the next phase at a gate without implying scientific approval."""
    return record_checkpoint(state, gate, 'pending', phase=phase, species=species)

PHASE_STATUSES = {
    "pending", "ready", "running", "verifying",
    "checkpoint", "done", "failed", "skipped",
}


def state_path(work_dir):
    return Path(work_dir) / STATE_FILENAME


def new_state(work_dir, pipeline_conf="pipeline.conf", species=None):
    return {
        "schema_version": SCHEMA_VERSION,
        "project": {
            "work_dir": str(Path(work_dir).absolute()),
            "pipeline_conf": pipeline_conf,
            "species": list(species) if species else [],
        },
        "environment": {"discovered": False},
        "cluster": {},
        "preflight": {"status": "pending"},
        "phases": {},
        "checkpoints": [],
        "artifacts": {},
        "excluded_tomostar": [],
    }


@contextmanager
def _project_lock(work_dir):
    # A separate persistent lock file survives atomic replacement of the state file.
    with (Path(work_dir) / (STATE_FILENAME + ".lock")).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _check_project(state, destination):
    recorded = Path(state["project"]["work_dir"])
    if recorded.resolve() != Path(destination).resolve():
        raise ValueError(f"Run state belongs to {recorded}, requested {destination}")


def _write_locked(state, destination):
    target = state_path(destination)
    updated = dict(state, revision=state.get("revision", 0) + 1)
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(json.dumps(updated, indent=2))
    os.replace(tmp, target)
    state["revision"] = updated["revision"]
    return target


def save_state(state, *, work_dir=None):
    """Save a previously read snapshot only if its on-disk revision still matches."""
    destination = work_dir if work_dir is not None else state["project"]["work_dir"]
    _check_project(state, destination)
    with _project_lock(destination):
        current = load_state(destination) if state_path(destination).exists() else {}
        if current.get("revision", 0) != state.get("revision", 0):
            raise ValueError("Run state changed; reload before saving or use edit_state")
        return _write_locked(state, destination)


@contextmanager
def edit_state(work_dir):
    """Read, modify and atomically commit one transaction under the project lock."""
    with _project_lock(work_dir):
        state = load_state(work_dir) if state_path(work_dir).exists() else new_state(work_dir)
        _check_project(state, work_dir)
        yield state
        _write_locked(state, work_dir)


def load_state(work_dir):
    target = state_path(work_dir)
    if not target.exists():
        raise FileNotFoundError(f"No run-state at {target}")
    data = json.loads(target.read_text())
    if data.get("schema_version") != SCHEMA_VERSION:
        raise ValueError(
            f"run-state schema {data.get('schema_version')} != {SCHEMA_VERSION}"
        )
    return data


def init_state(work_dir, **kw):
    with _project_lock(work_dir):
        if state_path(work_dir).exists():
            state = load_state(work_dir)
            _check_project(state, work_dir)
            return state
        state = new_state(work_dir, **kw)
        _write_locked(state, work_dir)
        return state


def gate_generation(state, gate, species=None):
    return sum(_checkpoint_matches(c, gate, species) for c in state["checkpoints"])


def confirm_gate(work_dir, gate, decision, phase, evidence, generation, reviewer, channel,
                 *, species=None):
    """Commit exactly the reviewed gate decision, after the human interaction."""
    sp = None if gate in SHARED_GATES else normalize_species(species)
    with edit_state(work_dir) as state:
        if gate_generation(state, gate, sp) != generation:
            raise ValueError("Checkpoint changed during review; review the current checkpoint again")
        latest = latest_checkpoint(state, gate, sp)
        if latest.get("decision") == "pending":
            if phase is None:
                phase = latest.get("phase")
            if "reviewed_inputs" in latest:
                if evidence.get("reviewed_inputs", latest["reviewed_inputs"]) != latest["reviewed_inputs"]:
                    raise ValueError("Checkpoint inputs differ from the pending review")
                evidence = dict(evidence, reviewed_inputs=latest["reviewed_inputs"])
        if changed_inputs(evidence.get("reviewed_inputs", {})):
            raise ValueError("Configuration changed during review. Open a new checkpoint.")
        confirmation = {"reviewer": reviewer, "channel": channel,
                        "time_utc": datetime.now(timezone.utc).isoformat()}
        record_checkpoint(state, gate, decision, phase, species=sp,
                          **dict(evidence, confirmation=confirmation))
    return state


def set_phase(state, phase, status, species=None, **fields):
    if status not in PHASE_STATUSES:
        raise ValueError(f"unknown phase status: {status!r}")
    sp = normalize_species(species)
    key = phase_key(phase, sp)
    entry = state["phases"].setdefault(key, {})
    if sp is not None and key != str(phase):
        _register_species(state, sp)
        entry["species"] = sp
    if any(k in fields for k in ('job_ids', 'jobs', 'job_id')):
        ids = phase_job_ids(fields)
        for key_name in ('jobs', 'job_id'):
            fields.pop(key_name, None)
            entry.pop(key_name, None)
        fields['job_ids'] = ids
    entry["status"] = status
    entry.update(fields)
    return state


def phase_status_from_validate(validate_json):
    """Reduce validate.sh --json phase_completion rows to per-phase disk completion.

    validate.sh may emit MULTIPLE phase_completion rows for one phase (e.g. phase 7
    has both per-tilt-series subtomograms and a combined export STAR). Rows sharing a
    phase are aggregated (summed) so the phase is only "done" when every one of its
    output groups is complete. Returns {phase: {"completion", "done": int, "total": int}}.
    The ``completion`` axis is separate from the phase-lifecycle ``status`` vocabulary.
    """
    agg = {}
    for check in validate_json.get("checks", []):
        if check.get("status") != "phase_completion":
            continue
        phase = str(check.get("phase", ""))
        if not phase:
            continue
        entry = agg.setdefault(phase, {"done": 0, "total": 0})
        entry["done"] += int(check.get("done", 0))
        entry["total"] += int(check.get("total", 0))
    out = {}
    for phase, entry in agg.items():
        done, total = entry["done"], entry["total"]
        if total > 0 and done == total:
            completion = "done"
        elif done > 0:
            completion = "partial"
        else:
            completion = "pending"
        out[phase] = {"completion": completion, "done": done, "total": total}
    return out


def parse_squeue_ids(squeue_stdout):
    """Base job ids from `squeue --noheader -o %i` output (array ids collapsed)."""
    ids = set()
    for line in squeue_stdout.splitlines():
        token = line.strip()
        if token:
            ids.add(token.split("_", 1)[0])
    return ids


def reconcile_jobs(state, active_ids, query_succeeded=True):
    """A running phase whose jobs are all gone from SLURM needs verification."""
    if not query_succeeded or active_ids is None:
        return state
    active = {str(a) for a in active_ids}
    for entry in state["phases"].values():
        if entry.get("status") != "running":
            continue
        job_ids = phase_job_ids(entry)
        if job_ids and not any(j in active for j in job_ids):
            entry["status"] = "verifying"
    return state


def exclude_tomostar(state, ts_name, species=None):
    """Record a tilt series as excluded (keep-list, spec §12.2). Idempotent."""
    sp = normalize_species(species)
    excluded = (state.setdefault("species_exclusions", {}).setdefault(sp, []) if sp
                else state.setdefault("excluded_tomostar", []))
    if ts_name not in excluded:
        excluded.append(ts_name)
    return state


def exclusions(state, species=None):
    return sorted(set(state.get("excluded_tomostar", [])) |
                  set(state.get("species_exclusions", {}).get(species, [])))


def active_tomostars(all_names, state, species=None):
    """`all_names` minus the excluded set, original order preserved."""
    excluded = {Path(n).name.removesuffix(".tomostar") for n in exclusions(state, species)}
    return [n for n in all_names if Path(n).name.removesuffix(".tomostar") not in excluded]


if __name__ == "__main__":
    import argparse
    import pwd
    import socket
    import sys

    parser = argparse.ArgumentParser(description="Review an open scientific checkpoint at the terminal.")
    parser.add_argument("action", choices=["confirm"])
    parser.add_argument("work_dir", type=Path)
    parser.add_argument("gate", choices=dict(GATES))
    parser.add_argument("--species", default=None, help="Species label for species-scoped gates (e.g. ribo, fas).")
    args = parser.parse_args()
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        parser.exit(1, "Checkpoint review requires an interactive terminal.\n")
    state = load_state(args.work_dir)
    _check_project(state, args.work_dir)
    sp = None if args.gate in SHARED_GATES else normalize_species(args.species)
    records = [c for c in state["checkpoints"] if _checkpoint_matches(c, args.gate, sp)]
    if not records or records[-1].get("decision") != "pending":
        parser.exit(1, "Open this checkpoint before reviewing it.\n")
    print(f"Host {socket.gethostname()}, project {args.work_dir.resolve()}")
    print(json.dumps(records[-1], indent=2))
    decision = input("Enter approved or rejected, or press Return to cancel: ").strip()
    if decision not in ("approved", "rejected"):
        parser.exit(1, "No decision recorded.\n")
    evidence = {k: v for k, v in records[-1].items()
                if k not in ("gate", "decision", "phase", "species", "confirmation")}
    confirm_gate(args.work_dir, args.gate, decision, records[-1].get("phase"), evidence,
                 gate_generation(state, args.gate, sp), pwd.getpwuid(os.getuid()).pw_name,
                 "terminal", species=sp)
    label = f"{args.gate} ({sp})" if sp else args.gate
    print(f"Recorded {decision} for {label}.")
