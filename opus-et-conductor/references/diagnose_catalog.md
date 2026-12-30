# Diagnosis catalog (known failures and recovery steps)

Inspect the head and tail of `logs/*.err` and the tail of `logs/*.out`.
The following M preparation failures always require review. Keep joint refinement blocked while an import is pending.

| Symptom | Diagnosis | Recovery |
|---|---|---|
| Weak axis, inconsistent centers or large displacement | Frame fit lacks support | Inspect unsymmetrized maps, polarity, selection, SYM and DIAMETER before a new fit |
| Phase 8d checksums incomplete or changed reconstruction inputs | Bundle provenance failed | Restore reviewed inputs or rebuild 8c and 8d in a new directory and repeat Gate 4 |
| Fitted symmetry or diameter differs | Requested species conflicts with the fitted frame | Compare the species settings with frame.json and the reconstruction pixel size |
| Source, half-set, particle pose or map mismatch | M import verification failed | Compare population, source, STAR and map headers with the approved bundle |
| Unverified species import | Import interrupted or verification pending | Check the Mb job and population XML. For an already registered species, resolve discrepancies and rerun Mb with the same inputs and `M_VERIFY_ONLY=1`. See [import recovery](../../opus-et-warp/references/advanced.md#3-create-species) |

### Other job failures

| Symptom in log | Diagnosis | Fix |
|----------------|-----------|-----|
| `GLIBCXX_… not found` | missing lib path | set `LD_LIBRARY_PATH=${CONDA_LIB}:${WARP_DIR}`, resubmit |
| `OutOfMemory` / OOM killer | mem/perdevice too high | `--mem`≥256G, `--perdevice 1`, resubmit |
| CTF `range_max > Nyquist` | range exceeds 2×angpix | reduce `--range_max` to ≥2×ANGPIX |
| AreTomo vs WARP dims mismatch | Phase 3.5 skipped | re-run Phase 3.5 then Phase 4 |
| AreTomo rejects tilt angles | sign/order convention | `awk '{print -$1}'` negation |
| SLURM "invalid partition" | wrong partition name | ESCALATE (never guess) |
| `AssertionError: Images must be cubic` (OPUS-ET train) | training-mask template was a `*_ctf_*` 3D-CTF volume (half-Fourier → non-cubic D×D×D/2+1); NOT a float16 mis-read — `dsdsh create_mask` reads float16 fine | mask-template `find` must exclude `*_ctf_*` and `*_average*` (fixed in `train_opuset.slurm`) |
| Export upsamples / `OUTPUT_ANGPIX < ANGPIX` | exporting finer than the raw acquisition (invalid) | set `OUTPUT_ANGPIX ≥ raw ANGPIX`; box = `DIAMETER/0.75/OUTPUT_ANGPIX`, even |
| Asymmetric-tilt tomograms pick poorly | missing-wedge `Angle1`/`Angle2` reversed by an ordering swap | `gen_tm_jobs`: `Angle1=90-abs(WARP max)`, `Angle2=90-abs(WARP min)`, NO swap (WARP tilt = −IMOD; PyTOM angles are directional). See [the wedge calculation](../../opus-et-warp/scripts/gen_tm_jobs_aretomo.slurm) |
| OPUS-ET map soft / low-res, **no error (silent)** | training `--angpix` was the raw tilt-series `ANGPIX` (3.37), not the subtomo `OUTPUT_ANGPIX` (4.2). OPUS-ET computes the **CTF** from `--angpix`, so a ~25% wrong pixel size mis-scales every CTF zero → corrupted reconstruction. Bypassed the STAR auto-detect because `pipeline.conf` sets `ANGPIX` (non-empty) | training scripts set `ANGPIX="${OUTPUT_ANGPIX:-}"` (subtomo pixel size = STAR `rlnDetectorPixelSize`); regenerate the pose pkl `--Apix` at the same value; delete any stale pose pkl first. See [training pixel selection](../../opus-et-warp/scripts/train_opuset.slurm) |
| Fixed-mode torchrun: **all ranks exit 1, `.out` shows only "FAILED (exit code 1)" with no traceback** | stale pose pkl. `train_opuset_fixed.slurm` built the pose pkl only `if [ ! -f ]`, so re-running for a NEW selection at the same `TM_LABEL` path silently reused the PREVIOUS selection's pkl (different particle count) → `PoseTracker.load` asserts `Input rotations have shape (Nold,3,3) but expected (Nnew,3,3)`. That traceback goes to the `.err` **HEAD**, not stdout | **Read the `.err` HEAD first** on any "all ranks exit 1, no stdout traceback". Fix (in script): regenerate the pose pkl AND drop `deep_split.pkl` whenever the star is newer than them |
| `RuntimeError: std::bad_alloc` in pytom `extractCandidates` (even with `--mem=64G`; on login AND compute) | missing `ulimit -v unlimited` in a hand-written slurm — inherited `RLIMIT_AS` blocks allocating the score/mask volumes (e.g. 960×928×460). Dims were fine (auto-margin=size, positive), so it's RLIMIT, not negative dims | add `ulimit -v unlimited` to any custom slurm running `extractCandidates` / allocating tomogram-sized volumes (canonical train/select scripts already do) |
| `sacct` returns nothing / job looks "vanished" | accounting is **not configured on this cluster** — every `sacct` query is silently empty | use `squeue -j <ids>` for running/pending state and the job LOGS (`logs/*_<jobid>.out` / `.err`) for completed results + exit status; never rely on `sacct` here |

Source of truth: `opus-et-warp/references/gotchas.md` + SKILL.md "Critical Issues".
