"""Tests for automatic subtomogram export isolation (opus-et-warp/scripts/isolate_subtomo_export.py)."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import isolate_subtomo_export as iso  # noqa: E402


def _make_export(tmp_path: Path):
    proc = tmp_path / "warp_tiltseries"
    sub = proc / "subtomo" / "TS_001"
    sub.mkdir(parents=True)
    (sub / "TS_001_00001.mrc").write_bytes(b"mrc")
    for name in ("TS_001_00002.mrc", "TS_001_00001_ctf.mrc", "TS_001_00002_ctf.mrc"):
        (sub / name).write_bytes(b"mrc")
    star = proc / "fas_matching.star"
    star.write_text(
        "data_particles\n"
        "loop_\n"
        "_rlnCoordinateX #1\n"
        "_rlnImageName #2\n"
        "_rlnCtfImage #3\n"
        "10.0 subtomo/TS_001/TS_001_00001.mrc subtomo/TS_001/TS_001_00001_ctf.mrc\n"
        "20.0 000001@subtomo/TS_001/TS_001_00002.mrc ./subtomo/TS_001/TS_001_00002_ctf.mrc\n",
        encoding="utf-8",
    )
    return proc, star


def test_noop_when_datadir_equals_default_subtomo(tmp_path):
    proc, star = _make_export(tmp_path)
    res = iso.isolate_export(proc, proc / "subtomo", star)
    assert res["isolated"] is False
    assert (proc / "subtomo" / "TS_001" / "TS_001_00001.mrc").is_file()


def test_moves_subtomo_and_rewrites_star_paths(tmp_path):
    proc, star = _make_export(tmp_path)
    target = proc / "subtomo_fas"

    res = iso.isolate_export(proc, target, star)
    assert res["isolated"] is True
    assert res["rewritten_rows"] == 2
    assert not (proc / "subtomo").exists()
    assert (target / "TS_001" / "TS_001_00001.mrc").is_file()

    text = star.read_text(encoding="utf-8")
    assert "subtomo_fas/TS_001/TS_001_00001.mrc" in text
    assert "subtomo_fas/TS_001/TS_001_00001_ctf.mrc" in text
    assert "000001@subtomo_fas/TS_001/TS_001_00002.mrc" in text
    assert "./subtomo_fas/TS_001/TS_001_00002_ctf.mrc" in text
    assert " subtomo/" not in text


def test_aborts_if_target_datadir_already_has_particles(tmp_path):
    proc, star = _make_export(tmp_path)
    target = proc / "subtomo_fas" / "TS_001"
    target.mkdir(parents=True)
    (target / "old.mrc").write_bytes(b"old")

    with pytest.raises(FileExistsError):
        iso.isolate_export(proc, proc / "subtomo_fas", star, abort_on_existing=True)
    # Original export untouched on error
    assert (proc / "subtomo" / "TS_001" / "TS_001_00001.mrc").is_file()

    res = iso.isolate_export(proc, proc / "subtomo_fas", star, abort_on_existing=False)
    assert res["isolated"] is True
    assert not (target / "old.mrc").exists()
    assert (target / "TS_001_00001.mrc").is_file()
