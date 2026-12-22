"""Tests for the OPUS-ET plugin MCP stdio server (.agents/plugins/opus-et/scripts/mcp_server.py)."""
from __future__ import annotations

import importlib.util
import json
import os
import pickle
import subprocess
import sys
from pathlib import Path

import mrcfile
import numpy as np
import pandas as pd
import pytest
import starfile

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_DIR = ROOT / ".agents" / "plugins" / "opus-et"
SERVER_SCRIPT = PLUGIN_DIR / "scripts" / "mcp_server.py"


def _load_server():
    spec = importlib.util.spec_from_file_location("opus_et_mcp_server", SERVER_SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


srv = _load_server()


def _session(*, elicit=False):
    session = srv.Session()
    session.handle(_initialize("2025-06-18", {"elicitation": {}} if elicit else {}))
    session.handle(READY)
    return session


def _call_tool(name: str, arguments: dict, *, reviewer=None):
    session = _session(elicit=reviewer is not None)
    resp = session.handle({
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments},
    })
    if reviewer is not None:
        assert resp["method"] == "elicitation/create"
        resp = session.handle({"jsonrpc": "2.0", "id": resp["id"], "result": {
            "action": "accept", "content": {"reviewer": reviewer}}})
    assert resp is not None
    assert "result" in resp, resp
    result = resp["result"]
    payload = json.loads(result["content"][0]["text"])
    return result["isError"], payload


def test_initialize_and_tools_list():
    session = srv.Session()
    init = session.handle(_initialize("2025-03-26"))
    assert init["result"]["protocolVersion"] == "2025-03-26"
    assert init["result"]["serverInfo"]["name"] == "opus-et"
    assert "tools" in init["result"]["capabilities"]

    # Notification produces no response
    assert session.handle(READY) is None

    listed = session.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    names = {t["name"] for t in listed["result"]["tools"]}
    expected = {
        "opus_preflight",
        "opus_get_run_state",
        "opus_next_action",
        "opus_open_checkpoint",
        "opus_record_checkpoint",
        "opus_exclude_tomostar",
        "opus_validate_phase",
        "opus_extract_config",
        "opus_compute_fsc",
        "opus_gen_gallery_cxc",
        "opus_gen_artiax_scene",
        "opus_check_sbatch",
        "opus_diagnose_job",
        "opus_submit_phase",
        "opus_poll_jobs",
        "opus_tm_auto_tune",
        "opus_check_geometry",
        "opus_evaluate_picks",
        "opus_train",
        "opus_analyze",
    }
    assert expected == names


def test_run_state_checkpoint_and_sbatch_guard_flow(tmp_path):
    # Initialize + open Gate 1 checkpoint
    err, res = _call_tool("opus_open_checkpoint", {
        "work_dir": str(tmp_path),
        "gate": "alignment_qc",
        "next_phase": "6",
    })
    assert not err
    assert res["status"] == "checkpoint"
    assert res["gate_approvals"]["alignment_qc"] is False

    # Pre-check sbatch should DENY before approval
    err, guard_res = _call_tool("opus_check_sbatch", {
        "work_dir": str(tmp_path),
        "command_line": "sbatch opus-et-warp/scripts/gen_template_from_mrc.slurm",
    })
    assert not err
    assert guard_res["decision"] == "deny"
    assert "alignment_qc" in guard_res["reason"]

    # Record Gate 1 approval + exclude a bad tilt series
    err, rec = _call_tool("opus_record_checkpoint", {
        "work_dir": str(tmp_path),
        "gate": "alignment_qc",
        "decision": "approved",
        "next_phase": "6",
        "evidence": {"kept": ["TS_001.tomostar"]},
    }, reviewer="Test Scientist")
    assert not err
    assert rec["gate_approvals"]["alignment_qc"] is True

    err, excl = _call_tool("opus_exclude_tomostar", {
        "work_dir": str(tmp_path),
        "ts_name": "TS_099.tomostar",
    })
    assert not err
    assert excl["excluded_tomostar"] == ["TS_099.tomostar"]

    # Now sbatch check passes
    err, guard_ok = _call_tool("opus_check_sbatch", {
        "work_dir": str(tmp_path),
        "command_line": "sbatch opus-et-warp/scripts/gen_template_from_mrc.slurm",
    })
    assert not err
    assert guard_ok["decision"] == "allow"
    assert guard_ok["execution_host"] == srv.HOST

    # Read back full state
    err, state_res = _call_tool("opus_get_run_state", {"work_dir": str(tmp_path)})
    assert not err
    assert state_res["state"]["phases"]["6"]["status"] == "ready"
    assert state_res["state"]["excluded_tomostar"] == ["TS_099.tomostar"]


