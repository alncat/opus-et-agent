# Checkpoint Gate Protocols

Each gate: what the conductor auto-prepares, what it presents, what the scientist
decides, and what is written back to config + `.opus_run_state.json`.

## Persisting decisions

Use `run_state.GATES` as the shared gate vocabulary. Open the checkpoint before presenting its evidence. Through MCP, use `opus_open_checkpoint`, then `opus_record_checkpoint` with the proposed decision, next phase and evidence. Approved and rejected decisions require a response from the scientist through the client form. A declined or cancelled form leaves the gate as it was. With a client that lacks form support, the scientist can sign off in a terminal on the project host using `python3 /path/to/run_state.py confirm "$WORK_DIR" <gate>`.

For direct conductor code, use `with run_state.edit_state(work_dir) as state:` around each read–modify–write operation. Call `open_checkpoint(state, gate, next_phase)` in that transaction. Release the lock before the scientist reviews the evidence. Approved phases become `ready`; rejected/pending phases stay at `checkpoint`. On resume use `gate_approved(state, gate)` before reopening it.
Do not record approval from QC metrics alone. Gates 0/1/TM/2/3/4 use
`setup`, `alignment_qc`, `tm_params`, `picks_qc`, `state_selection`, `refine`.

## Gate 0 — Setup (before Phase 1)
- Prepare: auto-detect frame type (extension + MRC Z-dim), pixel size (mdoc/header),
  tomo dims; fill `pipeline.conf` + `species.conf` (defined in `opus-et-warp/references/configuration.md`).
- Decide: confirm/correct acquisition params.
- Persist: `checkpoints[] {gate:"setup", params_set:{...}}`.

## Gate 1 — Alignment / reconstruction QC (after Phase 5)
- Prepare: for each reconstructed tomogram, render central XY (top-down) + XZ (side)
  preview PNGs with `opus-et-visualize/scripts/slice_preview.py`
  (`preview_mrc(mrc_path, out_prefix)` → `<out_prefix>_xy.png`, `<out_prefix>_xz.png`)
  into `gate1_qc/`. Fan out a parallel QC **Workflow** — one agent per tomogram — each
  judging alignment/reconstruction quality from its slices (missing-wedge smearing,
  streaking, blank/failed volumes, no recognizable cellular density) and returning a
  per-TS verdict (`good` / `suspect`) with a one-line reason.
- **Required alignment check** (Phase 3c, `opus-et-warp/scripts/warp_alignment_qc.slurm`):
  applies AreTomo's `TS.xf` to the stack and measures each tilt against its angle
  neighbours; fails a tilt more than 30 Å off its neighbours' track →
  `gate1_qc/alignment/<TS>_alignment.{png,json}` + `gate1_qc/alignment_metrics.tsv`
  (`bad_tilts`, `low_signal_tilts`, `max_drift_A`). AreTomo's shift track alone cannot
  tell a stage jump from a lost track. A failing tilt is excluded or realigned; a
  failing series with many bad tilts is realigned or excluded like any other TS.
- Read existing per-series metrics and preview paths with `opus_check_geometry(work_dir)`. Pass `action="submit"` to recompute them. Check Phase 5c freshness and coverage before sign-off.
- **Required geometry check** (Phase 5c, `opus-et-warp/scripts/warp_geometry_qc.slurm`):
  for every TS, compares the raw 0° tilt, the AreTomo `_ali.mrc` (the TM volume) and
  the WARP reconstruction in physical units and fails on a scale error, poor agreement
  or a Z-mirror → `gate1_qc/geometry/<TS>_geometry.{png,json}` +
  `gate1_qc/geometry_metrics.tsv`. Per-tomogram slice judgement cannot catch this: a
  WARP volume showing the central half at 2× still looks like a good tomogram (the
  2026-09 incident). A `FAIL` row blocks the gate for the whole run, not just that TS,
  since the cause is usually shared sampling or alignment metadata.
- Present: the per-TS verdicts + reasons, the slice previews, the alignment metrics
  table with its per-tilt plots, and the geometry metrics table with its side-by-side
  PNGs.
- Decide: which tomograms to keep vs. exclude before template matching.
- Persist: `checkpoints[] {gate:"alignment_qc", kept:[...], excluded:[...]}`. Exclude
  each rejected TS via the keep-list mechanism — relocate `TS.tomostar` →
  `tomostar/excluded/` (the tomostar-globbing case of the Gate 2 exclusion protocol
  below; every phase from 6 onward globs tomostar, so this drops it from all of them).
  `run_state.exclude_tomostar(state, ts)` records it; `run_state.active_tomostars(all,
  state)` is the in-memory view of what remains.

