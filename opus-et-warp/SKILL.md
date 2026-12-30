---
name: opus-et-warp
description: "Use when processing cryo-ET data with WARP, AreTomo2, PyTOM or OPUS-ET for MDOC frame or tilt import, CTF estimation, tilt-series alignment, template matching, exporting subtomograms, single- or multi-species M refinement, joint populations, independent controls, restarts, or training an OPUS-ET heterogeneity model. Also use for tomostar files, WarpTools, .st/.rawtlt stacks, defocus handedness, ts_export_particles, pipeline.conf or species.conf, or SLURM jobs for GPU tomography."
---

# WARP/OPUS-ET Cryo-ET Processing Workflow

> Shared agent rules live in [AGENTS.md](../opus-et-conductor/references/AGENTS.md).

## IMPORTANT: Gather Experimental Settings First
Collect the acquisition, tilt-series, template-matching, training, environment and M parameters before generating any command -- no placeholders. Frame type is detected from the file extension and MRC Z-dimension, not from names or MDOC counts. Full text: `references/settings.md`.

## Quick Start
Fill `pipeline.conf` + `species.conf`, run `"$SKILL_DIR/validate.sh"`, then submit each phase with `sbatch --export=ALL,SKILL_DIR="$SKILL_DIR" "$SKILL_DIR/scripts/<script>"`; Phase 3.5 (TOMO_DIMS from AreTomo) is required, and the AreTomo/WARP dimension check between phases 3-5 is the one sanity check not to skip. Full text: `references/quickstart.md`; the complete sequence is in `references/workflow.md`.

## Phase Summary

| Phase | What happens | Key script(s) |
|-------|-------------|---------------|
| 1: Frame series | Settings → link/motion correct → CTF | `warp_frameseries_import.slurm` |
| 2: Tilt series | Import from MDOC → create settings | `warp_tiltseries_setup.slurm` |
| 3: Alignment | Export stacks → AreTomo2 → negate angles | `warp_export_stacks.slurm`, `warp_aretomo_align_negate.slurm` |
| 3c: Alignment QC | Apply AreTomo `.xf` to the stack → per-tilt residual vs angle neighbours; fails a tilt >30 Å off (required before Phase 4) | `warp_alignment_qc.slurm` |
| 3.5: Update dims | Read MRC dimensions and voxel sizes, back up settings and update only raw XYZ dimensions | `warp_update_tomo_dims.slurm` |
| 4: Import alignments | Import .xf/.tlt into WARP | `warp_import_alignments.slurm` |
| 5: CTF + recon | Defocus handedness → CTF → reconstruct | `warp_ts_ctf.slurm`, `warp_ts_reconstruct.slurm` |
| 5c: Geometry QC | Raw 0° tilt vs AreTomo vs WARP images in physical units (required before Phase 6) | `warp_geometry_qc.slurm` |
| 6a–6b | Prepare TM template and mask | `gen_template_from_mrc.slurm`, `gen_sphere_mask.slurm` |
| tm_pilot | Test one active series after alignment QC and before `tm_params` | `tm_pilot.slurm` |
| 6c–6g | After `tm_params` approval, generate jobs, match, extract and convert | `gen_tm_jobs_aretomo.slurm`, `run_tm_sequential.slurm`, `extract_tm_candidates_parallel.slurm`, `convert_to_star.slurm`, `convert_pytom_to_warp.slurm` |
| 7: Export | Export subtomograms for OPUS-ET | `warp_export_particles.slurm` |
| 8a: Training mask | Generate sphere/density mask at `OUTPUT_ANGPIX` from subtomo sample | `gen_training_mask.slurm` |
| 8b: Train (grad) | Train OPUS-ET heterogeneity model | `train_opuset.slurm` |
| analysis | Generate cluster maps for Gate 3 | `analyze_opuset.slurm` |
| select_state | Combine approved clusters after Gate 3 | `select_state.slurm` |
| 8c | Reconstruct halves and consensus from epoch poses and Warp 3DCTFs on CPU, fit the configured symmetry and center maps and poses together | `reconstruct_m_halfmaps.slurm` |
| 8d | Verify inputs and build the binary M mask and overlay | `prepare_m_halfmaps.slurm` |
| Ma: M setup | create_population + create_source (one-time) | `warp_m_setup.slurm` |
| Mb: M species | Create species and verify imported particles, half-sets, source hashes and volumes for direct bundles | `warp_m_create_species.slurm` |
| Mc: M refine | MCore iterative refinement (re-submit each pass) | `warp_m_refine.slurm` |
| Md: M mask | update_mask between MCore passes | `warp_m_update_mask.slurm` |
| Me: M export | Re-export refined particles | `warp_m_export.slurm` |