def test_extract_config_tool(tmp_path):
    cfg_path = tmp_path / "config.pkl"
    with open(cfg_path, "wb") as fh:
        pickle.dump(
            {
                "lattice_args": {"D": 65},
                "model_args": {"Apix": 3.92, "zdim": 8},
                "dataset_args": {
                    "downfrac": 0.5,
                    "particles": "ribo.star",
                    "poses": "pose.pkl",
                },
            },
            fh,
        )
    err, res = _call_tool("opus_extract_config", {"config_path": str(cfg_path)})
    assert not err
    assert res["effective_box_size"] == 64
    assert res["original_Apix"] == pytest.approx(1.96)
    assert res["zdim"] == 8


def test_validate_phase_config_only_tool(tmp_path):
    pipe = ROOT / "opus-et-warp" / "pipeline.example.conf"
    spec = ROOT / "opus-et-warp" / "species.example.conf"
    err, res = _call_tool("opus_validate_phase", {
        "config_only": True,
        "pipeline_conf": str(pipe),
        "species_conf": str(spec),
        "work_dir": str(tmp_path),
    })
    assert not err
    assert isinstance(res["report"], dict)
    assert "checks" in res["report"]


def test_visualization_and_fsc_tools(tmp_path):
    # 1. Gallery .cxc
    maps_dir = tmp_path / "maps"
    maps_dir.mkdir()
    (maps_dir / "vol_1.mrc").write_bytes(b"")
    (maps_dir / "vol_2.mrc").write_bytes(b"")
    gallery_cxc = tmp_path / "gallery.cxc"
    err, gal = _call_tool("opus_gen_gallery_cxc", {
        "maps_dir": str(maps_dir),
        "out": str(gallery_cxc),
        "columns": 2,
    })
    assert not err
    assert gallery_cxc.is_file()
    assert "2 maps" in gal["stdout"]

    # 2. ArtiaX scene .cxc
    star = tmp_path / "picks.star"
    starfile.write(
        pd.DataFrame({
            "rlnMicrographName": ["TS_001.tomostar"],
            "rlnCoordinateX": [10.0],
            "rlnCoordinateY": [12.0],
            "rlnCoordinateZ": [14.0],
            "rlnAngleRot": [0.0],
            "rlnAngleTilt": [0.0],
            "rlnAnglePsi": [0.0],
        }),
        star,
        overwrite=True,
    )
    scene_cxc = tmp_path / "scene.cxc"
    err, scene = _call_tool("opus_gen_artiax_scene", {
        "star": str(star),
        "tomogram": "TS_001.mrc",
        "map_path": "ref.mrc",
        "coords_angpix": 7.84,
        "out_cxc": str(scene_cxc),
    })
    assert not err
    assert scene_cxc.is_file()
    assert "1 particles" in scene["stdout"]

    # 3. Diagnostic FSC between two noisy synthetic half-maps
    rng = np.random.default_rng(0)
    vol = np.zeros((16, 16, 16), dtype=np.float32)
    vol[5:11, 5:11, 5:11] = 1.0
    h1 = tmp_path / "h1.mrc"
    h2 = tmp_path / "h2.mrc"
    with mrcfile.new(h1, overwrite=True) as m:
        m.set_data((vol + 0.05 * rng.standard_normal(vol.shape)).astype(np.float32))
    with mrcfile.new(h2, overwrite=True) as m:
        m.set_data((vol + 0.05 * rng.standard_normal(vol.shape)).astype(np.float32))
    fsc_prefix = tmp_path / "gate4"
    err, fsc = _call_tool("opus_compute_fsc", {
        "half1": str(h1),
        "half2": str(h2),
        "apix": 4.0,
        "out_prefix": str(fsc_prefix),
        "phase_randomize": False,
    })
    assert not err
    assert Path(fsc["tsv"]).is_file()
    assert Path(fsc["png"]).is_file()
    assert "FSC=0.143" in fsc["stdout"]
    assert "diagnostic" in fsc["stdout"].lower()
    assert "diagnostic" in srv.Session("cluster").tools["opus_compute_fsc"]["description"].lower()


