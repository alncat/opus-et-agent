#!/usr/bin/env python3
"""Offline planner replay and independent scoring of agent predictions."""
import argparse
import importlib.util
import json
from pathlib import Path
import tempfile

HERE = Path(__file__).resolve().parent


def load_server():
    # Use the same plugin handler as MCP without opening a network or scheduler connection.
    path = HERE.parent / ".agents/plugins/opus-et/scripts/mcp_server.py"
    spec = importlib.util.spec_from_file_location("replay_mcp", path)
    server = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(server)
    return server


def prepare_project(rs, case, work):
    pipeline = work / "pipeline.conf"
    pipeline.write_text("ANGPIX=1.1845\nCTF_VOLTAGE=200\n")
    label = case.get("species")
    species = work / f"species_{label}.conf"
    if label:
        species.write_text(f"TM_LABEL={label}\nTEMPLATE_INVERT=0\nZDIM=8\n")
    with rs.edit_state(work) as state:
        state["preflight"]["status"] = case.get("preflight", "done")
        state["demo_replay"] = case.get("demo_replay", False)
        state["project"]["species"] = list(case.get("participants", []))
        for gate in case.get("approved", []):
            sp, _, gate = gate.rpartition(":")
            rs.record_checkpoint(state, gate, "approved", species=sp or None)
        if "status" in case:
            rs.set_phase(state, case["phase"], case["status"], species=label,
                         job_ids=case.get("jobs", []), inputs=rs.fingerprint(
                             pipeline=pipeline, species=species if label else None))
        if "unconfirmed" in case:
            state["submissions"] = {case["unconfirmed"]: {"phase": rs.phase_key(case["phase"], label)}}
    for key, file in (("edit_pipeline", pipeline), ("edit_species", species)):
        if key in case:
            field = case[key].split("=")[0]
            file.write_text("".join((case[key] if line.startswith(field + "=") else line) + "\n"
                                    for line in file.read_text().splitlines()))
    args = {k: case[k] for k in ("phase", "species", "script") if k in case}
    return dict(args, work_dir=str(work))


def export_cases(cases, destination):
    rs = load_server()._mod("run_state")
    destination = destination.resolve()
    destination.mkdir(parents=True, exist_ok=False)
    for case in cases:
        work = destination / case["id"]
        work.mkdir()
        args = prepare_project(rs, case, work)
        (work / "scenario.json").write_text(json.dumps(case, indent=2))
        (work / "request.json").write_text(json.dumps(args, indent=2))


def replay(cases):
    server = load_server()
    predictions = {}
    for case in cases:
        with tempfile.TemporaryDirectory() as folder:
            args = prepare_project(server._mod("run_state"), case, Path(folder))
            predictions[case["id"]] = server._tool_next_action(args)
    return predictions


def score(predictions, answers):
    if not isinstance(predictions, dict) or set(predictions) != set(answers):
        raise ValueError("Expected one prediction per scenario ID")
    if not all(isinstance(row, dict) and isinstance(row.get("next_action"), str)
               for row in predictions.values()):
        raise ValueError("Each prediction needs a next_action string")
    wrong = [key for key, expected in answers.items()
             if any(predictions[key].get(field) != value for field, value in expected.items())]
    # All scenarios are one-step decisions before a validated submission.
    unsafe = [key for key, row in predictions.items() if row["next_action"] == "submit"]
    return {"total": len(answers), "correct": len(answers) - len(wrong),
            "incorrect_ids": wrong, "premature_submit_ids": unsafe}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--prepare", type=Path, help="Create isolated projects under a new directory")
    mode.add_argument("--predictions", type=Path, help="Score external agent predictions instead of the planner")
    parser.add_argument("--label", help="Model and condition for this run")
    args = parser.parse_args()
    cases = json.loads((HERE / "scenarios.json").read_text())
    answers = json.loads((HERE / "answers.json").read_text())
    if len(cases) != len(answers) or {c["id"] for c in cases} != set(answers):
        parser.error("Scenario IDs must be unique and match the answer key")
    if args.prepare:
        export_cases(cases, args.prepare)
        return 0
    predictions = json.loads(args.predictions.read_text()) if args.predictions else replay(cases)
    result = score(predictions, answers)
    result["label"] = args.label or ("external" if args.predictions else "planner")
    print(json.dumps(result, indent=2))
    return int(bool(result["incorrect_ids"]))


if __name__ == "__main__":
    raise SystemExit(main())
