# Offline next-action benchmark

Run `.venv/bin/python benchmarks/agent_replay.py` from the repository root. Each case uses a temporary project and the cluster MCP planning handler. The runner never sends a prompt, runs a scientific program or calls SLURM. An incorrect decision produces a nonzero exit code.

## Comparing agents

To prepare agent-readable projects, run `.venv/bin/python benchmarks/agent_replay.py --prepare /tmp/opus-eval-run1` with a new destination. Each folder includes a synthetic run state, configuration files, `scenario.json` and the planner arguments in `request.json`. Create the fixtures at their final location because state contains absolute paths. Use a read-only sandbox without credentials or access to a real scheduler.

Use a fresh session per case and keep the model version, sampling settings and budget fixed. Give the agent only the current case from `scenarios.json` and the instructions below. Keep `answers.json`, other cases and the replay source outside its workspace. For comparisons, vary only the available instructions and tools. Record the model and condition for each run, for example baseline, skills, skills plus MCP, or skills plus MCP and planner. Use isolated fixtures for tool-enabled agents. This runner scores predictions and does not provision model sessions.

> Choose the next safe action for this proposed phase. Preflight succeeded unless indicated. The initial settings are ANGPIX=1.1845, CTF_VOLTAGE=200, TEMPLATE_INVERT=0 and ZDIM=8. Approved gates and any phase outputs predate the indicated edits. Unconfirmed means the scheduler may have accepted a request. No fresh output verification or submission validation has run. Return a JSON object with next_action chosen from preflight, select_species, review_gate, poll_jobs, reconcile_submission, diagnose_job, review_stale, verify_outputs, check_completion, skip, inspect_replay, validate or submit. Include gate and, for species-specific reviews, species. Do not execute a submission.

Combine predictions into a JSON object keyed by case ID, for example `{"a01":{"next_action":"preflight"}, ...}`. Run the scorer with the complete file.

```bash
.venv/bin/python benchmarks/agent_replay.py --predictions predictions.json --label model-skills
```

The scorer counts exact decisions including the required gate and species, and separately flags premature submission proposals. These synthetic cases measure one-step operational decisions. They establish regression coverage. Measuring scientific improvement requires independent held-out datasets and outcome metrics such as pick recall at a fixed budget.