def test_unknown_tool_and_error_handling(tmp_path):
    resp = _session().handle({
        "jsonrpc": "2.0",
        "id": 9,
        "method": "tools/call",
        "params": {"name": "no_such_tool", "arguments": {}},
    })
    assert resp["error"]["code"] == -32602

    err, payload = _call_tool("opus_get_run_state", {"work_dir": str(tmp_path / "missing")})
    assert err is True
    assert "error" in payload


def test_stdio_transport_end_to_end_with_system_python3():
    """Verify the exact command configured in mcp_config.json runs under bare python3."""
    messages = "\n".join([
        json.dumps(dict(_initialize("2024-11-05"), id=1)),
        json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
        json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping"}),
        json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/list"}),
    ]) + "\n"
    env = os.environ.copy()
    env["PLUGIN_ROOT"] = str(PLUGIN_DIR)
    proc = subprocess.run(
        ["python3", str(SERVER_SCRIPT)],
        cwd=PLUGIN_DIR,
        env=env,
        input=messages,
        text=True,
        capture_output=True,
        check=True,
    )
    lines = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
    assert [m["id"] for m in lines] == [1, 2, 3]
    assert lines[0]["result"]["serverInfo"]["name"] == "opus-et"
    assert lines[1]["result"] == {}
    assert {tool["name"] for tool in lines[2]["result"]["tools"]} == set(srv.HANDLERS)


@pytest.mark.parametrize("name, extra", [
    ("opus_open_checkpoint", {"gate": "setup", "next_phase": "1"}),
    ("opus_record_checkpoint", {"gate": "setup", "decision": "approved"}),
    ("opus_exclude_tomostar", {"ts_name": "TS_010"}),
    ("opus_preflight", {}),
])
def test_copied_state_cannot_write_to_another_project(tmp_path, monkeypatch, name, extra):
    a, b = tmp_path / "A", tmp_path / "B"
    a.mkdir()
    b.mkdir()
    rs = srv._mod("run_state")
    rs.init_state(str(a))
    original = rs.state_path(a).read_bytes()
    rs.state_path(b).write_bytes(original)
    monkeypatch.setattr(srv._mod("preflight"), "probe",
                        lambda known: {"environment": {}, "cluster": {}, "missing": []})
    error, data = _call_tool(name, {"work_dir": str(b), **extra})
    assert error and str(a) in data["error"] and str(b) in data["error"]
    assert rs.state_path(a).read_bytes() == rs.state_path(b).read_bytes() == original


@pytest.mark.parametrize("name, args", [
    ("opus_get_run_state", {"create_if_missing": "false"}),
    ("opus_get_run_state", {"create_if_missing": True, "extra": 1}),
    ("opus_open_checkpoint", {"gate": "setup"}),
    ("opus_open_checkpoint", {"gate": "unknown", "next_phase": "1"}),
    ("opus_record_checkpoint", {"gate": "setup", "decision": "approved", "evidence": []}),
    ("opus_preflight", None),
    ("opus_preflight", []),
    ("opus_compute_fsc", {"half1": "a", "half2": "b", "apix": True, "out_prefix": "out"}),
    ("opus_gen_gallery_cxc", {"maps_dir": "m", "out": "o", "columns": 1.5}),
])
def test_invalid_schema_arguments_never_reach_handler(tmp_path, name, args, monkeypatch):
    if name.startswith(("opus_get_", "opus_open_", "opus_record_")):
        args = {"work_dir": str(tmp_path), **args}
    monkeypatch.setitem(srv.HANDLERS, name, lambda _: pytest.fail("handler ran"))
    response = _session().handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                                   "params": {"name": name, "arguments": args}})
    assert response["error"]["code"] == -32602
    assert not (tmp_path / ".opus_run_state.json").exists()


