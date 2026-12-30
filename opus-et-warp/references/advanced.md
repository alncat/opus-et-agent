# Advanced Workflows

Set the absolute exported `SKILL_DIR` and configure the run as described in
`configuration.md` before using these commands.

---

## WARP Refinement with MTools

After exporting particles from WARP, use MTools for iterative refinement.

### Prerequisites for species creation

Use [workflow §8.6](workflow.md#86-direct-reconstruction-for-m). Phase 8c uses
the selected STAR, the matching epoch pose checkpoint, subtomograms and 3DCTFs
to reconstruct both half-maps directly. Phase 8d verifies their provenance and
prepares a binary density mask. Complete Gate 4 before M. Pass the generated
`M_PARTICLES_STAR` with its original half-sets and frame. MTools resamples all
three volumes at import via `--angpix_resample`.

### 1. Create Population

For several species or a restart, first follow the
[multi-species refinement guide](multi-species.md). Use one population for
compatible distinct targets sharing the same imaging model. Keep overlapping
selections and symmetry comparisons in isolated workspaces.

Run setup once for a new population. Add each member separately with
`warp_m_create_species.slurm` and its own `SPECIES_CONF`. Continue a verified
existing population at step 4.

```bash
MTools create_population \
    --directory "$M_DIR" \
    --name <population_name>
# → $M_DIR/<name>.population  (M_DIR in pipeline.conf, default $WORK_DIR/m)
```

### 2. Create Data Source
```bash
MTools create_source \
    --name <source_name> \
    --population "$M_DIR"/<population>.population \
    --processing_settings warp_tiltseries.settings
```

### 3. Create Species

Use `warp_m_create_species.slurm` for Phase Mb. The wrapper checks the Phase 8d
checksums and registered `PROCESSING_DIR/SOURCE_NAME.source` before calling
MTools. The underlying command is shown below.

```bash
MTools create_species \
    --population "$M_DIR"/<population>.population \
    --name <species_name> \
    --diameter <diameter_Å> \
    --sym <C1|C2|D2|...> \
    --temporal_samples 1 \
    --half1 "$M_HALF1" \
    --half2 "$M_HALF2" \
    --mask "$M_MASK" \
    --particles_relion "$M_PARTICLES_STAR" \
    --angpix_resample <unbinned_angpix> \
    --lowpass <lowpass_Å>
```

**Key parameters:**
| Parameter | Description | Example |
|-----------|-------------|---------|
| `--angpix_resample` | Target pixel size (usually unbinned) | `2.132` |
| `--lowpass` | Lowpass filter in Å | `15` |
| `--sym` | Symmetry group | `C1`, `C2`, `D2` |

For a direct 8c bundle, the wrapper resolves the new species through its
population entry and GUID. It checks the species settings, particle count,
tomogram names and hashes, row order and half assignments. Per-particle
positions must agree with (coordinates − origins) × input pixel size within
0.005 Å and rotations within 0.001°. It checks the padded dimensions, sampling
and finite, nonconstant density in both maps and the mask. Review
`import_verification.json` beside the new `.species` file. External pairs
without `M_RECON_DIR` require manual checks.

Import one species at a time. An interrupted or failed import leaves
`<population>.population.import-pending` and blocks joint refinement.
Inspect the job logs and population XML. If the species was created, fix the
problem and rerun Mb with the same inputs and `M_VERIFY_ONLY=1` to check it
without repeating import. If no species was registered, confirm that the job
has stopped and the population is unchanged before archiving the pending file
and retrying Mb.

WARP appends a hash suffix to the folder. If multiple folders have the same
base name, use the verified full folder name in subsequent mask and export jobs.

```bash
SPECIES_BASE=nucleosome_1199b7f2
```

### 4. Run Refinement (MCore)

Use `warp_m_refine.slurm` for one pass over the entire registered population.
The wrapper checks the active files and logs the members and build before
launch. The command below illustrates a configured 4×4 grid.

```bash
MCore \
    --population "$M_DIR"/<population>.population \
    --refine_imagewarp 4x4 \
    --refine_particles \
    --ctf_defocus \
    --perdevice_refine 1
```

**Options:**
| Flag | Description |
|------|-------------|
| `--refine_imagewarp 4x4` | Refine image deformation with 4×4 patch grid |
| `--refine_particles` | Refine particle poses (rotations + translations) |
| `--ctf_defocus` | Refine CTF defocus per tilt |
| `--perdevice_refine 1` | Threads per GPU |

**Output:** refined half maps in `$M_DIR/species/<name>/<species>_half1.mrc`,
`<species>_half2.mrc`

### 5. Update Mask (between refinement passes)

Pick `--threshold` by **inspecting `<SPECIES_BASE>_filt.mrc` in ChimeraX or
`3dmod`**: lower the contour slider until the isosurface tightly wraps the
protein density and excludes solvent — that contour value is the threshold.
There is no universal default; it depends on map scaling and resolution.

```bash
POPULATION_FILE="$M_DIR/$POPULATION_NAME.population"
SPECIES_FILE=$(python3 "$SKILL_DIR/scripts/m_population.py" member "$POPULATION_FILE" "$SPECIES_BASE") || exit 1
SPECIES_DIR=$(dirname "$SPECIES_FILE")

MTools update_mask \
    --population "$POPULATION_FILE" \
    --species "$SPECIES_FILE" \
    --map "${SPECIES_FILE%.species}_filt.mrc" \
    --threshold <threshold> \
    --dilate 2
# Then re-run refinement
```

### 6. Export Refined Particles

MCore writes `<species>_particles.star` in WARP-flavored STAR format, but
`WarpTools ts_export_particles` consumes the **RELION** dialect. The export
is therefore a two-step pipeline:

```bash
POPULATION_FILE="$M_DIR/$POPULATION_NAME.population"
SPECIES_FILE=$(python3 "$SKILL_DIR/scripts/m_population.py" member "$POPULATION_FILE" "$SPECIES_BASE") || exit 1
SPECIES_DIR=$(dirname "$SPECIES_FILE")

# Step 1: convert WARP-style particles.star → RELION-style <name>_relion.star
# (positional pixel size: MCore coordinates are in Å; output lands next to the input)
for ps in "${SPECIES_DIR}"/*_particles.star; do
    dsdsh convert_warp "$ps" "$COORDS_ANGPIX"   # writes ${ps%.star}_relion.star
done

# Step 2: re-export subtomos using the converted STAR
WarpTools ts_export_particles \
    --settings warp_tiltseries.settings \
    --input_directory "$SPECIES_DIR" \
    --input_pattern "*_relion.star" \
    --output_star "$PROCESSING_DIR/${SPECIES_NAME}_matching_refined.star" \
    --output_angpix $OUTPUT_ANGPIX \
    --box $SUBTOMO_BOX_SIZE \
    --diameter $DIAMETER \
    --relative_output_paths \
    --3d \
    --coords_angpix $COORDS_ANGPIX \
    --output_ctf_csv \
    --dont_correct_ctf_3d
```

`warp_m_export.slurm` runs both steps for **one species at a time**. Do not
combine species in one export; keep `SPECIES_BASE` explicit and export each
species separately so STAR files and subtomogram paths remain interpretable.
`dsdsh convert_warp` lives in
`DSDSH_ENV`, so the script swaps conda envs around the conversion call.

**Key:** `--coords_angpix` is the original pixel size from refinement
(unbinned); `--output_angpix` is the export target.

The same conversion is also useful when you want the refined poses only
(without re-exporting subtomos) — for example, to feed refined metadata into
RELION or another downstream tool.

### Complete refinement workflow

Run each phase at the appropriate scope.

| Script | Cardinality | Purpose |
|---|---|---|
| `warp_export_particles.slurm` | once | export the initial particles (canonical Phase 7) |
| `warp_m_setup.slurm` | once per new population | `create_population` + `create_source` |
| `warp_m_create_species.slurm` | once per species | `create_species` (re-run with a different `SPECIES_BASE` to add another species to the same population) |
| `warp_m_update_mask.slurm` | between passes only | `update_mask` — must run AFTER at least one refinement pass (consumes `<species>_filt.mrc`) and BEFORE the next pass; no point after the final pass |
| `warp_m_refine.slurm` | once per population per round | one MCore pass for all registered members |
| `warp_m_export.slurm` | once per species after convergence | `dsdsh convert_warp` on that species' `*_particles.star`, then `ts_export_particles` on the resulting `*_relion.star`; writes a species-specific output STAR |

Run each phase through the conductor guard and verify completion before
advancing. For a new population the sequence is Ma, Mb per member, Mc,
then optional Md per member before the next Mc. Use Me for requested exports.
See [configuration.md](configuration.md) for `SPECIES_CONF` selection.

**Mask cadence.** The first refinement pass uses the mask supplied to
`warp_m_create_species.slurm`. `update_mask` reads the filtered half-map
(`<species>_filt.mrc`) produced by a refinement pass, so it can only run
*after* a pass has completed and only matters *before* a subsequent pass.

Mask updates resolve the registered member from the population XML.
For export, check the target against the registered path and use the full
`<species>_<hash>` folder if the base name is ambiguous.

### Variable naming (consistent with the rest of the skill)

| Variable here | Meaning | Source |
|---|---|---|
| `$ANGPIX` | unbinned pixel size | gather / `create_settings` |
| `$OUTPUT_ANGPIX` | target pixel size for re-exported subtomos | user choice |
| `$COORDS_ANGPIX` | pixel size of coords in the refined STAR (= unbinned `$ANGPIX` for MCore output) | refinement output |
| `$SUBTOMO_BOX_SIZE`, `$DIAMETER` | particle box / diameter | gather |
| `$SPECIES_BASE` | species name (without WARP's `_<hash>` suffix) | user choice in step 3 |
| `$WORK_DIR` | project root | gather |

---

## Standalone legacy averaging (outside the M species workflow)

For homogeneous averaging — fixes z=0 for all particles, no heterogeneity modeling.

```bash
torchrun --nproc_per_node=4 -m cryodrgn.commands.train_tomo_dist \
    <particles.star> \
    --poses <pose.pkl> \
    -n 60 \
    -b 4 \
    --zdim 16 \
    --lr 3.e-5 \
    --num-gpus 4 \
    --multigpu \
    --beta-control 0.5 \
    -o <output_dir> \
    -r <mask.mrc> \
    --split <output_dir>/deep_splt.pkl \
    --lamb 0.5 \
    --bfactor 4. \
    --valfrac 0.0 \
    --templateres "$TEMPLATERES" \
    --tmp-prefix tmp \
    --datadir <warp_tiltseries> \
    --angpix "$OUTPUT_ANGPIX" \
    --downfrac 1. \
    --warp \
    --ctfalpha 0. \
    --ctfbeta 1 \
    --encode-mode fixed \
    --tilt-range $TILT_RANGE \
    --tilt-step $TILT_STEP \
    --checkpoint 10
```

**`--encode-mode fixed`:** disables encoder, all particles share z=0 → single homogeneous average.

| Parameter | Averaging | Heterogeneity |
|-----------|-----------|---------------|
| `--encode-mode` | `fixed` | `conv` or `resnet` |
| `--valfrac` | `0.0` | `0.1` |
| `--poses` | required | optional (use `--estpose`) |
| Output | single average | heterogeneous ensemble |

**When to use:** final homogeneous average after clustering/classification, or traditional STA workflow.
