"""Offline regressions for planning, stale approvals and idempotent submission."""
import subprocess
import pytest

from test_mcp_server import srv, _call_tool, _session, _wire_call


@pytest.fixture
def project(tmp_path, monkeypatch):
    rs = srv._mod("run_state")
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/train_opuset.slurm").write_text("#!/bin/bash\n")
    (tmp_path / "pipeline.conf").write_text(f"WORK_DIR={tmp_path}\nANGPIX=1.1845\n")
    (tmp_path / "species_ribo.conf").write_text("TM_LABEL=ribo\nZDIM=8\n")
    with rs.edit_state(tmp_path) as state:
        state["preflight"]["status"] = "done"
    args = dict(work_dir=str(tmp_path), species="ribo", phase="8b")
    calls = []
    def submit(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "123", "")
    monkeypatch.setattr(srv, "_run_cmd", submit)
    monkeypatch.setattr(srv, "_tool_validate_phase", lambda args: {"returncode": 0})
    return args, calls


def approve(args):
    err, _ = _call_tool("opus_record_checkpoint", dict(work_dir=args["work_dir"], species="ribo",
                        gate="picks_qc", decision="approved"), reviewer="AB")
    assert not err


def test_plan_read_only_and_review_drift(project, tmp_path):
    args, calls = project
    rs = srv._mod("run_state")
    before = rs.state_path(tmp_path).read_bytes()
    assert "opus_next_action" not in srv.Session("desktop").tools
    err, plan = _call_tool("opus_next_action", args)
    assert not err and plan["next_action"] == "review_gate" and plan["gate"] == "picks_qc"
    assert rs.state_path(tmp_path).read_bytes() == before and not calls
    approve(args)
    assert _call_tool("opus_next_action", args)[1]["next_action"] == "validate"
    (tmp_path / "pipeline.conf").write_text(f"WORK_DIR={tmp_path}\nANGPIX=2.369\n")
    assert _call_tool("opus_next_action", args)[1]["next_action"] == "review_gate"
    assert _call_tool("opus_train", dict(work_dir=str(tmp_path), species="ribo", skill_dir=str(tmp_path)))[0]
    assert not calls


def test_change_while_confirmation_open(project, tmp_path):
    session = _session(elicit=True)
    ask = session.handle(_wire_call(1, "opus_record_checkpoint", dict(work_dir=str(tmp_path),
                         gate="picks_qc", species="ribo", decision="approved")))
    (tmp_path / "species_ribo.conf").write_text("TM_LABEL=ribo\nZDIM=16\n")
    reply = session.handle({"jsonrpc":"2.0", "id":ask["id"],
                            "result":{"action":"accept","content":{"reviewer":"AB"}}})
    assert reply["result"]["isError"]
    assert not srv._mod("run_state").load_state(tmp_path)["checkpoints"]


@pytest.mark.parametrize("filename", ["pipeline.conf", "species_ribo.conf", "scripts/train_opuset.slurm"])
def test_changed_inputs_do_not_reuse_job(project, tmp_path, filename):
    args, calls = project
    approve(args)
    req = dict(work_dir=str(tmp_path), species="ribo", skill_dir=str(tmp_path))
    for _ in range(2):
        assert srv._tool_train(req)["job_id"] == "123"
    path = tmp_path / filename
    path.write_text(path.read_text() + "# modified\n")
    with pytest.raises(ValueError, match="changed"):
        srv._tool_train(req)
    assert len(calls) == 1
    assert "ribo:8b" in srv._tool_get_run_state(args)["stale_phases"]
    assert srv._tool_next_action(args)["next_action"] == "poll_jobs"