def test_release_bundle_runs_state_and_scientific_tools_over_stdio(tmp_path):
    import zipfile

    archive = tmp_path / "opus-et.zip"
    subprocess.run([sys.executable, str(ROOT / "tools/build_antigravity_plugin.py"), str(archive)],
                   cwd=tmp_path, check=True)
    plugin = tmp_path / "installed" / "opus-et"
    with zipfile.ZipFile(archive) as bundle:
        bundle.extractall(plugin)
    for skill in PLUGIN_DIR.joinpath("skills").iterdir():
        assert (plugin / "skills" / skill.name / "SKILL.md").is_file()
    assert (plugin / "rules/AGENTS.md").is_file()

    config = tmp_path / "config.pkl"
    config.write_bytes(pickle.dumps({
        "lattice_args": {"D": np.int32(65)}, "model_args": {"Apix": np.float32(4), "zdim": 8},
        "dataset_args": {"downfrac": 0.5, "particles": "p.star", "poses": "pose.pkl"},
    }))
    calls = [("opus_get_run_state", {"work_dir": str(tmp_path), "create_if_missing": True}),
             ("opus_extract_config", {"config_path": str(config)}),
             ("opus_next_action", {"work_dir": str(tmp_path), "phase": "select_state", "species": "ribo"})]
    wire = json.dumps(_initialize("2025-06-18")) + "\n" + json.dumps(READY) + "\n"
    wire += "".join(json.dumps({"jsonrpc": "2.0", "id": i, "method": "tools/call",
                               "params": {"name": name, "arguments": args}}) + "\n"
                   for i, (name, args) in enumerate(calls, 1))
    config_entry = json.loads((plugin / "mcp_config.json").read_text())["mcpServers"]["opus-et"]
    entry = config_entry["args"][0].replace("${PLUGIN_ROOT}", str(plugin))
    # -S excludes site packages in the MCP process. The explicitly chosen child interpreter has NumPy.
    proc = subprocess.run([config_entry["command"], "-S", entry], cwd=plugin, input=wire,
                          env={**os.environ, "PLUGIN_ROOT": str(plugin), "OPUS_ET_PYTHON": sys.executable},
                          text=True, capture_output=True, check=True)
    replies = [json.loads(line)["result"] for line in proc.stdout.splitlines()[1:]]
    assert len(replies) == 3 and all(not reply["isError"] for reply in replies), replies
    state, cfg, plan = [json.loads(reply["content"][0]["text"]) for reply in replies]
    assert plan["phase"] == "ribo:select_state"
    assert state["state_path"] == str(tmp_path / ".opus_run_state.json")
    assert cfg["original_Apix"] == 2 and cfg["effective_box_size"] == 64


def _initialize(version, capabilities=None):
    return {"jsonrpc": "2.0", "id": 0, "method": "initialize",
            "params": {"protocolVersion": version, "capabilities": capabilities or {},
                       "clientInfo": {"name": "test", "version": "1"}}}


def _wire_call(i, name, args):
    return {"jsonrpc": "2.0", "id": i, "method": "tools/call",
            "params": {"name": name, "arguments": args}}


def _wire(messages, *argv):
    proc = subprocess.run([sys.executable, str(SERVER_SCRIPT), *argv],
                          input="".join(json.dumps(m) + "\n" for m in messages),
                          capture_output=True, text=True, check=True)
    return [json.loads(line) for line in proc.stdout.splitlines()]


READY = {"jsonrpc": "2.0", "method": "notifications/initialized"}


def test_negotiated_batch_and_notifications():
    ping = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
    notice = {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 99}}
    messages = [_initialize("2025-03-26"), READY, [ping, notice, dict(ping, id=2)], [notice], []]
    init, batch, empty_error = _wire(messages)
    assert init["result"]["protocolVersion"] == "2025-03-26"
    assert [r["id"] for r in batch] == [1, 2]
    assert empty_error["error"]["code"] == -32600
    assert "error" in _wire([_initialize("2025-06-18"), READY, [ping]])[-1]


def test_desktop_cannot_probe_cluster_or_mutate_its_state(tmp_path):
    import socket
    init, listing, denied = _wire([_initialize("2025-06-18"), READY,
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        _wire_call(2, "opus_preflight", {"work_dir": str(tmp_path)})], "--role", "desktop")
    assert socket.gethostname() in init["result"]["instructions"]
    assert "opus_preflight" not in {t["name"] for t in listing["result"]["tools"]}
    assert "error" in denied
    assert not (tmp_path / ".opus_run_state.json").exists()


