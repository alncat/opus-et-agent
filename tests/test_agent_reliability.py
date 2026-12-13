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