---

For species creation, pin `ANALYZE_EPOCH` to the Gate 3 selection and follow
[workflow §8.6](references/workflow.md#86-direct-reconstruction-for-m). Use the
generated `poses.star` with both unsymmetrized maps. Review the frame, mask and
diagnostic FSC before M. The two halves share model-derived poses.

`train_opuset_fixed.slurm` is available only as standalone legacy averaging. Use Phase 8c for species creation.

## SLURM Scripts Reference
One row per script: what it does, which phase, memory. Species phases also source the species configuration. Full text: `references/scripts.md`.

## Deployment Files

| File | Purpose |
|------|---------|
| `pipeline.example.conf` | Template — copy to `pipeline.conf` and edit |
| `species.example.conf` | Template — copy to `species.conf` and edit (one per species) |
| `scripts/manifest.yml` | Machine-readable phase map — scripts, vars, tools, outputs per phase |
| `validate.sh` | Phase-aware pre-flight check, species-selectable |

**Setup:** `cp pipeline.example.conf pipeline.conf && cp species.example.conf species.conf`, then edit both. Scripts exit with a clear error if the real `.conf` file is missing. The two-file convention, `SKILL_DIR`, and the `SPECIES_CONF` override are defined once, in `references/configuration.md`.

## File Organization
The run-directory layout each phase writes into (`warp_frameseries/`, `warp_tiltseries/`, `template_matching/<label>/`, `opuset/`, `m/`) and what to expect in each. Full text: `references/scripts.md`.

## Critical Issues (Quick Reference)

- **CTF range max > Nyquist**: reduce `--range_max`; must be ≥ 2× angpix
- **GLIBCXX error**: missing `LD_LIBRARY_PATH` — set `${CONDA_LIB}:${WARP_DIR}`
- **OutOfMemory**: use 256 GB+, set `ulimit -v unlimited`, reduce `--perdevice` to 1
- **Wrong tilt convention**: WARP writes angles from positive max down to negative min (e.g. +54, +51, …, -54); AreTomo expects negative max up to positive max (e.g. -54, -51, …, +54). Fix: `awk '{print -$1}'` negates each angle — order is preserved in the respective sign convention.
- **WARP dimensions use raw pixels.** Run Phase 3.5 after AreTomo and before Phase 4. It reads the voxel size from every `_ali.mrc` header. Additional volume binning can make the voxel size larger than `ALIGN_ANGPIX`.
- **Verify geometry after reconstruction.** Compare physical extents (voxel counts × voxel sizes) and run Phase 5c. Inspect the raw tilt, AreTomo and WARP image comparisons before approving Gate 1. See [phases.md](./references/phases.md).
- **--split must be absolute path** in OPUS-ET training, placed inside the output directory
- **Tomostar loop only**: always iterate from `tomostar/*.tomostar`, not from MRC glob

**Before generating any command — the settings to collect:** read [settings.md](./references/settings.md)

**Config, validate, submit — the quick start:** read [quickstart.md](./references/quickstart.md)

**Per-script reference and run-directory layout:** read [scripts.md](./references/scripts.md)

**For detailed troubleshooting and script patterns:** read [gotchas.md](./references/gotchas.md)

**For multi-species M refinement, control populations, restarts and per-species masks** read [multi-species.md](./references/multi-species.md) before choosing the population or starting a pass.

**For MTools refinement and OPUS-ET averaging:** read [advanced.md](./references/advanced.md)

**For the complete selected-state-to-M workflow:** read [workflow.md](./references/workflow.md)

**For step-by-step phase commands:** read [phases.md](./references/phases.md)

**External reference for WarpTools API:**
<https://warpem.github.io/warp/reference/warptools/api/>

**External reference for MTools API:**
<https://warpem.github.io/warp/reference/mtools/api/>

**External reference for PyTom template matching:**
<https://github.com/SBC-Utrecht/PyTom/wiki/Template-matching>

**External reference for AreTomo `-VolZ` / `-AlignZ`:**
<https://gensoft.pasteur.fr/docs/AreTomo/1.3.4/AreTomoManual_1.3.0_09292022.pdf>