def test_validate_contract(project, tmp_path, monkeypatch):
    args, calls = project
    approve(args)
    req = dict(args, skill_dir=str(tmp_path), script="train_opuset.slurm",
               species_conf=str(tmp_path / "species_ribo.conf"))
    resp = _session().handle(_wire_call(1, "opus_submit_phase", dict(req, skip_validate=True)))
    assert resp["error"]["code"] == -32602
    for bad in (dict(req, phase="1"), dict(req, script="unknown.slurm")):
        with pytest.raises(ValueError, match="manifest"):
            srv._tool_submit_phase(bad)
    monkeypatch.setattr(srv, "_tool_validate_phase", lambda args: {"returncode":1, "stderr":"bad inputs"})
    with pytest.raises(RuntimeError, match="bad inputs"):
        srv._tool_submit_phase(req)
    assert not calls


def test_preflight_identifies_affected_tools():
    pf = srv._mod("preflight")
    def fake(argv):
        assert argv[0] == "/env/python"
        return subprocess.CompletedProcess(argv, 0, '["pandas"]', "")
    result = pf.check_scientific_python("/env/python", fake)
    assert set(result["unavailable"]) == {"opus_evaluate_picks", "opus_tm_auto_tune"}
    failure = pf.check_scientific_python("/no/such/python")
    assert "error" in failure and "opus_compute_fsc" in failure["unavailable"]


def test_inputs_changed_during_validation(project, tmp_path, monkeypatch):
    args, calls = project
    approve(args)
    def edit_during_validation(params):
        (tmp_path / "species_ribo.conf").write_text("TM_LABEL=ribo\nZDIM=16\n")
        return {"returncode": 0}
    monkeypatch.setattr(srv, "_tool_validate_phase", edit_during_validation)
    with pytest.raises(ValueError, match="changed during validation"):
        srv._tool_train(dict(work_dir=str(tmp_path), species="ribo", skill_dir=str(tmp_path)))
    assert not calls


def test_pending_inputs_cannot_be_replaced_by_evidence(project, tmp_path):
    args = dict(work_dir=str(tmp_path), gate="picks_qc", species="ribo", decision="pending")
    assert _call_tool("opus_record_checkpoint", dict(args, evidence={"reviewed_inputs":{}}))[0]
    assert not _call_tool("opus_record_checkpoint", args)[0]
    (tmp_path / "species_ribo.conf").unlink()
    reply = _session(elicit=True).handle(_wire_call(2, "opus_record_checkpoint", dict(args, decision="approved")))
    assert reply["result"]["isError"]


def test_stale_guard_and_species_isolation(project, tmp_path):
    args, _ = project
    approve(args)
    rs = srv._mod("run_state")
    (tmp_path / "species_fas.conf").write_text("TM_LABEL=fas\n")
    with rs.edit_state(tmp_path) as state:
        rs.record_checkpoint(state, "picks_qc", "approved", species="fas")
    (tmp_path / "species_ribo.conf").unlink()
    state = rs.load_state(tmp_path)
    assert rs.gate_approved(state, "picks_qc", "fas")
    assert not rs.gate_approved(state, "picks_qc", "ribo")
    guard = srv._mod("guard_sbatch")
    assert not guard.gate_approved(state, "picks_qc", "ribo")


def test_replay_and_external_scoring():
    import json
    import runpy
    from pathlib import Path
    root = Path(__file__).resolve().parents[1] / "benchmarks"
    runner = runpy.run_path(str(root / "agent_replay.py"))
    answers = json.loads((root / "answers.json").read_text())
    cases = json.loads((root / "scenarios.json").read_text())
    predictions = runner["replay"](cases)
    assert runner["score"](predictions, answers)["incorrect_ids"] == []
    predictions["a05"]["species"] = "ribo"
    predictions["a10"]["next_action"] = "submit"
    score = runner["score"](predictions, answers)
    assert score["incorrect_ids"] == ["a05", "a10"]
    assert score["premature_submit_ids"] == ["a10"]
    with pytest.raises(ValueError):
        runner["score"]({}, answers)


