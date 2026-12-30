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
Use [manifest.yml](../opus-et-warp/scripts/manifest.yml) for phase IDs, scripts and
`required_gates`. A group lists its members. Execute each chosen script once, using its
individual phase ID. Skip optional steps unless requested.

1. With cluster MCP, call `opus_next_action` with phase and species. For groups, include
   the script basename. Check `opus_get_run_state.stale_phases` and resolve
   `environment.scientific_python.unavailable` for affected tools. Without MCP, follow
   the state checks above and call `run_state.stale_phases(state)`. Preserve stale
   outputs and reopen affected gates against the actual configs.
2. Check prerequisites with `opus_validate_phase` or
   `"$SKILL_DIR/validate.sh" --phase N --assume-env` after preflight. Pass the species
   config for species phases. Before 3c, 3.5 and 5c use `before_submit=true` or
   `--before-submit` to check inputs. Use normal validation afterwards.
3. A recommendation never authorizes submission. Open any missing checkpoint, wait
   for the scientist and record their decision. Stop on rejection or a failed check.
4. On cluster MCP, check the proposed command with `opus_check_sbatch`. A denial
   blocks submission. Use `opus_train` for 8b, `opus_analyze` for analysis and
   `opus_submit_phase` for other jobs. Reuse the request ID on retry. With skills
   only, follow [configuration.md](../opus-et-warp/references/configuration.md)
   for `sbatch` exports. Record job IDs with `set_phase` inside `edit_state`.
5. Poll with `opus_poll_jobs` or reconcile `squeue` as above. Offer the
   `opus-et-status` dashboard for jobs, gates, logs and QC images. Inspect logs and
   verify outputs with `validate.sh --json --phase N` before advancing. Apply only
   documented safe fixes from [diagnose_catalog.md](./references/diagnose_catalog.md).

## Checkpoints
Follow [gate protocols](./references/gate_protocols.md) for setup (0), alignment QC (1),
`tm_params`, picks QC (2), state selection (3) and refinement sign-off (4).
Track pending reviews in the dashboard. Gate 1 uses parallel slice previews per tomogram.
For TM pilots use `opus_tm_auto_tune` or `tm_auto_tune.py` with `tm_pilot.slurm`.
Check the mask with `tm_auto_mask.py` before full matching.
After state selection, pin the reviewed epoch and run one CPU reconstruction
(`reconstruct_m_halfmaps.slurm`), followed by `prepare_m_halfmaps.slurm`.
Gate 4 checks the split, molecular mask and diagnostic FSC. Shared training poses
limit independence. Use the paired `poses.star` for M.
After sign-off, run mandatory phase M through the manifest.

## Multiple species (same tomograms, different templates)
Share reconstruction and the `setup` and `alignment_qc` gates. Give each species
its own `species_<label>.conf`, `TM_LABEL` and `DATADIR` (e.g. `subtomo_fas`).
Pass `SPECIES_CONF` to every Phase 6+ script and `species` to checkpoint tools.
Serialize exports sharing a WARP tree. WARP writes to `subtomo/` first, then
`warp_export_particles.slurm` moves it to `DATADIR` and rewrites STAR paths.
Existing particles block export by default. Track phases as `<species>:<phase>`.
Joint MCore uses one `M` entry and needs every participant's refinement approval.
Before combining or restarting populations, follow the Warp skill's
[multi-species refinement guide](../opus-et-warp/references/multi-species.md).
Check overlap and writable paths first. Keep independent controls in separate
run directories with their own state. Verify all members before marking a pass complete.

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
In replay mode (`demo_replay: true` or an explicit replay request), never submit
jobs. Verify existing outputs, stop if any are missing and run only fast QC for
the next review. The supplied demo starts at Gate 1. See
[demo_recording.md](./references/demo_recording.md) for later takes.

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