## Gate `tm_params` — TM parameter selection (before Phase 6)
The *before-Phase-6* decision of which matching parameters to run — distinct from Gate 2's
*after-Phase-6* score threshold.
- Prepare (mask — implemented): run `opus-et-warp/scripts/tm_auto_mask.py` on the
  **native-resolution** template → `mask_radius_angstrom` + radial-profile PNG. Set
  `MASK_RADIUS = round(mask_radius_angstrom / ALIGN_ANGPIX)` and `MASK_SIGMA` in
  `species.conf`. Measure at native resolution and convert to tomogram pixels — do NOT
  measure on the `ALIGN_ANGPIX`-resampled template (the coarse box under-sizes the radius
  ~1 px). Optionally render a ChimeraX overlay of the resampled template + sphere mask for
  a visual fit check; the default `--target 0.95` is a snug mask that trims flexible outer
  density (raise it for fuller enclosure).
- Plan a sweep with `opus_tm_auto_tune(work_dir, spec)`. Give the MCP tool an absolute
  JSON spec path; set `submit=true` to run it in a SLURM allocation after alignment approval.
  Each trial regenerates its template from `INPUT_MRC`, using the production mask and a fresh pilot tree.
  Supply absolute paths. The first variant is the baseline. A null `lowpass_A` uses the PyTOM default. Example:
  ```json
  {"tomo":"TS_034","holdout":"TS_028","budget":500,"species_conf":"/project/species_ribo.conf",
   "reference":"/project/reference.star","radius_A":80,"ref_angpix":4.738,
   "variants":[{"invert":0,"lowpass_A":30,"angles":"/project/coarse.em"},
               {"invert":1,"lowpass_A":20,"angles":"/project/fine.em"}]}
  ```
  Use a factorial grid to distinguish polarity, filter and sampling effects. The output
  `tm_pilots/sweep.*/results/report.json` ranks F1 at a fixed maximum pick count,
  includes recall, and compares the baseline and winner on the optional held-out series.
  Without a reference, the peak-to-background score is a visual-review shortlist.
  Review the evidence before changing species.conf or approving the full run.
- Set `NUM_CANDIDATES` (top-N peaks/TS to extract, then filter by score) to the target's
  abundance: abundant particles ~5000/TS, sparse species far fewer (FAS ~600/TS — its
  reference has only ~400 picks across all 10 tomograms).
- **Validate before the full run** (single-TS gate): run TM on ONE reference-rich tomogram,
  extract, and score recall vs the reference with `tm_eval_agreement.py`. After alignment QC approval,
  submit `sbatch --export=ALL,SKILL_DIR="$SKILL_DIR" "$SKILL_DIR/scripts/tm_pilot.slurm" TS_034`
  with the chosen active tomostar basename. The job prints the path to `<series>_scored.star` in
  a fresh `$WORK_DIR/tm_pilots/` directory. Use it as `--candidate` and pass `--tomo <series>`
  when scoring a multi-tomogram reference. Each row carries its PyTOM score and the TM volume voxel size. Record the scientist’s `tm_params` decision before the full run. High recall
  confirms the template scale, `TEMPLATE_INVERT` (contrast sign), coordinate frame, and the
  missing wedge are all right before committing every tomogram (ribo TS_034 → recall 1.000;
  FAS validated on TS_028). Low recall means fix contrast/scale/mask — NOT the threshold.
- Decide: accept or override the mask and (when available) the matching params.
- Persist: `MASK_RADIUS`, `MASK_SIGMA` (+ `ANGLE_LIST` / template low-pass / `MIN_SCORE`
  when tuned) into `species.conf`; `checkpoints[] {gate:"tm_params", params_set:{...}}`.

