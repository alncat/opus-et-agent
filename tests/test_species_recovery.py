"""Two-species recovery across the conductor, scheduler and WARP output boundary."""
from pathlib import Path
import subprocess
import sys

import pytest

from test_mcp_server import srv

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "opus-et-warp/scripts"))
import apply_exclusions
import isolate_subtomo_export as iso


def star(path, names):
    path.write_text("data_particles\nloop_\n_rlnMicrographName\n_rlnImageName\n_rlnCtfImage\n" +
                    "".join(f"{ts}.tomostar subtomo/{ts}.mrc subtomo/{ts}_ctf.mrc\n" for ts in names))


def test_two_species_resume_after_acceptance_and_relocation(tmp_path, monkeypatch):
    monkeypatch.setattr(srv, "_tool_validate_phase", lambda args: {"returncode": 0})
    rs = srv._mod("run_state")
    with rs.edit_state(tmp_path) as state:
        for sp in ("ribo", "fas"):
            rs.record_checkpoint(state, "picks_qc", "approved", "7", species=sp)
        rs.exclude_tomostar(state, "tomo22.tomostar", "ribo")

    submits = []
    def scheduler(argv, **kwargs):
        if argv[0] == "sbatch":
            submits.append(next(v.split("=", 1)[1] for v in argv if v.startswith("--comment=")))
            raise subprocess.TimeoutExpired(argv, 60)  # accepted, reply lost
        return subprocess.CompletedProcess(argv, 0, "407|" + submits[0] + "\n", "")
    monkeypatch.setattr(srv, "_run_cmd", scheduler)
    conf = tmp_path / "species.conf"
    conf.write_text("TM_LABEL=ribo\n")
    (tmp_path / "pipeline.conf").write_text(f'WORK_DIR="{tmp_path}"\n')
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/warp_export_particles.slurm").touch()
    request = dict(work_dir=str(tmp_path), skill_dir=str(tmp_path), script="warp_export_particles.slurm", phase="7",
                   request_id="first-export", species="ribo", species_conf=str(conf))
    with pytest.raises(subprocess.TimeoutExpired):
        srv._tool_submit_phase(request)
    for _ in range(2):
        assert srv._tool_submit_phase(request)["job_id"] == "407"
    assert len(submits) == 1
    state = rs.load_state(tmp_path)
    assert state["phases"]["ribo:7"]["job_ids"] == ["407"]

    for sp in ("ribo", "fas"):
        inputs = tmp_path / sp
        inputs.mkdir()
        for ts in ("tomo6", "tomo22"):
            star(inputs / f"{ts}_ali_warp.star", [ts])
        apply_exclusions.relocate(state, inputs, "export", sp, "apply")
        names = sorted(p.name.split("_")[0] for p in inputs.glob("*_warp.star"))
        assert names == (["tomo6"] if sp == "ribo" else ["tomo22", "tomo6"])
        shared = tmp_path / "subtomo"
        shared.mkdir()
        for ts in names:
            for suffix in (".mrc", "_ctf.mrc"):
                (shared / (ts + suffix)).write_text(sp)
        output = tmp_path / f"{sp}.star"
        dest = tmp_path / ("subtomo_" + sp)
        star(output, names)
        if sp == "ribo":
            with monkeypatch.context() as m:
                write = iso._atomic_write
                def interrupt(path, content):
                    if path == output:
                        raise OSError("simulated stop after rename")
                    write(path, content)
                m.setattr(iso, "_atomic_write", interrupt)
                with pytest.raises(OSError, match="simulated stop"):
                    iso.isolate_export(tmp_path, dest, output)
        iso.isolate_export(tmp_path, dest, output)
    for sp in ("ribo", "fas"):
        for row in (tmp_path / f"{sp}.star").read_text().splitlines():
            if row.startswith("tomo"):
                for name in row.split()[1:]:
                    assert (tmp_path / name).read_text() == sp


def test_poll_does_not_reconcile_a_submission_after_queue_snapshot(tmp_path, monkeypatch):
    rs = srv._mod("run_state")
    rs.init_state(tmp_path)
    def poll(argv, **kwargs):
        with rs.edit_state(tmp_path) as state:
            rs.set_phase(state, "7", "running", species="fas", job_ids=["111"])
        return subprocess.CompletedProcess(argv, 0, "", "")
    monkeypatch.setattr(srv, "_run_cmd", poll)
    assert not srv._tool_poll_jobs({"work_dir": str(tmp_path)})["newly_verifying"]
    assert rs.load_state(tmp_path)["phases"]["fas:7"]["status"] == "running"


