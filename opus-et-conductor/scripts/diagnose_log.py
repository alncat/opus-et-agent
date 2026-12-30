#!/usr/bin/env python3
"""Deterministic SLURM log failure diagnosis for OPUS-ET jobs.

Encodes the known failure signatures from ``references/diagnose_catalog.md``.
Always inspects BOTH the **HEAD** and **TAIL** of ``.err`` (critical for
``torchrun`` crashes where ``PoseTracker.load`` tracebacks appear only at the
top of ``.err`` while ``.out`` only prints ``FAILED (exit code 1)``), plus the
tail of ``.out``.

Stdlib-only: usable as both a library (imported by the MCP server / conductor)
and a CLI.
"""
from __future__ import annotations

import argparse
from collections import deque
from dataclasses import dataclass
import json
from pathlib import Path
import re
from typing import Any


@dataclass(frozen=True)
class DiagnosticRule:
    rule_id: str
    pattern: re.Pattern[str]
    diagnosis: str
    remediation: str
    safe_autofix: bool
    escalate: bool = False
    priority: int = 50


RULES: tuple[DiagnosticRule, ...] = (
    DiagnosticRule(
        rule_id="m_import_pending",
        pattern=re.compile(r"Unverified species import|Pending import or population changed|"
                           r"Resolve the pending import|File exists: .*\.population\.import-pending", re.I),
        diagnosis="A population import is incomplete or its recorded inputs changed.",
        remediation="Check the Mb job and population XML. If the species was registered, restore the "
                    "reviewed inputs and rerun Mb with M_VERIFY_ONLY=1. Keep Mc blocked until verified.",
        safe_autofix=False, escalate=True, priority=5,
    ),
    DiagnosticRule(
        rule_id="m_bundle_changed",
        pattern=re.compile(r"Phase 8d (?:checksums are incomplete|inputs changed)|"
                           r"Changed reconstruction (?:input|output)|Incomplete reconstruction record|"
                           r"M input paths differ|M inputs must refer to the same reconstruction", re.I),
        diagnosis="The M maps, mask or STAR failed the reconstruction provenance checks.",
        remediation="Compare reconstruction.json and inputs.sha256 with the reviewed bundle. Restore "
                    "that bundle or rebuild 8c/8d in a new directory and repeat Gate 4 review.",
        safe_autofix=False, escalate=True, priority=5,
    ),
    DiagnosticRule(
        rule_id="m_frame_mismatch",
        pattern=re.compile(r"Fitted symmetry or diameter differs from requested import", re.I),
        diagnosis="The requested M import disagrees with the fitted frame.",
        remediation="Compare SYM and DIAMETER against frame.json and the reconstruction pixel size. "
                    "Use the approved settings or repeat 8c/8d and Gate 4 for a new fit.",
        safe_autofix=False, escalate=True, priority=5,
    ),
    DiagnosticRule(
        rule_id="m_frame_fit",
        pattern=re.compile(r"Weak or ambiguous (?:symmetry|perpendicular twofold) axis|"
                           r"Insufficient half-map (?:agreement for centering|support for symmetry axis)|"
                           r"Half-map density centers disagree|Large fitted displacement|"
                           r"Insufficient density for centering|Invalid molecular diameter or box for frame fitting|"
                           r"Automatic fitting supports Cn and Dn only", re.I),
        diagnosis="Phase 8c could not establish a reliable common frame.",
        remediation="Review the unsymmetrized maps, selected particles, polarity, SYM and DIAMETER "
                    "before authorizing a new fit or manual transform.",
        safe_autofix=False, escalate=True, priority=5,
    ),
    DiagnosticRule(
        rule_id="m_import_verification",
        pattern=re.compile(r"Imported particle count mismatch|Tomogram name or row order mismatch|"
                           r"Source hash mismatch|Half-set assignment mismatch|Species metadata mismatch|"
                           r"Invalid imported (?:mask|half[12]) map|Expected exactly one new species named|"
                           r"Invalid (?:Source|Species) GUID|Expected one registered source at|"
                           r"Unregistered tomograms in|Ambiguous source file|"
                           r"(?:Position|Rotation) error \S+ (?:angstroms|degrees)", re.I),
        diagnosis="The M species or its registered source failed verification.",
        remediation="Compare the population, source hashes, imported STAR and volume headers with the "
                    "approved inputs. Resolve discrepancies before verification or joint refinement.",
        safe_autofix=False, escalate=True, priority=5,
    ),
    DiagnosticRule(
        rule_id="stale_pose_pkl",
        pattern=re.compile(
            r"PoseTracker\.load|Input rotations have shape.*expected",
            re.IGNORECASE,
        ),
        diagnosis="Stale pose pickle reused after particle selection changed (particle count mismatch).",
        remediation=(
            "Regenerate the pose pickle from the current STAR file and remove stale deep_split.pkl, "
            "then resubmit."
        ),
        safe_autofix=True,
        priority=10,
    ),
    DiagnosticRule(
        rule_id="non_cubic_mask",
        pattern=re.compile(r"AssertionError:\s*Images must be cubic", re.IGNORECASE),
        diagnosis="Training mask template picked a half-Fourier *_ctf_* or *_average* volume (non-cubic).",
        remediation="Exclude *_ctf_* and *_average* when selecting a subtomogram template for dsdsh create_mask.",
        safe_autofix=True,
        priority=15,
    ),
    DiagnosticRule(
        rule_id="rlimit_bad_alloc",
        pattern=re.compile(r"RuntimeError:\s*std::bad_alloc|\bstd::bad_alloc\b", re.IGNORECASE),
        diagnosis="Inherited RLIMIT_AS blocked tomogram-sized volume allocation (e.g. extractCandidates).",
        remediation="Add `ulimit -v unlimited` to the SLURM script before running PyTOM/OPUS-ET, then resubmit.",
        safe_autofix=True,
        priority=15,
    ),
    DiagnosticRule(
        rule_id="glibc_missing",
        pattern=re.compile(r"GLIBCXX_[0-9.]+['\"`\s]+not found", re.IGNORECASE),
        diagnosis="Missing shared library path for WARP / conda C++ runtime.",
        remediation="Export LD_LIBRARY_PATH=${CONDA_LIB}:${WARP_DIR} before invoking WarpTools, then resubmit.",
        safe_autofix=True,
        priority=20,
    ),
    DiagnosticRule(
        rule_id="cuda_oom",
        pattern=re.compile(r"CUDA out of memory|torch\.OutOfMemoryError", re.IGNORECASE),
        diagnosis="GPU memory exhausted during training or reconstruction.",
        remediation="Reduce BATCH_SIZE (OPUS-ET) or set --perdevice 1 (WARP), then resubmit.",
        safe_autofix=True,
        priority=20,
    ),
    DiagnosticRule(
        rule_id="oom_killed",
        pattern=re.compile(
            r"OutOfMemory|OUT OF MEMORY|oom-kill|MemoryError|Killed\b.*(?:signal 9|SIGKILL)|"
            r"Exceeded job memory limit",
            re.IGNORECASE,
        ),
        diagnosis="Host RAM exhausted (OOM killer or SLURM cgroup memory limit).",
        remediation="Increase --mem (>=256G for reconstruction) and/or reduce --perdevice to 1, then resubmit.",
        safe_autofix=True,
        priority=25,
    ),
    DiagnosticRule(
        rule_id="ctf_nyquist",
        pattern=re.compile(
            r"range_max.*Nyquist|CTF.*Nyquist|exceeds Nyquist|must be >= 2\s*[x*]\s*angpix",
            re.IGNORECASE,
        ),
        diagnosis="CTF --range_max exceeds the Nyquist frequency for the pixel size.",
        remediation="Set CTF_RANGE_MAX >= 2 * ANGPIX in pipeline.conf, validate, and resubmit.",
        safe_autofix=True,
        priority=25,
    ),
    DiagnosticRule(
        rule_id="dims_mismatch",
        pattern=re.compile(
            r"dimensions?\s+mismatch|AreTomo.*WARP.*dims|tomo_dimensions.*mismatch",
            re.IGNORECASE,
        ),
        diagnosis="AreTomo and WARP tomogram dimensions disagree (Phase 3.5 likely skipped or wrong alignment_angpix).",
        remediation="Run Phase 3.5 (warp_update_tomo_dims.slurm) to update unbinned TOMO_DIMS, then re-run Phase 4 and Phase 5.",
        safe_autofix=False,
        priority=25,
    ),
    DiagnosticRule(
        rule_id="aretomo_tilt_sign",
        pattern=re.compile(
            r"AreTomo.*tilt.*order|invalid tilt angle|angles must be ascending",
            re.IGNORECASE,
        ),
        diagnosis="AreTomo rejected WARP's descending tilt-angle sign convention.",
        remediation="Negate tilt angles with `awk '{print -$1}'` via warp_aretomo_align_negate.slurm.",
        safe_autofix=True,
        priority=30,
    ),
    DiagnosticRule(
        rule_id="invalid_partition",
        pattern=re.compile(
            r"Invalid partition name|Requested partition.*not found|PartitionConfig",
            re.IGNORECASE,
        ),
        diagnosis="SLURM partition name is invalid on this cluster.",
        remediation="ESCALATE to the user and verify available partitions via preflight (`sinfo -h -o %P`); never guess.",
        safe_autofix=False,
        escalate=True,
        priority=10,
    ),
    DiagnosticRule(
        rule_id="export_upsample",
        pattern=re.compile(
            r"OUTPUT_ANGPIX\s*<\s*ANGPIX|export.*upsampl",
            re.IGNORECASE,
        ),
        diagnosis="Subtomogram export pixel size is finer than raw acquisition ANGPIX.",
        remediation="Set OUTPUT_ANGPIX >= ANGPIX and recompute even SUBTOMO_BOX_SIZE = DIAMETER / 0.75 / OUTPUT_ANGPIX.",
        safe_autofix=False,
        priority=25,
    ),
    DiagnosticRule(
        rule_id="existing_subtomo_guard",
        pattern=re.compile(
            r"ERROR:\s*existing particle .*Preserve the subtomo tree|"
            r"Target DATADIR .* already contains exported particle",
            re.IGNORECASE,
        ),
        diagnosis="Export aborted to avoid overwriting existing subtomograms.",
        remediation=(
            "Set a species-specific DATADIR (e.g. subtomo_<label>) so export_guard isolates exports, "
            "or explicitly set ABORT_ON_EXISTING_SUBTOMO=0 to replace."
        ),
        safe_autofix=False,
        priority=20,
    ),
    DiagnosticRule(
        rule_id="export_lock_held",
        pattern=re.compile(r"Cannot lock .* for export", re.IGNORECASE),
        diagnosis="Subtomogram export lock directory (.subtomo-export.lock) already exists.",
        remediation="Verify no other export job is running in squeue before removing the empty lock directory.",
        safe_autofix=False,
        priority=20,
    ),
    DiagnosticRule(
        rule_id="torchrun_rank_failed",
        pattern=re.compile(r"ChildFailedError|FAILED \(exit code [1-9]\d*\)", re.IGNORECASE),
        diagnosis="torchrun worker rank exited non-zero.",
        remediation="Inspect the HEAD of the corresponding .err log for the original rank traceback.",
        safe_autofix=False,
        priority=80,
    ),
)