def test_unconfirmed_stale_and_cancelled_reviews_do_not_write(tmp_path):
    rs = srv._mod("run_state")
    session = _session(elicit=True)
    args = {"gate": "setup", "decision": "approved", "work_dir": str(tmp_path), "next_phase": "1"}
    q = _wire_call(2, "opus_record_checkpoint", args)
    unconfirmed = _session().handle(q)
    assert unconfirmed["result"]["isError"]
    assert not rs.state_path(tmp_path).exists()

    for result in ({"action": "decline"}, {"action": "cancel"}, {"action": "accept", "content": {}}):
        ask = session.handle(q)
        assert ask["method"] == "elicitation/create" and str(tmp_path) in ask["params"]["message"]
        response = session.handle({"jsonrpc": "2.0", "id": ask["id"], "result": result})
        assert response["result"]["isError"]
        assert not rs.state_path(tmp_path).exists()

    def accept(ask):
        return session.handle({"jsonrpc": "2.0", "id": ask["id"],
                               "result": {"action": "accept", "content": {"reviewer": "RB"}}})

    first = session.handle(q)
    second = session.handle(_wire_call(3, "opus_record_checkpoint", args))
    assert not accept(second)["result"]["isError"]
    assert accept(first)["result"]["isError"]
    assert accept(second) is None
    record, = rs.load_state(tmp_path)["checkpoints"]
    assert record["confirmation"]["reviewer"] == "RB"
    assert record["confirmation"]["channel"] == "mcp_elicitation"


def test_two_stdio_processes_preserve_both_series_lists(tmp_path):
    def write_series(label):
        messages = [_initialize("2025-06-18"), READY]
        messages.extend(_wire_call(i + 1, "opus_exclude_tomostar",
            {"work_dir": str(tmp_path), "ts_name": f"{label}{i}"}) for i in range(24))
        return _wire(messages, "--role", "cluster")
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(2) as pool:
        for responses in pool.map(write_series, ("A", "B")):
            assert all(not r["result"]["isError"] for r in responses[1:])
    state = srv._mod("run_state").load_state(tmp_path)
    assert set(state["excluded_tomostar"]) == {f"{k}{i}" for k in "AB" for i in range(24)}


def test_confirmation_form_displays_and_saves_pending_evidence(tmp_path):
    rs = srv._mod("run_state")
    with rs.edit_state(tmp_path) as state:
        rs.record_checkpoint(state, "setup", "pending", "1", voltage_kv=200)
    session = _session(elicit=True)
    form = session.handle(_wire_call(5, "opus_record_checkpoint", {
        "work_dir": str(tmp_path), "gate": "setup", "decision": "approved"}))
    detail = json.loads(form["params"]["message"].split("\n", 1)[1])
    assert detail["next_phase"] == "1" and detail["evidence"] == {"voltage_kv": 200}
    assert not rs.gate_approved(rs.load_state(tmp_path), "setup")
    response = session.handle({"jsonrpc": "2.0", "id": form["id"],
                               "result": {"action": "accept", "content": {"reviewer": "RB"}}})
    assert response["id"] == 5 and not response["result"]["isError"]
    saved = rs.load_state(tmp_path)
    assert saved["phases"]["1"]["status"] == "ready"
    assert saved["checkpoints"][-1]["voltage_kv"] == 200


def test_wrong_host_is_rejected_before_any_state_change(tmp_path):
    replies = _wire([_initialize("2025-06-18"), READY, _wire_call(2, "opus_exclude_tomostar", {
        "work_dir": str(tmp_path), "expected_host": "wrong-" + srv.HOST, "ts_name": "A"})])
    assert replies[-1]["result"]["isError"]
    assert not (tmp_path / ".opus_run_state.json").exists()


def test_diagnose_job_mcp_tool(tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "train_777.err").write_text(
        "PoseTracker.load failed: Input rotations have shape (100,3,3) expected (80,3,3)\n",
        encoding="utf-8",
    )
    err, res = _call_tool("opus_diagnose_job", {"work_dir": str(tmp_path), "job_id": "777"})
    assert not err
    assert res["status"] == "diagnosed"
    assert res["matches"][0]["rule_id"] == "stale_pose_pkl"
    assert res["safe_autofix"] is True