def test_validate_phase7_uses_species_and_star_series_identity(tmp_path):
    import json
    import os
    rs = srv._mod("run_state")
    with rs.edit_state(tmp_path) as state:
        rs.exclude_tomostar(state, "tomo22", "ribo")
    inputs = tmp_path / "warp_stars"
    inputs.mkdir()
    star(inputs / "external_name_warp.star", ["tomo22"])
    conf = tmp_path / "pipeline.conf"
    tomostars = tmp_path / "tomostar"
    tomostars.mkdir()
    for series in ("tomo6", "tomo22"):
        (tomostars / f"{series}.tomostar").touch()
    conf.write_text(f'WORK_DIR="{tmp_path}"\nTOMOSTAR_DIR="{tomostars}"\n')
    for label in ("ribo", "fas"):
        species = tmp_path / f"{label}.conf"
        species.write_text(f'TM_WARP_DIR="{inputs}"\nTM_LABEL={label}\n')
        result = subprocess.run(["bash", ROOT / "opus-et-warp/validate.sh", "--json",
                                 "--phase", "7", "--assume-env", "--species", species],
                                env=dict(os.environ, PIPELINE_CONF=str(conf)), capture_output=True, text=True)
        checks = json.loads(result.stdout)["checks"]
        assert next(c["total"] for c in checks if c.get("phase") == "7" and c.get("total") and "subtomograms" in str(c)) == (1 if label == "ribo" else 2)
        failures = [c for c in checks
                    if c.get("status") == "fail" and "Excluded series" in c["message"]]
        assert bool(failures) == (label == "ribo")
    state = rs.load_state(tmp_path)
    apply_exclusions.relocate(state, inputs, "export", "ribo", "apply")
    assert not apply_exclusions.relocate(state, inputs, "export", "ribo", "check")
    apply_exclusions.relocate(state, inputs, "export", "ribo", "restore")
    assert (inputs / "external_name_warp.star").exists()


def test_joint_refine_is_recorded_once_for_registered_species(tmp_path, monkeypatch):
    monkeypatch.setattr(srv, "_tool_validate_phase", lambda args: {"returncode": 0})
    rs = srv._mod("run_state")
    with rs.edit_state(tmp_path) as state:
        for species in ("ribo", "fas"):
            rs.record_checkpoint(state, "refine", "approved", species=species)
    (tmp_path / "pipeline.conf").write_text(f'WORK_DIR="{tmp_path}"\n')
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/warp_m_refine.slurm").touch()
    monkeypatch.setattr(srv, "_run_cmd", lambda *a, **kw: subprocess.CompletedProcess(a, 0, "408", ""))
    result = srv._tool_submit_phase(dict(work_dir=str(tmp_path), phase="M", script="warp_m_refine.slurm",
                                         skill_dir=str(tmp_path)))
    assert result["phase"] == "M"
    with pytest.raises(ValueError, match="joint M"):
        srv._tool_submit_phase(dict(work_dir=str(tmp_path), phase="M", script="warp_m_refine.slurm",
                                    skill_dir=str(tmp_path), request_id="second-pass"))
    assert srv._tool_poll_jobs(dict(work_dir=str(tmp_path), species="ribo"))["running_phases"]["M"]["job_ids"] == ["408"]
    assert rs.load_state(tmp_path)["phases"]["M"]["participants"] == ["fas", "ribo"]


def test_missing_ctf_stops_before_relocation(tmp_path):
    sub = tmp_path / "subtomo"
    sub.mkdir()
    (sub / "ts.mrc").touch()
    export = tmp_path / "export.star"
    star(export, ["ts"])
    with pytest.raises(ValueError, match="rlnCtfImage"):
        iso.isolate_export(tmp_path, tmp_path / "subtomo_ribo", export)
    assert sub.exists() and not (tmp_path / "subtomo_ribo").exists()


def test_tuning_submission_has_independent_species_state(tmp_path, monkeypatch):
    import json
    rs = srv._mod("run_state")
    with rs.edit_state(tmp_path) as state:
        rs.record_checkpoint(state, "alignment_qc", "approved")
    (tmp_path / "pipeline.conf").write_text(f'WORK_DIR="{tmp_path}"\n')
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "tm_pilot.slurm").touch()
    species = tmp_path / "species.conf"
    species.write_text("TM_LABEL=ribo\n")
    spec = tmp_path / "sweep.json"
    spec.write_text(json.dumps(dict(tomo="TS", budget=2, species_conf=str(species),
                                    variants=[dict(invert=0, lowpass_A=20, angles=str(species))])))
    monkeypatch.setattr(srv, "_tool_validate_phase", lambda args: {"returncode": 0})
    submits = []
    def submit(argv, **kwargs):
        submits.append(argv)
        return subprocess.CompletedProcess(argv, 0, "202", "")
    monkeypatch.setattr(srv, "_run_cmd", submit)
    args = dict(work_dir=str(tmp_path), spec=str(spec), skill_dir=str(tmp_path))
    assert "submission" not in srv._tool_tm_auto_tune(args)
    for _ in range(2):
        result = srv._tool_tm_auto_tune(dict(args, submit=True))
        assert result["submission"]["phase"] == "ribo:tm_pilot"
    assert len(submits) == 1
    assert "ribo:6c" not in rs.load_state(tmp_path)["phases"]