_GENERIC_ERROR_RE = re.compile(
    r"\b(?:ERROR|CRITICAL|FATAL|Traceback \(most recent call last\)|"
    r"Segmentation fault|CANCELLED|DUE TO TIME LIMIT|Exited with exit code [1-9])\b",
    re.IGNORECASE,
)


def read_head_tail(path: Path, *, head_lines: int = 80, tail_lines: int = 120) -> tuple[str, str]:
    """Read first `head_lines` and last `tail_lines` of `path` without loading huge logs."""
    head: list[str] = []
    tail: deque[str] = deque(maxlen=tail_lines)
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        for idx, line in enumerate(fh):
            if idx < head_lines:
                head.append(line)
            tail.append(line)
    return "".join(head), "".join(tail)


def find_job_logs(work_dir: Path | str, job_id: str) -> dict[str, list[Path]]:
    """Locate SLURM logs under `<work_dir>/logs/` matching `*_<job_id>.{err,out}`."""
    base_id = str(job_id).strip().split("_", 1)[0]
    logs_dir = Path(work_dir) / "logs"
    if not logs_dir.is_dir():
        return {"err": [], "out": []}

    def _collect(ext: str) -> list[Path]:
        found = set(logs_dir.glob(f"*_{base_id}.{ext}"))
        found.update(logs_dir.glob(f"*_{base_id}_*.{ext}"))
        found.update(logs_dir.glob(f"*{base_id}.{ext}"))
        return sorted(p for p in found if p.is_file())

    return {"err": _collect("err"), "out": _collect("out")}