## Gate 2 — Picks QC (after Phase 6)
- Prepare: per-TS template-match score counts; a suggested `MIN_SCORE`.
  - Numeric: `opus_evaluate_picks` takes candidate and reference STAR paths and an explicit `radius_A`. Its underlying script `opus-et-analysis/scripts/tm_eval_agreement.py` scores picks vs a
    reference (precision/recall/F1, best-F1 threshold per TS).
  - Visual: `opus-et-visualize/scripts/tm_picks_overlay.py` renders tomogram
    z-slabs (~1-particle thick) with picks overlaid — two PNG sets per slab,
    all picks and the top-N by score — into `gate2_qc/`. Confirms picks land on
    real density and lets you eyeball where the score threshold should fall.
    Fan out one agent per TS (parallel to Gate 1's `slice_preview`):
    `python .../tm_picks_overlay.py --tomogram <recon.mrc> --picks <TS_XXX_particles.xml|*_warp.star> -o gate2_qc/TS_XXX`
- Decide: score threshold + suspicious-TS exclusions.
- Persist: `MIN_SCORE`; record exclusions with `run_state.exclude_tomostar(state, ts)`;
  record the `picks_qc` decision for next phase `7`.
- **Tier 1 input integrity.** Apply the keep-list by relocating each excluded
  TS's INPUT ARTIFACT FOR THE NEXT PHASE out of that phase's input directory (a
  sibling `excluded/` subdir the glob skips):
  - For tomostar-globbing phases (setup / alignment / recon / TM job-gen, which
    iterate `$TOMOSTAR_DIR/*.tomostar`): relocate `TS.tomostar` →
    `tomostar/excluded/`.
  - For Phase 7 export (`warp_export_particles.slurm`, which globs
    `$TM_WARP_DIR/*_warp.star`, NOT tomostar files): relocate that TS's
    `*_warp.star` out of `$TM_WARP_DIR` instead — moving the `.tomostar` alone
    would NOT exclude it from export.
  - `run_state.active_tomostars(all, state)` remains the in-memory view of what
    remains.
  - Caveat: whether WarpTools actually skips an already-produced artifact this
    way is NOT verified from this repo and must be confirmed by a live
    integration check. Before submission, list the actual input glob and verify excluded series are absent; after processing, verify the output series list matches the keep-list. Validation checks recorded exclusions against the selected phase input. For a poor species-specific
    pick set, pass `species` to `opus_exclude_tomostar`; keep the shared tomostar in place.
    Preview with `apply_exclusions.py --work-dir "$WORK_DIR" --input-dir "$TM_WARP_DIR" --kind export --species "$TM_LABEL"`.
    After review add `--action apply`; `--action restore` reverses that move while the exclusion is recorded.
    Job, particle XML and intermediate STAR inputs use sibling quarantine directories outside recursive searches.

## Gate 3 — State selection (after Phase 8b + analysis)
- Prepare: `analyze_opuset.slurm` (`dsdsh analyze` + `dsdsh eval_vol kmeans` → cluster-center
  maps + UMAP/PCA). **Pick k per species, not one k for the whole run:** use a HIGHER k for
  sparse/rigid species than for abundant/flexible ones (e.g. FAS 30 vs the ribo's 20) so a
  well-resolved minority population separates cleanly from the low-res majority blob instead of
  being absorbed into it. Real case: FAS only resolved into one distinct, well-separated latent
  island (k16) at k=30; at the ribo's k=20 it did not separate.
- Identify real states with **converging signals** (workflow.md §8.4), not one score:
  `compare_to_template.py` (masked CC to a template + the internal consensus — junk rejection),
  `state_consistency.py` (template-free N×N map-to-map consistency — the high-res core is a
  block), the latent **UMAP**, and a **3D ChimeraX gallery** (color each state distinctly,
  never highlight a subset). Template-CC alone is biased toward smooth blobs; the template-free
  signals + 3D resolution are the reliable discriminators. Render the UMAP **colored by
  k-means label** (not by particle index) — a cleanly separated island in that coloring is a
  genuine distinct population, not noise (FAS k16 sat alone at UMAP~10, far from the main
  blob).
- **Judge state RESOLUTION in 3D at a high percentile contour (~0.98), never by CC-to-consensus/
  template.** A sharp high-res map correlates LESS with the blurry averaged consensus / low-res
  template, so `compare_to_template.py`'s CC ranking pushes the BEST states to the BOTTOM; treat a
  low consensus-CC as a POSSIBLE high-res signal, not junk, and cross-check in 3D. ChimeraX's
  default/auto contour also sits too low and renders high-res detail as low-density "speckle" that
  reads as grainy junk — render with `opus-et-visualize/scripts/gen_gallery_cxc.py --percentile 98` (per-map 98th-percentile
  contour). A cleanly separated, abundant latent-UMAP island is often the sharpest/best-aligned
  population, not an artifact. (Real case: ribo z8_expanded k17/18/19 were the high-res ribosomes
  yet ranked last by CC and looked grainy at auto-contour.) This cuts both ways at the k-means
  step too: the sharpest/highest-res state map reads as fragmented "speckle" at a tight contour
  and ranks LAST by `cc_template`, while a smooth low-res map looks deceptively clean — don't
  let apparent tidiness at Gate 3 override the 3D-resolution read.
- **`eval_vol` cluster-center maps are DECODER outputs, not independent reconstructions —
  their crispness is not evidence of resolution.** The decoder can hallucinate learned
  high-frequency detail onto a sparse/low-SNR cluster, so an `eval_vol` map can look sharper
  than the underlying data supports. NEVER judge final resolution from how crisp an `eval_vol`
  map looks; use it only to pick candidate clusters. The only trustworthy resolution number is
  the independent gold-standard half-map FSC (Gate 4, fixed-mode subset1/2 → `compute_fsc.py`).
  Real case: FAS k16's `eval_vol` map looked crisp, but its half-map FSC was only ~31 Å
  (sparse selection: 180 particles/half) — confirm resolution at Gate 4 before trusting the
  Gate 3 map's appearance.
- Decide: which k-means cluster(s) to push to high-res.
- Build `sel.star`: `select_state.slurm` with `SELECT_CLUSTERS="..."` — injects the OPUS-ET-
  **refined** poses (`pose.<e>.pkl`, `-D SUBTOMO_BOX_SIZE --Apix OUTPUT_ANGPIX`), splits by
  cluster, and combines the chosen clusters → `sel_<label>.star`.
- QC: `state_tomo_stats.py` (per-tomogram selected count/fraction — a high fraction flags a
  dense, cap-limited tomogram → candidate for the pick-more re-pick, §6.4 + §8.7).
- Persist: `artifacts.selected_states`, `sel.star` path, and the `state_selection` decision
  for next phase `8c`.

## Gate 4 — Half-map resolution + refine sign-off (after fixed-mode)

Phase 8d (`prepare_m_halfmaps.slurm`) prepares `$WORK_DIR/opuset/$TM_LABEL/half1.mrc`,
`half2.mrc` for M. Mask generation in 8d is optional; Gate 4 must create or verify `M_MASK` before M. Verify the configured input pair belongs to
the intended disjoint selected-particle half-sets. In the QC commands below,
`half1.mrc` and `half2.mrc` denote those verified files; use their full paths.
- **Fixed-mode half-maps:** split `sel_<label>.star` into two gold-standard halves →
  `warp_tiltseries/<label>_matching_subset{1,2}.star`. The split is a RANDOM ~50/50 partition
  that preserves the star header: keep the header lines up to the first data row, random-permute
  the data rows, split in half, and write each half back under the same header (single `data_`
  block; `rlnRandomSubset` labelling optional since the two files are separate). Then
  `train_opuset_fixed.slurm` with `FIXED_SUBSET_LABEL=1` and `=2` picks its half
  (env-overridable — must NOT be pinned in species.conf, or both jobs collide on subset 1).
  Each → `fixed_subset<N>/`; use `tmp0.mrc` as the complete half-map; DDP ranks hold duplicate maps.
- **Caveat — a changed selection MUST regenerate the fixed-mode pose pkl / deep_split.** Re-running
  fixed-mode for a NEW `sel_<label>.star` at the same TM_LABEL path would otherwise silently reuse
  the previous selection's pose pkl (different particle count) → `PoseTracker.load` asserts a shape
  mismatch and all torchrun ranks exit 1 with the traceback only in the `.err` HEAD. The script now
  regenerates the pose pkl and drops `deep_split.pkl` whenever the star is newer than them.
- **Derive a molecule mask from the reconstruction** — NOT a sphere (a sphere induces a
  spurious high-frequency FSC rise): `gen_mask_from_map.py --half1 half1.mrc --half2 half2.mrc
  -o "$M_MASK"` (threshold + largest connected component + soft cosine edge). This mask feeds
  both the FSC and M refinement (`M_MASK`).
- **Gold-standard FSC:** `compute_fsc.py --half1 half1.mrc --half2 half2.mrc
  --apix <OUTPUT_ANGPIX> --mask "$M_MASK" -o fsc` → resolution at FSC=0.143 (report the FIRST
  crossing) + the FSC curve. By default it also applies the **phase-randomization correction**
  (RELION high-res noise substitution: randomize phases beyond the masked-FSC-0.8 shell,
  re-mask, subtract the mask-only correlation) and reports the *corrected* 0.143 resolution —
  the honest number once the residual mask artifact is removed (`--no-phase-randomize` for the
  raw masked curve; `--rand-res <Å>` to set the cutoff). Exact high-freq behaviour is not
  critical: only a low-resolution map goes into M, which refines from there.
- Present the resolution + FSC curve + a consensus isosurface. Decide: accept, or iterate
  (more particles via pick-more §8.7 if particle-limited, tighter selection, or proceed to M).
- **M refinement** (`warp_m_*`, advanced.md) takes half1/half2 + mask + `sel.star` → refined
  tilt-series alignment + per-particle poses → higher-res map + `<species>_matching_refined.star`
  (input to the in-cell ArtiaX finale).
- Persist: `artifacts.resolution_A`, the `M_MASK` path, half-map paths, and the `refine` decision
  for next phase `M`.

## Scheduler recovery

Reuse the same `request_id` for a retry. Without one, identical phase and submission
arguments share a request. Use a fresh ID for an intentional repeat. A persisted intent
with uncertain acceptance is reconciled using its SLURM comment or its uniquely named
job logs. If neither proves acceptance, inspect the scheduler before making another request.
