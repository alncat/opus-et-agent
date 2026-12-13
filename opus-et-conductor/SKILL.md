---
name: opus-et-conductor
description: "Use when the user wants a full cryo-ET run driven end-to-end on a SLURM cluster rather than one phase: start or resume a run, see where it stopped, find which human gate is waiting on them, or approve a checkpoint. Also use when a work dir already holds .opus_run_state.json."
---

# OPUS-ET Conductor

Orchestrates the cryo-ET pipeline as a supervised-autonomy agent: autonomous
through mechanical phases, paused at scientific judgment calls.

## Conductor Rules
> Shared agent rules live in [AGENTS.md](./references/AGENTS.md).
- Never hold pipeline progress only in conversation — the source of truth is
  `$WORK_DIR/.opus_run_state.json` plus files on disk.

## 0. Preflight (always first)
Before submitting any job, discover the environment and cluster using
[preflight.py](./scripts/preflight.py) (CLI or importable `preflight.probe(...)`):
```bash
python3 ./scripts/preflight.py --warp-dir <WARP_DIR> --warp-env <ENV> \
    --opuset-env <ENV> --pytom-env <ENV> --work-dir "$WORK_DIR"
```
Run on the cluster login node (directly or over SSH), not on the desktop. It
checks the supplied WARP fork/env names, discovers available tools and SLURM
partitions, emits JSON, and (with `--work-dir`) persists `environment`,
`cluster`, and `preflight` into `.opus_run_state.json`. For everything under
`missing`, ask the user with a clarifying question. A wrong WARP fork, absent
conda env, or unknown partition BLOCKS with a specific remediation.

Set `SKILL_DIR` to the absolute cluster-side WARP-skill directory using
`opus-et-warp/references/configuration.md`; submit from `$WORK_DIR` with `logs/` present.

## State model
[run_state.py](./scripts/run_state.py) owns `.opus_run_state.json` (schema v1). On any (re)start:
1. `init_state(work_dir)` (loads existing state or creates it).
2. Get live jobs: `squeue --noheader -o %i` → `parse_squeue_ids` → `reconcile_jobs`
   only after a successful query. Pass `query_succeeded=False` on SSH/SLURM failure;
   a successful empty queue still moves finished jobs to `verifying`.
3. Refresh disk-derived status: run `"$SKILL_DIR/validate.sh" --json --phase <N>`,
   feed to `phase_status_from_validate`, update phases. Note:
   `phase_status_from_validate` returns a `completion` axis ("done"/"partial"/
   "pending") that is SEPARATE from the phase-lifecycle `status` field below —
   its value must not be written directly into `status`.
Lifecycle: pending → ready → running → verifying → done (+ failed/skipped).
Use `with run_state.edit_state(work_dir) as state:` for updates shared across sessions. Keep scientific review outside the transaction. A gate parks the next phase at checkpoint; approval moves it to ready.
(These are the allowed `status` values, in `PHASE_STATUSES`.)

## Per-phase loop (between checkpoints)
Call `opus_next_action` with phase, species and, for grouped phases, script basename.
Its recommendation never authorizes submission. Check `opus_get_run_state.stale_phases`
before reuse. Preserve outputs and reopen affected gates using the submission's
`skill_dir` and `species_conf`. Resolve `environment.scientific_python.unavailable`
before using affected tools.

For each phase from `opus-et-warp/scripts/manifest.yml` (skip phases marked
`optional: true` unless the user opts in — e.g. Phase 8a's density-shaped training
mask, since 8b auto-creates a default sphere):
1. Run `validate.sh --phase N --assume-env` after preflight. This checks configuration,
   derived values and per-tomostar completion. Omit `--assume-env` for standalone validation.
2. If a gate precedes this phase and is unapproved → open checkpoint (see
   [gate_protocols.md](./references/gate_protocols.md)), wait, record the decision.
3. On the cluster, use `opus_train` for Phase 8b and `opus_analyze` for Gate 3 preparation.
   For other jobs use `opus_submit_phase` with the phase, script and
   species configuration. It checks the gate, validates inputs, submits and records the job ID.
   Reuse the same request ID after an interruption. With a skills-only installation,
   submit with `sbatch --export=ALL,SKILL_DIR="$SKILL_DIR" "$SKILL_DIR/scripts/<script>"`
   and record the job ID against the corresponding species and phase.
4. Poll with `opus_poll_jobs`. When jobs leave the queue, verify outputs and inspect
   failure logs. For multi-phase runs, offer the `opus-et-status` dashboard for jobs,
   gates, logs and QC images (`python3 opus-et-status/scripts/status_server.py --host <alias> --work-dir $WORK_DIR`).
5. Verify outputs via `validate.sh --json`. On failure, consult
   [diagnose_catalog.md](./references/diagnose_catalog.md); auto-fix only known-and-safe cases, else escalate.
6. Advance.