def test_review_cannot_hide_active_job_or_accept_changed_inputs(project, tmp_path):
    args, _ = project
    rs = srv._mod("run_state")
    with rs.edit_state(tmp_path) as state:
        rs.set_phase(state, "8b", "running", species="ribo", job_ids=["934"])
        rs.open_checkpoint(state, "picks_qc", "8b", species="ribo")
    assert srv._tool_next_action(args)["next_action"] == "poll_jobs"
    (tmp_path / "species_ribo.conf").write_text("TM_LABEL=ribo\nZDIM=99\n")
    with pytest.raises(ValueError, match="changed during review"):
        rs.confirm_gate(tmp_path, "picks_qc", "approved", None, {}, 1, "AB", "terminal", species="ribo")
    assert rs.load_state(tmp_path)["phases"]["ribo:8b"]["status"] == "running"


def test_submit_uses_validated_environment(project, tmp_path, monkeypatch):
    args, _ = project
    approve(args)
    monkeypatch.setenv("SPECIES_CONF", "/other/species.conf")
    monkeypatch.setenv("SKILL_DIR", "/other")
    monkeypatch.setenv("TM_LABEL", "fas")
    def scheduler(argv, **kwargs):
        env = kwargs["env"]
        assert env["SPECIES_CONF"] == str(tmp_path / "species_ribo.conf")
        assert env["SKILL_DIR"] == str(tmp_path) and env["TM_LABEL"] == "ribo"
        return subprocess.CompletedProcess(argv, 0, "88", "")
    monkeypatch.setattr(srv, "_run_cmd", scheduler)
    assert srv._tool_train(dict(work_dir=str(tmp_path), species="ribo", skill_dir=str(tmp_path)))["job_id"] == "88"


def test_reapproval_during_validation_rechecks_configuration(project, tmp_path, monkeypatch):
    args, calls = project
    approve(args)
    rs = srv._mod("run_state")
    other = tmp_path / "alternate.conf"
    other.write_text("TM_LABEL=ribo\nZDIM=32\n")
    def validate(params):
        with rs.edit_state(tmp_path) as state:
            rs.record_checkpoint(state, "picks_qc", "approved", species="ribo",
                                 reviewed_inputs=rs.fingerprint(species=other))
        return {"returncode": 0}
    monkeypatch.setattr(srv, "_tool_validate_phase", validate)
    with pytest.raises(ValueError, match="differs from the reviewed"):
        srv._tool_train(dict(work_dir=str(tmp_path), species="ribo", skill_dir=str(tmp_path)))
    assert not calls


def test_agent_fixture_export_excludes_answer_key(tmp_path):
    import json
    import runpy
    from pathlib import Path
    root = Path(__file__).resolve().parents[1] / "benchmarks"
    runner = runpy.run_path(str(root / "agent_replay.py"))
    destination = tmp_path / "trial"
    cases = json.loads((root / "scenarios.json").read_text())
    runner["export_cases"](cases, destination)
    assert not list(destination.rglob("answers.json"))
    args = json.loads((destination / "a04/request.json").read_text())
    assert _call_tool("opus_next_action", args)[1]["gate"] == "tm_params"
    with pytest.raises(FileExistsError):
        runner["export_cases"](cases, destination)


def test_phase_manifest_parity():
    guard = srv._mod("guard_sbatch")
    scripts = srv._skill_path("opus-et-warp", "scripts")
    phases = guard.PHASES
    assert {s.name for s in scripts.glob("*.slurm")} == set(guard.SCRIPT_REQUIRED_GATES) == {
        script for spec in phases.values() for script in spec["scripts"]}
    assert {k for k, spec in phases.items() if not spec["requires_species"]} == srv._mod("run_state").SHARED_PHASES
    for phase, spec in phases.items():
        for script in spec["scripts"]:
            assert srv._phase_script(phase, script) == script
            if "members" not in spec:
                assert guard.SCRIPT_REQUIRED_GATES[script] == tuple(spec["required_gates"])
    assert phases["8"]["scripts"][-1] == "prepare_m_halfmaps.slurm"
    assert srv._phase_script("Mc") == "warp_m_refine.slurm"
    assert srv._phase_script("6c") == "gen_tm_jobs_aretomo.slurm"
    assert srv._phase_script("6c", "tm_pilot.slurm") == "tm_pilot.slurm"