def diagnose_sections(sections: list[tuple[str, str]]) -> dict[str, Any]:
    """Match catalog rules against ordered `(location_label, text)` sections."""
    hits: dict[str, dict[str, Any]] = {}
    generic_error_seen = False

    for location, text in sections:
        if not text:
            continue
        for line in text.splitlines():
            if not generic_error_seen and _GENERIC_ERROR_RE.search(line):
                generic_error_seen = True
            for rule in RULES:
                if rule.rule_id in hits:
                    continue
                if rule.pattern.search(line):
                    hits[rule.rule_id] = {
                        "rule_id": rule.rule_id,
                        "priority": rule.priority,
                        "location": location,
                        "matched_line": line.strip()[:300],
                        "diagnosis": rule.diagnosis,
                        "remediation": rule.remediation,
                        "safe_autofix": rule.safe_autofix,
                        "escalate": rule.escalate,
                    }

    # Drop generic torchrun_rank_failed wrapper when a more specific root cause matched.
    if len(hits) > 1 and "torchrun_rank_failed" in hits:
        hits.pop("torchrun_rank_failed")

    ordered = sorted(hits.values(), key=lambda item: (item["priority"], item["rule_id"]))
    for item in ordered:
        item.pop("priority", None)

    if ordered:
        status = "diagnosed"
    elif generic_error_seen:
        status = "unknown_failure"
    else:
        status = "clean"

    return {
        "status": status,
        "matches": ordered,
        "safe_autofix": bool(ordered) and all(m["safe_autofix"] for m in ordered),
        "escalate": any(m["escalate"] for m in ordered) or status == "unknown_failure",
    }


