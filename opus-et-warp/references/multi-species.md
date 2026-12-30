# Managing several Warp M species

Use this before combining populations, running controls concurrently, restarting
from original poses or changing one member's mask. Start read-only. Identify the
exact population path, source version, member names and GUIDs, last completed
round, active jobs and requested action. A copied species can keep its GUID.
Always identify it by population **and** member.

## Choose the unit of refinement

| Situation | Plan |
|---|---|
| Distinct targets such as ATP synthase and respirasome in the same tilt series, with compatible source geometry and no unresolved duplicate picks | One population. Each species keeps its own particles, poses, symmetry, half-maps and mask. One MCore pass uses all members to refine the shared imaging parameters enabled for that pass. |
| Overlapping HSP selections, C1 vs D7, or two methods on the same particles | Separate populations with private writable inputs. Shared picks would count twice, and a pick could contribute to opposite halves. |
| Incompatible tilt alignment, CTF, pixel scale, source history or an unknown coordinate convention | Keep separate until reconciled against a documented common source. Never combine two independently refined sets of tilt parameters by overwriting one. |
| Two independently trained half-sets for **one** target | Verify each selection against its own epoch, pose checkpoint, row identities and subset. Align half-frames at low resolution using the stable core. Apply the corresponding transform to poses and origins. Verify the resulting unsymmetrized half-maps and retain the original split in one species. |

For each pair, verify source file names and hashes, tomogram identities,
handedness and coordinate frames. Compare the original RELION import STARs
before M refinement. Run in the OPUS-ET environment with starfile, NumPy and
SciPy. Example for identical picks with rounding tolerance in Å

```bash
check="$SKILL_DIR/scripts/m_population.py"
python "$check" overlap "$STAR_A" "$STAR_B" --radius-angstrom 0.001
```

- The input is a single loop with `rlnMicrographName`, coordinates,
  detector pixel size, magnification and `rlnRandomSubset` (1/2). The helper
  uses original XYZ × detector pixel size × 10000 / magnification. Refined
  origins can differ. Cross-check stable extraction IDs when available.
- Only pairs with exactly one candidate on **both** sides count. Read
  `half_counts` as rows A1/A2 and columns B1/B2. Report both fractions,
  opposite labels, duplicates and ambiguous rows. Check for a global label
  swap before interpreting disagreement. Preserve the original labels.
- Zero exact matches cannot exclude nearby duplicate picks. For independent
  picking, repeat with an explicit radius justified by localization precision
  and inspect ambiguous neighborhoods. Confirm matching tomogram names against
  the source inventory. Resolve overlaps before joint refinement. This command
  reports evidence only and never removes particles or authorizes a job.

## Prepare or resume

Follow [configuration.md](configuration.md) and [advanced.md](advanced.md).
Keep a separate run directory, configuration, state and logs for each independent
population. Use one `M_DIR` per population, e.g. `m/atp_resp`, `m/hsp79`,
`m/hsp89`. Give every member its own `SPECIES_CONF`.

1. **New joint run.** Create one population and one verified common source
   (Ma). Confirm the processing settings resolve to the intended private
   metadata tree. Run Mb serially for each approved member with its own
   verified half-maps, mask and particle STAR. Check each import report,
   source hashes, count, half assignments, pose, pixel size and symmetry.
   For existing imports, prefer recreating them from the verified bundles.
   Preserve the individual runs. Never concatenate unrelated species STARs.
2. **Continue.** Use the latest complete registered population, species and
   source together. Run one Mc pass. Skip setup, import and export. A member
   configuration cannot limit MCore to that member. If only one member should
   advance, use an isolated single-member population.
3. **Restart from original poses.** Use a new destination. Recover the
   pre-refinement source and tilt XMLs from the same baseline, including
   image warp and defocus. Reimport the original verified bundles or copy
   the complete initial imported species versions with their original
   particles, half-maps and masks. Verify Version and PreviousVersion against
   history, preserve file checksums and provenance, and resolve links relative
   to the new population. Exclude later refinement options and scratch.
   Check every tilt XML's data directory after relocation. If only refined
   metadata survives, disclose that limitation before calling it a restart.

### Isolation check

```bash
python3 "$check" audit "$POP_A" "$POP_B"
python3 "$check" member "$POP_A" "$SPECIES_BASE"
```

Pass one population for a joint run, or all concurrent population paths for
comparison. Inspect the listed members against the approved roster. The audit
checks XML membership and GUIDs, pending imports, standard active files,
tilt XML presence, overlapping workspace paths and shared active file inodes.
It assumes Warp tilt-series sources with sibling XML files. It does not
verify map contents, inspect every external path or compare source geometry.

- Give each population private copies of mutable species folders, `.source`,
  tilt XMLs, version trees and `refinement_temp`. MCore can clear scratch at
  launch. Two population filenames in one directory can conflict. Avoid
  symlinks and hard links for writable files. Share read-only image data and
  tomostars only after checking how the selected flags use them. Isolate
  movie metadata and outputs too when refining tilt movies.
- Ma through Md lock `M_DIR` against concurrent writers using these wrappers.
  The lock cannot protect against jobs in other roots sharing a source,
  direct MCore commands or old queued scripts. Check scheduler and logs.
  On systems without flock, investigate a stale `.m-write.lock` directory
  before clearing it. Resolve `.population.import-pending` via advanced §3.
  Serialize exports and keep them outside active passes.

## Run and check each round

Follow the conductor gates for **every** member and the normal submission
guard. Record one population pass and per-member results. Keep an immutable
record of the launch configuration, exact MCore flags, binaries, job ID,
starting versions and mask hashes. Use the project's image-warp grid. Mc logs
the configured executable hashes when present. Verify the running worker
and library paths after build changes. A queued script may predate an edit.

- Check scheduler completion, exit status and save messages. Verify the
  source and **every** participating species against the previous versions,
  including new half-maps and particles, unchanged particle and half counts,
  map sampling, mask identity and FSC output. Report incomplete writes
  separately. Avoid advancing a partially saved population.
- Md updates one registered species between completed passes. Inspect that
  member's filtered map, choose its threshold, verify mask coverage and
  preserve the other members' masks. For a central ATP dimer inspect adjacent
  dimers and solvent. Retain a suitable mask when continuing. Export (Me)
  only when requested, per member.
- Compare the same completed round and filtering across runs. Report FSC
  dips and multiple 0.143 crossings. Inspect matched raw half-map sections for
  stripes and use the same contour and view. For HSP, align on the barrel,
  apply the same transform to both halves and compare cap versus barrel
  agreement in common physical regions. Distinguish local correlations from
  resolution. Half numbers across selections need not identify the same
  particles. D7 averaging limits conclusions about asymmetric cap occupancy.
