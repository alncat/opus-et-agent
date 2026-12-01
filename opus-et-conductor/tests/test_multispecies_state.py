"""Tests for multi-species phase/gate tracking in opus-et-conductor/scripts/run_state.py."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import run_state as rs  # noqa: E402


def test_shared_gates_apply_to_all_species_while_species_gates_stay_isolated(tmp_path):
    with rs.edit_state(tmp_path) as state:
        rs.record_checkpoint(state, "setup", "approved", phase="1")
        rs.record_checkpoint(state, "alignment_qc", "approved", phase="6")
        rs.record_checkpoint(state, "tm_params", "approved", phase="6", species="ribo")
        rs.open_checkpoint(state, "tm_params", phase="6", species="fas")

    loaded = rs.load_state(tmp_path)
    # Shared gates approved regardless of species query
    assert rs.gate_approved(loaded, "setup", species="ribo") is True
    assert rs.gate_approved(loaded, "setup", species="fas") is True
    assert rs.gate_approved(loaded, "alignment_qc", species="fas") is True

    # Species gates NEVER leak between species or unscoped default
    assert rs.gate_approved(loaded, "tm_params", species="ribo") is True
    assert rs.gate_approved(loaded, "tm_params", species="fas") is False
    assert rs.gate_approved(loaded, "tm_params") is False

    # Phases are cleanly namespaced and species registered
    assert loaded["phases"]["1"]["status"] == "ready"
    assert loaded["phases"]["ribo:6"]["status"] == "ready"
    assert loaded["phases"]["ribo:6"]["species"] == "ribo"
    assert loaded["phases"]["fas:6"]["status"] == "checkpoint"
    assert loaded["project"]["species"] == ["ribo", "fas"]


def test_confirm_gate_tracks_species_generation_independently(tmp_path):
    with rs.edit_state(tmp_path) as state:
        rs.open_checkpoint(state, "picks_qc", phase="7", species="ribo")
        rs.open_checkpoint(state, "picks_qc", phase="7", species="fas")

    snap = rs.load_state(tmp_path)
    fas_gen = rs.gate_generation(snap, "picks_qc", species="fas")
    ribo_gen = rs.gate_generation(snap, "picks_qc", species="ribo")
    assert fas_gen == 1 and ribo_gen == 1

    # Confirming ribo must not invalidate fas's generation
    rs.confirm_gate(tmp_path, "picks_qc", "approved", None, {"min_score": 0.25},
                    ribo_gen, "ZL", "terminal", species="ribo")
    rs.confirm_gate(tmp_path, "picks_qc", "approved", None, {"min_score": 0.18},
                    fas_gen, "ZL", "terminal", species="fas")

    final = rs.load_state(tmp_path)
    assert rs.gate_approved(final, "picks_qc", species="ribo") is True
    assert rs.gate_approved(final, "picks_qc", species="fas") is True
    assert final["phases"]["ribo:7"]["status"] == "ready"
    assert final["phases"]["fas:7"]["status"] == "ready"


def test_reconcile_jobs_handles_species_namespaced_phases(tmp_path):
    with rs.edit_state(tmp_path) as state:
        rs.set_phase(state, "8b", "running", species="ribo", job_ids=["100"])
        rs.set_phase(state, "8b", "running", species="fas", job_ids=["200"])
        rs.reconcile_jobs(state, {"100"}, query_succeeded=True)

    final = rs.load_state(tmp_path)
    assert final["phases"]["ribo:8b"]["status"] == "running"
    assert final["phases"]["fas:8b"]["status"] == "verifying"