## Checkpoints
Follow [gate protocols](./references/gate_protocols.md) for setup (0), alignment QC (1),
`tm_params`, picks QC (2), state selection (3) and refinement sign-off (4).
Track pending reviews in the dashboard. Gate 1 uses parallel slice previews per tomogram.
Use `opus_tm_auto_tune` and `tm_auto_mask.py` before full matching.
Gate 4 requires a half-map split, molecule mask and gold-standard FSC
(`train_opuset_fixed.slurm`, `gen_mask_from_map.py`, `compute_fsc.py`).
After sign-off, run mandatory phase M through the manifest.

## Multiple species (same tomograms, different templates)
Template matching onward is namespaced by `TM_LABEL`, so several species share one
reconstruction set. To add a species (e.g. `fas` alongside `ribo`):
- Copy `species.conf` → `species_<label>.conf`; set `TM_LABEL`, the template (a high-res
  `INPUT_MRC`/`MAP_ANGPIX` to resample, or a ready `TM_BOX_SIZE`³ TM template copied
  straight to `templates/<label>_tm.mrc`), `DIAMETER`, mask via `tm_auto_mask.py`,
  `TEMPLATE_INVERT`, `NUM_CANDIDATES` (per abundance), and a species-specific `DATADIR`
  (e.g. `subtomo_<label>`) for training. `DATADIR` does not redirect WARP export.
- Pass it to every Phase-6+ script via `--export=ALL,SKILL_DIR="$SKILL_DIR",SPECIES_CONF="$SKILL_DIR/species_<label>.conf"`.
- Outputs auto-namespace under the label: `template_matching/<label>/`, `opuset/<label>/z<ZDIM>/`.
- Serialize exports sharing a WARP processing tree. When `DATADIR` points outside
  `subtomo/` (e.g. `subtomo_<label>`), `warp_export_particles.slurm` automatically
  moves `subtomo/` to `DATADIR` and rewrites `$EXPORT_STAR` paths via
  `export_guard.sh` (`isolate_subtomo_export.py`), leaving `subtomo/` clean for the
  next species. Existing particles still block export by default.
- `.opus_run_state.json` namespaces species-scoped phases (`<species>:<phase>` for
  Phases 6–8d and per-species M steps). Joint MCore submissions record one `M` phase with its participant list. State also namespaces species-scoped gates (`tm_params`, `picks_qc`, `state_selection`,
  `refine`), while sharing `setup` and `alignment_qc` across species. Approvals
  never leak across species; pass `species` to `run_state` / MCP checkpoint tools.

## Visualization finale
After a high-res map + poses exist, hand off to the `opus-et-visualize` skill.
The **in-cell ArtiaX render** (`gen_artiax_scene.py`) runs **LOCALLY on the Mac, not on the
cluster** — ChimeraX 1.10 + ArtiaX 0.7.0 in GUI mode (locate the installed ChimeraX executable or macOS app bundle). Do
NOT `sbatch` it; pull the maps/poses (`.mrc`, `sel_*.star`) down from the cluster first, then
render locally. (So ChimeraX is not a cluster preflight requirement.) The matplotlib QC —
Gate-2 picks (`tm_picks_overlay.py`) and Gate-1 slice previews (`slice_preview.py`), both in
`opus-et-visualize` — can run on the cluster; the numeric pick metric is
`opus-et-analysis/scripts/tm_eval_agreement.py`.

## Demo / replay recording
To screen-record the conductor reaching a gate **without re-running the heavy SLURM jobs**,
run in **replay mode** (`demo_replay: true` in `.opus_run_state.json`, or told "replay mode —
recording"). In replay mode the conductor NEVER `sbatch`es: every upstream phase's outputs
must already exist on disk, so it fast-forwards (the per-phase loop already skips a phase
whose outputs are complete), reaches the next unapproved gate, runs only the fast QC on the
existing outputs, and presents the checkpoint. If any output is missing, STOP — do not submit
(a recording must never launch a multi-hour job). See `references/demo_recording.md` for the
staging + record runbook. The supplied demo state is anchored at Gate 1; its later-gate takes run QC directly on explicitly named outputs rather than replaying a complete state history. All gates (1–4) are recordable now — Gate-4 assets are on disk
in `demo/qc/finale/` and `demo/qc/gate4_resolution/`.

## Reference: manifest-driven phases
`opus-et-warp/scripts/manifest.yml` is the phase graph. Do not duplicate it here.

## Files in this skill
```
scripts/
  preflight.py         # CLI + library — toolchain/partition discovery probes (probe())
  run_state.py         # CLI + library — owns .opus_run_state.json (schema v1, multi-species): init / load / edit / confirm
  diagnose_log.py      # CLI + library — deterministic SLURM .err (HEAD+TAIL) / .out failure matcher
references/
  gate_protocols.md    # per-gate Prepare/Decide/Persist protocols (0, 1, tm_params, 2, 3, 4)
  demo_recording.md    # replay-mode record runbook (per-gate copy-paste prompts)
  diagnose_catalog.md  # known-failure catalog for self-correction
tests/                 # pytest — test_preflight, test_run_state, test_run_state_derive,
                       #   test_multispecies_state, test_diagnose_log, test_validate_json
```
The phase scripts + `validate.sh` + `manifest.yml` live in the `opus-et-warp` skill, not here;
the browser dashboard is the `opus-et-status` skill.