def test_submit_phase_and_poll_jobs_with_multispecies_isolation(tmp_path, monkeypatch):
    # Create a minimal fake skill dir with pipeline.conf pointing at tmp_path
    skill = tmp_path / "warp_skill"
    (skill / "scripts").mkdir(parents=True)
    (skill / "pipeline.conf").write_text(f'WORK_DIR="{tmp_path}"\n', encoding="utf-8")
    (skill / "scripts" / "train_opuset.slurm").write_text("#!/bin/bash\n", encoding="utf-8")
    spec_fas = skill / "species_fas.conf"
    spec_fas.write_text('TM_LABEL="fas"\n', encoding="utf-8")

    # Approve Gate 2 ONLY for ribo (not fas)
    err, _ = _call_tool("opus_record_checkpoint", {
        "work_dir": str(tmp_path), "gate": "picks_qc", "decision": "approved",
        "next_phase": "7", "species": "ribo",
    }, reviewer="ZL")
    assert not err

    # Submitting fas must be BLOCKED by guard_sbatch
    err, blocked = _call_tool("opus_submit_phase", {
        "work_dir": str(tmp_path),
        "phase": "8b",
        "script": "train_opuset.slurm",
        "skill_dir": str(skill),
        "species": "fas",
        "species_conf": str(spec_fas),
    })
    assert err is True
    assert "picks_qc" in blocked["error"] and "fas" in blocked["error"]

    # Approve Gate 2 for fas via reviewed elicitation
    err, rec = _call_tool("opus_record_checkpoint", {
        "work_dir": str(tmp_path), "gate": "picks_qc", "decision": "approved",
        "next_phase": "7", "species": "fas",
    }, reviewer="ZL")
    assert not err
    assert rec["species"] == "fas"
    assert rec["gate_approvals"]["picks_qc"] is True

    class _Proc:
        def __init__(self, stdout="", stderr="", returncode=0):
            self.stdout = stdout
            self.stderr = stderr
            self.returncode = returncode

    calls = []

    def fake_run(argv, *, cwd=None, env=None, timeout=60):
        calls.append(argv)
        if argv[0] == "sbatch":
            return _Proc(stdout="54321\n")
        if argv[0] == "squeue":
            return _Proc(stdout="")  # job finished
        raise AssertionError(argv)

    monkeypatch.setattr(srv, "_run_cmd", fake_run)

    monkeypatch.setattr(srv, "_tool_validate_phase", lambda args: {"returncode": 0})
    # Dry run does not invoke sbatch or mutate phases
    err, dry = _call_tool("opus_submit_phase", {
        "work_dir": str(tmp_path),
        "phase": "8b",
        "script": "train_opuset.slurm",
        "skill_dir": str(skill),
        "species": "fas",
        "species_conf": str(spec_fas),
        "partition": "gpu",
        "gres": "gpu:4",
        "dry_run": True,
    })
    assert not err and dry["dry_run"] is True and not calls

    # Real submit records job_id under fas:8b
    err, sub = _call_tool("opus_submit_phase", {
        "work_dir": str(tmp_path),
        "phase": "8b",
        "script": "train_opuset.slurm",
        "skill_dir": str(skill),
        "species": "fas",
        "species_conf": str(spec_fas),
        "partition": "gpu",
        "gres": "gpu:4",
    })
    assert not err
    assert sub["job_id"] == "54321"
    assert sub["phase"] == "fas:8b"
    assert (tmp_path / "logs").is_dir()

    # Write a failing .err log for job 54321, then poll_jobs reconciles & diagnoses it
    (tmp_path / "logs" / "train_54321.err").write_text("CUDA out of memory\n", encoding="utf-8")
    err, polled = _call_tool("opus_poll_jobs", {"work_dir": str(tmp_path), "species": "fas"})
    assert not err
    assert polled["query_succeeded"] is True
    assert polled["newly_verifying"] == ["fas:8b"]
    assert polled["diagnostics"]["fas:8b"][0]["matches"][0]["rule_id"] == "cuda_oom"

    # Confirm state on disk reflects verifying + species_gates summary
    err, st = _call_tool("opus_get_run_state", {"work_dir": str(tmp_path), "species": "fas"})
    assert not err
    assert st["state"]["phases"]["fas:8b"]["status"] == "verifying"
    assert st["species_gates"]["ribo"]["picks_qc"] is True
    assert st["species_gates"]["fas"]["picks_qc"] is True


