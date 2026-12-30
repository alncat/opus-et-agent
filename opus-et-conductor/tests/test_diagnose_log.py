"""Tests for deterministic SLURM log diagnosis (opus-et-conductor/scripts/diagnose_log.py)."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))
import diagnose_log as dl  # noqa: E402


def test_detects_stale_pose_pkl_in_err_head_even_with_huge_tail(tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    err = logs / "train_fixed_12345.err"
    out = logs / "train_fixed_12345.out"
    # Traceback only in HEAD; hundreds of noise lines follow so tail-only reading misses it.
    noise = "\n".join(f"rank noise line {i}" for i in range(400))
    err.write_text(
        "Traceback (most recent call last):\n"
        "  File 'pose.py', line 99, in PoseTracker.load\n"
        "AssertionError: Input rotations have shape (500,3,3) but expected (420,3,3)\n"
        + noise + "\n",
        encoding="utf-8",
    )
    out.write_text("torchrun FAILED (exit code 1)\n", encoding="utf-8")

    report = dl.diagnose_job(work_dir=tmp_path, job_id="12345")
    assert report["status"] == "diagnosed"
    assert report["safe_autofix"] is True
    assert report["escalate"] is False
    rule_ids = [m["rule_id"] for m in report["matches"]]
    assert rule_ids == ["stale_pose_pkl"]
    assert report["matches"][0]["location"].endswith(":head")


@pytest.mark.parametrize("line,expected_rule,expected_autofix,expected_escalate", [
    ("libstdc++.so.6: version `GLIBCXX_3.4.30' not found", "glibc_missing", True, False),
    ("slurmstepd: error: Exceeded job memory limit", "oom_killed", True, False),
    ("torch.OutOfMemoryError: CUDA out of memory", "cuda_oom", True, False),
    ("AssertionError: Images must be cubic", "non_cubic_mask", True, False),
    ("RuntimeError: std::bad_alloc", "rlimit_bad_alloc", True, False),
    ("sbatch: error: Invalid partition name specified", "invalid_partition", False, True),
    ("ERROR: existing particle warp_tiltseries/subtomo/TS_1/a.mrc. Preserve the subtomo tree", "existing_subtomo_guard", False, False),
    ("Cannot lock warp_tiltseries for export", "export_lock_held", False, False),
])
def test_catalog_rules(line, expected_rule, expected_autofix, expected_escalate):
    report = dl.diagnose_job(log_text=line)
    assert report["status"] == "diagnosed"
    assert report["matches"][0]["rule_id"] == expected_rule
    assert report["matches"][0]["safe_autofix"] is expected_autofix
    assert report["matches"][0]["escalate"] is expected_escalate


def test_unknown_failure_and_clean_log():
    unk = dl.diagnose_job(log_text="FATAL: unexpected filesystem I/O error on lustre")
    assert unk["status"] == "unknown_failure"
    assert unk["escalate"] is True
    assert unk["safe_autofix"] is False

    clean = dl.diagnose_job(log_text="Export Complete\nAll done.\n")
    assert clean["status"] == "clean"
    assert clean["matches"] == []
    assert clean["escalate"] is False


def test_cli_outputs_json(tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "extract_999.err").write_text("RuntimeError: std::bad_alloc\n", encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "diagnose_log.py"), "--work-dir", str(tmp_path), "--job-id", "999"],
        capture_output=True,
        text=True,
        check=True,
    )
    data = json.loads(proc.stdout)
    assert data["status"] == "diagnosed"
    assert data["matches"][0]["rule_id"] == "rlimit_bad_alloc"


@pytest.mark.parametrize('message,rule', [
    ('Unverified species import. Resolve m/test.population.import-pending before MCore.', 'm_import_pending'),
    ('Phase 8d checksums are incomplete or M inputs have changed', 'm_bundle_changed'),
    ('Fitted symmetry or diameter differs from requested import', 'm_frame_mismatch'),
    ('Weak or ambiguous symmetry axis. Inspect maps and SYM before overriding', 'm_frame_fit'),
    ('Half-set assignment mismatch', 'm_import_verification'),
])
def test_m_diagnostics_require_review(message, rule):
    result = dl.diagnose_sections([('out_tail','ERROR: '+message)])
    assert result['matches'][0]['rule_id'] == rule
    assert result['escalate'] and not result['safe_autofix']