def diagnose_job(
    *,
    work_dir: Path | str | None = None,
    job_id: str | None = None,
    err_path: Path | str | None = None,
    out_path: Path | str | None = None,
    log_text: str | None = None,
    head_lines: int = 80,
    tail_lines: int = 120,
) -> dict[str, Any]:
    """Inspect job `.err` (HEAD + TAIL) and `.out` (TAIL) and return structured diagnosis."""
    err_files: list[Path] = []
    out_files: list[Path] = []

    if err_path:
        err_files.append(Path(err_path))
    if out_path:
        out_files.append(Path(out_path))
    if work_dir and job_id and not (err_files or out_files):
        found = find_job_logs(work_dir, str(job_id))
        err_files.extend(found["err"])
        out_files.extend(found["out"])

    sections: list[tuple[str, str]] = []
    inspected: list[str] = []
    err_head_preview = ""
    err_tail_preview = ""
    out_tail_preview = ""

    # Always inspect .err HEAD first (catches torchrun PoseTracker tracebacks).
    for p in err_files:
        if not p.is_file():
            continue
        inspected.append(str(p))
        head, tail = read_head_tail(p, head_lines=head_lines, tail_lines=tail_lines)
        sections.append((f"{p.name}:head", head))
        sections.append((f"{p.name}:tail", tail))
        if not err_head_preview:
            err_head_preview = head
            err_tail_preview = tail

    for p in out_files:
        if not p.is_file():
            continue
        inspected.append(str(p))
        head, tail = read_head_tail(p, head_lines=head_lines, tail_lines=tail_lines)
        sections.append((f"{p.name}:tail", tail))
        sections.append((f"{p.name}:head", head))
        if not out_tail_preview:
            out_tail_preview = tail

    if log_text:
        sections.append(("inline", log_text))

    result = diagnose_sections(sections)
    result["job_id"] = str(job_id) if job_id is not None else None
    result["files_inspected"] = inspected
    if err_head_preview:
        result["err_head"] = "\n".join(err_head_preview.splitlines()[:25])
    if err_tail_preview:
        result["err_tail"] = "\n".join(err_tail_preview.splitlines()[-25:])
    if out_tail_preview:
        result["out_tail"] = "\n".join(out_tail_preview.splitlines()[-25:])
    return result


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Diagnose OPUS-ET SLURM job logs against known failure signatures.")
    ap.add_argument("--work-dir", default=None, help="Run directory containing logs/")
    ap.add_argument("--job-id", default=None, help="SLURM job ID to locate logs/*_<job_id>.{err,out}")
    ap.add_argument("--err", dest="err_path", default=None, help="Explicit .err log path")
    ap.add_argument("--out", dest="out_path", default=None, help="Explicit .out log path")
    ap.add_argument("--head-lines", type=int, default=80)
    ap.add_argument("--tail-lines", type=int, default=120)
    args = ap.parse_args(argv)
    if not (args.err_path or args.out_path or (args.work_dir and args.job_id)):
        ap.error("Supply --err/--out or both --work-dir and --job-id")
    report = diagnose_job(
        work_dir=args.work_dir,
        job_id=args.job_id,
        err_path=args.err_path,
        out_path=args.out_path,
        head_lines=args.head_lines,
        tail_lines=args.tail_lines,
    )
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