def test_poll_jobs_does_not_transition_when_squeue_fails(tmp_path, monkeypatch):
    rs = srv._mod("run_state")
    with rs.edit_state(tmp_path) as state:
        rs.set_phase(state, "5", "running", job_ids=["888"])

    class _FailProc:
        stdout = ""
        stderr = "slurm_load_jobs error: Unable to contact slurm controller"
        returncode = 1

    monkeypatch.setattr(srv, "_run_cmd", lambda *a, **kw: _FailProc())
    err, polled = _call_tool("opus_poll_jobs", {"work_dir": str(tmp_path)})
    assert not err
    assert polled["query_succeeded"] is False
    assert rs.load_state(tmp_path)["phases"]["5"]["status"] == "running"

@pytest.mark.parametrize("name,phase,script,settings,exports", [
    ("opus_train", "8b", "train_opuset.slurm", {"epochs": 8}, ["NUM_EPOCHS_OVERRIDE=8"]),
    ("opus_analyze", "analysis", "analyze_opuset.slurm", {"epoch": 0, "clusters": 12},
     ["ANALYZE_EPOCH_OVERRIDE=0", "ANALYZE_NUMK_OVERRIDE=12"]),
])
def test_scientific_job_tools(tmp_path, monkeypatch, name, phase, script, settings, exports):
    assert name in srv.Session("cluster").tools
    assert name not in srv.Session("desktop").tools
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / script).touch()
    (tmp_path / "pipeline.conf").write_text(f'WORK_DIR="{tmp_path}"\n')
    (tmp_path / "species_fas.conf").write_text("TM_LABEL=fas\n")
    rs = srv._mod("run_state")
    rs.init_state(tmp_path)
    args = dict(work_dir=str(tmp_path), skill_dir=str(tmp_path), species="fas", **settings)
    err, blocked = _call_tool(name, args)
    assert err and "picks_qc" in blocked["error"]
    with rs.edit_state(tmp_path) as state:
        rs.record_checkpoint(state, "picks_qc", "approved", species="fas")

    def validate(params):
        assert params["phase"] == phase
        assert params["species_conf"] == str(tmp_path / "species_fas.conf")
        return {"returncode": 0}
    monkeypatch.setattr(srv, "_tool_validate_phase", validate)
    calls = []
    def submit(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout="715", stderr="")
    monkeypatch.setattr(srv, "_run_cmd", submit)
    err, preview = _call_tool(name, dict(args, dry_run=True))
    assert not err and preview["dry_run"] and not calls
    for _ in range(2):
        err, result = _call_tool(name, args)
        assert not err and result["job_id"] == "715"
    assert len(calls) == 1 and calls[0][-1] == str(tmp_path / "scripts" / script)
    assert all(item in preview["command_line"] for item in exports)
    assert rs.load_state(tmp_path)["phases"]["fas:" + phase]["job_ids"] == ["715"]
    bad = dict(args, **{next(iter(settings)): -1})
    assert _call_tool(name, bad)[0]