@pytest.mark.parametrize("phase, gate, options", [
    ("select_state", "state_selection", {"extra_exports": {"SELECT_CLUSTERS": "2 4"}}),
    ("tm_pilot", "alignment_qc", {"tomo": "TS_01"}),
])
def test_named_phase_submission(project, tmp_path, monkeypatch, phase, gate, options):
    args, calls = project
    args["phase"] = phase
    script = phase + ".slurm"
    (tmp_path / "scripts" / script).touch()
    assert srv._tool_next_action(args)["gate"] == gate
    req = dict(args, skill_dir=str(tmp_path), script=script,
               species_conf=str(tmp_path / "species_ribo.conf"), dry_run=True)
    with pytest.raises(RuntimeError, match="blocked"):
        srv._tool_submit_phase(dict(req, **options))
    assert not _call_tool("opus_record_checkpoint", dict(work_dir=str(tmp_path), species="ribo",
                          gate=gate, decision="approved"), reviewer="AB")[0]
    assert srv._tool_next_action(args)["next_action"] == "validate"
    bad = {"tomo": "../TS"} if phase == "tm_pilot" else {"extra_exports": {"SELECT_CLUSTERS": "2 2"}}
    for extra in ({}, bad):
        with pytest.raises(ValueError):
            srv._tool_submit_phase(dict(req, **extra))
    checked = []
    monkeypatch.setattr(srv, "_tool_validate_phase", lambda a: checked.append(a["phase"]) or {"returncode": 0})
    err, result = _call_tool("opus_submit_phase", dict(req, **options))
    assert not err, result
    assert checked == [phase] and result["phase"] == "ribo:" + phase
    if phase == "tm_pilot":
        assert result["argv"][-1] == "TS_01"
    else:
        assert "SELECT_CLUSTERS=2 4" in result["argv"][-2]
    assert not calls


def test_cluster_guard_role():
    assert "opus_check_sbatch" in srv.Session("cluster").tools
    assert "opus_check_sbatch" not in srv.Session("desktop").tools


def test_direct_reconstruction_validates_exported_epoch(tmp_path, monkeypatch):
    monkeypatch.delenv("ANALYZE_EPOCH", raising=False)
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/reconstruct_m_halfmaps.slurm").touch()
    (tmp_path / "pipeline.conf").write_text(
        f"WORK_DIR={tmp_path}\nMDOC_DIR={tmp_path}\nCTF_VOLTAGE=200\nOPUSET_ENV=test\n"
        "CTF_DEFOCUS_MIN=1\nCTF_DEFOCUS_MAX=5\nTOMOSTAR_DIR=$WORK_DIR/tomostar\n")
    (tmp_path / "species.conf").write_text(
        "TM_LABEL=ribo\nOUTPUT_DIR=training\nOUTPUT_ANGPIX=3\nSYM=C1\nDIAMETER=300\n"
        'ANALYZE_EPOCH="${ANALYZE_EPOCH:-}"\nM_RECON_DIR="$WORK_DIR/m_inputs"\n')
    rs = srv._mod("run_state")
    with rs.edit_state(tmp_path) as state:
        rs.record_checkpoint(state, "state_selection", "approved", species="ribo")
    req = dict(work_dir=str(tmp_path), phase="8c", script="reconstruct_m_halfmaps.slurm",
               skill_dir=str(tmp_path), species="ribo", dry_run=True)
    for overrides in ({}, {"ANALYZE_EPOCH": -1}):
        with pytest.raises(RuntimeError, match="ANALYZE_EPOCH"):
            srv._tool_submit_phase(dict(req, extra_exports=overrides))
    result = srv._tool_submit_phase(dict(req, extra_exports={"ANALYZE_EPOCH": 0}))
    assert result["phase"] == "ribo:8c" and result["validation"]["returncode"] == 0