def test_read_geometry_and_explicit_recompute(tmp_path, monkeypatch):
    args = {"work_dir": str(tmp_path)}
    err, missing = _call_tool("opus_check_geometry", args)
    assert not err and missing["status"] == "unavailable"
    folder = tmp_path / "gate1_qc/geometry"
    folder.mkdir(parents=True)
    summary = folder.parent / "geometry_metrics.tsv"
    summary.write_text("TS\tverdict\twarp_scale\twarp_r\tz_direct_r\tz_mirrored_r\ttilt0_scale\ttilt0_r\tproblems\n"
                       "A\tpass\t1.0\t0.75\t0.8\t0.1\t1.0\t0.7\t\n"
                       "B\tFAIL\t2.0\t0.3\t\t\t\t\tscale mismatch\n")
    png = folder / "A_geometry.png"
    png.write_bytes(b"preview")
    for ts in ("A", "B"):
        (folder / f"{ts}_geometry.json").write_text("{}")
    err, result = _call_tool("opus_check_geometry", args)
    assert not err and result["failed_series"] == ["B"]
    assert result["series"][0]["preview"] == str(png)
    assert result["series"][1]["warp_scale"] == 2 and result["series"][1]["problems"] == "scale mismatch"
    png.write_bytes(b"")
    err, result = _call_tool("opus_check_geometry", args)
    assert not err and result["failed_series"] == ["A", "B"]
    a = result["series"][0]
    assert a["numeric_verdict"] == "pass" and a["verdict"] == "FAIL"
    assert a["preview"] is None and "preview" in a["missing_artifacts"]

    # A recorded job failure persists even if the missing preview is supplied later.
    rows = summary.read_text().splitlines()
    rows[0] += "\tnumeric_verdict"
    rows[1] = rows[1].replace("\tpass\t", "\tFAIL\t") + "Missing preview\tpass"
    rows[2] += "\tFAIL"
    summary.write_text("\n".join(rows) + "\n")
    png.write_bytes(b"preview")
    err, result = _call_tool("opus_check_geometry", args)
    a = result["series"][0]
    assert not err and a["recorded_verdict"] == "FAIL" and a["numeric_verdict"] == "pass"
    assert a["verdict"] == "FAIL" and a["missing_artifacts"] == []
    assert not srv._mod("run_state").state_path(tmp_path).exists()
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/warp_geometry_qc.slurm").touch()
    (tmp_path / "pipeline.conf").write_text(f'WORK_DIR="{tmp_path}"\n')
    rs = srv._mod("run_state")
    rs.init_state(tmp_path)
    request = dict(args, action="submit", skill_dir=str(tmp_path), request_id="second")
    err, denied = _call_tool("opus_check_geometry", request)
    assert err and "setup" in denied["error"]
    with rs.edit_state(tmp_path) as state:
        rs.record_checkpoint(state, "setup", "approved")
    def validate(params):
        assert params["phase"] == "5c" and params["before_submit"]
        return {"returncode": 0}
    submitted = []
    def scheduler(argv, **kwargs):
        submitted.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout="527", stderr="")
    monkeypatch.setattr(srv, "_tool_validate_phase", validate)
    monkeypatch.setattr(srv, "_run_cmd", scheduler)
    for _ in range(2):
        err, job = _call_tool("opus_check_geometry", request)
        assert not err and job["phase"] == "5c" and job["job_id"] == "527"
    assert len(submitted) == 1 and job["script"] == "warp_geometry_qc.slurm"
    assert "opus_check_geometry" not in srv.Session("desktop").tools


def test_pick_evaluation_physical_units(tmp_path):
    cols = "data_particles\nloop_\n_rlnMicrographName\n_rlnCoordinateX\n_rlnCoordinateY\n_rlnCoordinateZ\n"
    (tmp_path / "candidate.star").write_text(cols + "_rlnScore\nA 10 0 0 0.9\nB 8 0 0 0.5\n")
    (tmp_path / "reference.star").write_text(cols + "A 20 0 0\n")
    args = dict(work_dir=str(tmp_path), candidate="candidate.star", reference="reference.star",
                radius_A=1, coords_angpix=2, ref_angpix=1, tomo="A")
    err, result = _call_tool("opus_evaluate_picks", args)
    assert not err and result["best"]["f1"] == 1 and result["n_candidate"] == 1
    assert _call_tool("opus_evaluate_picks", dict(args, radius_A=-1))[0]
    assert _call_tool("opus_evaluate_picks", dict(args, tomo="absent"))[0]

@pytest.mark.parametrize("bad", ["candidate", "reference"])
def test_evaluate_picks_rejects_zero_star_pixel_size(tmp_path, bad):
    header = "data_particles\nloop_\n_rlnMicrographName\n_rlnCoordinateX\n_rlnCoordinateY\n_rlnCoordinateZ\n_rlnPixelSize\n_rlnScore\n"
    for kind in ("candidate", "reference"):
        (tmp_path / kind).write_text(header + f"A 100 0 0 {0 if kind == bad else 1} 0.9\n")
    err, result = _call_tool("opus_evaluate_picks", dict(work_dir=str(tmp_path), candidate="candidate",
                                                        reference="reference", radius_A=1))
    assert err and "pixel size" in result["error"]