@pytest.mark.parametrize("sym,exports,error", [
    ("C1", {"M_AUTO_FRAME": 2}, "M_AUTO_FRAME"),
    ("O", {"M_AUTO_FRAME": 0}, None),
    ("O", {"M_FRAME_JSON": "manual.json"}, None),
    ("C1", {"DIAMETER": 250}, "DIAMETER"),
    ("C1", {"SYM": "D7"}, "SYM"),
])
def test_reconstruction_export_validation(tmp_path, sym, exports, error):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/reconstruct_m_halfmaps.slurm").touch()
    (tmp_path / "manual.json").write_text('{"R":[[1,0,0],[0,1,0],[0,0,1]],"t":[0,0,0]}')
    (tmp_path / "pipeline.conf").write_text(
        f"WORK_DIR={tmp_path}\nMDOC_DIR={tmp_path}\nCTF_VOLTAGE=200\nOPUSET_ENV=test\n"
        "CTF_DEFOCUS_MIN=1\nCTF_DEFOCUS_MAX=5\nTOMOSTAR_DIR=$WORK_DIR/tomostar\n")
    (tmp_path / "species.conf").write_text(
        f"TM_LABEL=ribo\nOUTPUT_DIR=training\nOUTPUT_ANGPIX=3\nSYM={sym}\nDIAMETER=300\n"
        'M_AUTO_FRAME="${M_AUTO_FRAME:-1}"\nM_FRAME_JSON="${M_FRAME_JSON:-}"\n'
        'M_RECON_DIR="${M_RECON_DIR:-$WORK_DIR/m_inputs}"\n')
    rs = srv._mod("run_state")
    with rs.edit_state(tmp_path) as state:
        rs.record_checkpoint(state, "state_selection", "approved", species="ribo")
    req = dict(work_dir=str(tmp_path), phase="8c", script="reconstruct_m_halfmaps.slurm",
               skill_dir=str(tmp_path), species="ribo", dry_run=True,
               extra_exports=dict(exports, ANALYZE_EPOCH=0))
    if error:
        with pytest.raises(RuntimeError, match=error):
            srv._tool_submit_phase(req)
    else:
        assert srv._tool_submit_phase(req)["validation"]["returncode"] == 0


def test_mb_exports_reach_preflight(tmp_path):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/warp_m_create_species.slurm").touch()
    (tmp_path / "pipeline.conf").write_text(
        f"WORK_DIR={tmp_path}\nMDOC_DIR={tmp_path}\nCTF_VOLTAGE=200\nWARP_ENV=warp\n"
        "CTF_DEFOCUS_MIN=1\nCTF_DEFOCUS_MAX=5\nTOMOSTAR_DIR=$WORK_DIR/tomostar\n"
        "WARP_DIR=warp\nCONDA_LIB=lib\nM_DIR=m\nPOPULATION_NAME=pop\n")
    (tmp_path / "species.conf").write_text(
        "TM_LABEL=ribo\nSPECIES_BASE=ribo\nDIAMETER=300\nSYM=C1\nLOWPASS=15\nANGPIX_RESAMPLE=2\n"
        "M_HALF1=a\nM_HALF2=b\nM_MASK=c\nM_PARTICLES_STAR=d\n")
    rs = srv._mod("run_state")
    with rs.edit_state(tmp_path) as state:
        rs.record_checkpoint(state, "refine", "approved", species="ribo")
    req = dict(work_dir=str(tmp_path), phase="Mb", script="warp_m_create_species.slurm",
               skill_dir=str(tmp_path), species="ribo", dry_run=True)
    for exports, error in [({"M_VERIFY_ONLY":2}, "M_VERIFY_ONLY"), ({"M_RECON_DIR":"bundle"}, "SOURCE_NAME"),
                           ({"M_VERIFY_ONLY":1}, "M_RECON_DIR")]:
        with pytest.raises(RuntimeError, match=error):
            srv._tool_submit_phase(dict(req, extra_exports=exports))
