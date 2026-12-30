# opus-et-status: panels

Moved verbatim from SKILL.md so the skill body stays an overview; this is the reference.

## What it shows

Nine tabs, in the order the pipeline runs: **Run** (gates, phases, jobs,
log), **Frames** (per tilt series: CTF quality, dose and alignment),
**Dataset** (read-only acquisition facts), **Visual QC** (tomogram slices and
template-matching overlays), **Training** (OPUS-ET runs under `opuset/` with a
per-run drill-down: config, metrics, inputs), **Inventory** (template-matching
scores, particle funnel, and which artifacts exist per series),
**Refinement** (M's gold-standard FSC per species), **Config** (processing
then species, in pipeline order) and **Runs** (other runs on the cluster, via
`--runs-parent`). What needs a human right now -- a failed job, a parked
checkpoint, an unsigned gate, a phase running with nothing queued, a filling
filesystem -- surfaces once, in the attention strip at the top, most urgent
first. Tabs deep-link through the URL hash (`#qc`) and switch with keys
`1`–`9`.

Every per-tilt-series number is in one table, under **Frames**. Dataset keeps
only the facts that describe the whole dataset.

**The Jobs table is scoped to this run directory.** `squeue` and `sacct` are
account-wide, so an unscoped panel lists every job on the account -- from any
directory, from projects with nothing to do with the run -- and rolls their
GPUs into the run's GPU-hours. Two things do the scoping:

- A **live** job is claimed by `squeue %Z`, the directory it was submitted
  from, matching the run dir or anything under it. Not by job name: two runs
  of this pipeline in two directories submit jobs with identical names. A
  job whose workdir is unknown (an older `squeue` without `%Z`) is never
  claimed -- showing nothing beats showing the whole account.
- A **finished** job is claimed by the log SLURM wrote into this run's
  `logs/`, since `<name>_<jobid>.out` makes the directory listing a job list.
  `sacct` is then queried for exactly those ids. This matters on clusters
  where `sacct` has no accounting data and returns zero rows for every query:
  without the log listing, every finished job would be invisible and its log
  unreachable.

A job known only from its log shows **no record** rather than an invented
outcome; its log still opens. Jobs of yours running elsewhere are counted in
the Jobs bar and can be shown with a checkbox, since a job can legitimately be
submitted from another directory.

The Jobs table carries a GPU column (from sacct `AllocTRES`; squeue has no
allocation data) and a summary strip totalling GPU-hours across this run. The inventory matrix probes the run dir's filesystem: stack,
alignment outputs, reconstruction, any species' TM star, and exported
subtomogram STARs, with Gate 1 exclusions marked. The Training tab scans
`opuset/` for `weights.*.pkl` run dirs and plots one loss point per epoch:
from `loss.txt` when the trainer wrote one, else reduced remotely from the
slurm log, whose tqdm progress lines carry a batch-level `loss=` (CR-split,
last loss per epoch). A run's curve comes from its newest log only —
warm-start segments are not merged across runs. An upstream log-format change
degrades to no curve, never to a wrong one.

Each training run has a **detail** view: the trainer's echoed config
(epochs, batch size, learning rate, zdim), a progress bar with an ETA from
checkpoint mtimes (checkpoint pace × remaining epochs), per-epoch curves for
every metric the tqdm lines carry (loss, beta, mu, snr, std -- a metric the
epoch did not print is absent, not zero), and the input paths plus log file.
Expansion survives the 5 s poll.

The dose section draws the pooled damage curve **and** one small multiple per
tilt series: the pooled view averages away exactly the outlier worth seeing --
one series whose resolution falls off differently from the rest.

| Panel | Source | Refresh |
|---|---|---|
| SLURM jobs (this run only) | `squeue` `%Z` + `logs/` + `sacct -j` | 15 s / 60 s |
| Phase progress | `.opus_run_state.json` + `validate.sh --json` | 15 s / 120 s |
| Gate status | checkpoints in `.opus_run_state.json` | 15 s |
| Failure log tail | `logs/` on the cluster | on demand |
| Dataset facts (read-only) | `pipeline.conf` | on demand |
| Tilt series (name, tilt range, dose) | `tomostar/*.tomostar` | 300 s |
| Visual QC images | `qc/`, `gate1_qc/` … `gate4_qc/` | 300 s |
| Inventory matrix | filesystem checks in the run dir | 120 s |
| Training runs + loss curves | `opuset/**/weights.*.pkl`, `loss.txt`, `logs/` | 120 s |
| Recon headers (dims, voxel) | `<tilt-series dir>/reconstruction/*Apx.mrc` | 300 s |
| Attention strip | derived from jobs, run state, gates, disk | with each poll |
| Frame quality histograms | `<frame/tilt-series dir>/processed_items.json`, `*ctf_*series.settings` | 300 s |
| Template-matching scores | `template_matching/*/particles/*_particles.xml` | 600 s |
| Acquisition order and dose | `mdoc/*.mdoc` | 900 s |
| Tilt-series alignment | `<tiltstack dir>/*/*.aln`, `<tilt-series dir>/*.xml` | 300 s |
| Runs index (`--runs-parent`) | sibling `.opus_run_state.json` files | 300 s |

Phase names and order come from the local `opus-et-warp/scripts/manifest.yml`.
The attention strip uses the same names. The dashboard reads lifecycle status for
all species from run state. It polls disk progress for shared phases and the
species selected at launch with `--species-conf`. The validator reports its
`TM_LABEL` so these counts stay with the correct species. Older validators
without a label leave the counts unscoped. Unknown phases keep their identifiers.

The browser tab title stays live when the dashboard is in the background:
active job count plus a mark when a job fails or a source goes stale. The
palette follows the system color scheme (light/dark). The Config tab has a
filter box over keys and descriptions, and the log panel fetches 50 or 500
lines per stream with a refetch button. If several cluster sources fail at
once, the stale banner names each of them.

`/api/config` reads four things from three files and reports each
independently: a species conf that has been renamed or deleted leaves the
dataset facts and the species list intact and names the unreadable file in a
banner over the Config tab, rather than blanking every panel with no
explanation.

Jobs are listed live-first (RUNNING/PENDING before finished history), with a
**hide finished** toggle once history accumulates. The log panel names the job
it is showing and toggles between **stderr** and **stdout**; the newest failed
job's log opens by itself. Clicking anywhere on a job row opens its log.

In the Visual QC viewer, arrow keys (or the on-screen arrows) step through the
filtered images with a position counter; `Esc` closes.

`sacct` is polled alongside `squeue` because `squeue` forgets a job the moment
it finishes — without it, a completed or failed job would silently vanish
instead of showing its exit state.

The per-tilt-series table merges two lists rather than picking one. Name,
tilt count, tilt range and dose come from the `.tomostar` files -- the
imported truth, present from phase 1, with the tilt column index taken from
the STAR header (`_wrpAngleTilt #N`) rather than assuming a field order. CTF
columns come from WARP's cache, which holds only what it has processed, so a
series that is imported but not yet fitted still gets a row. Series dropped at
Gate 1 (`excluded_tomostar` in the run state) are marked **excluded**. A
strongly asymmetric range such as `-50 .. +34` is worth noticing: the
missing-wedge angles are directional and must not be sorted.

Dataset values that the conf computes when sourced (e.g.
`ALIGN_ANGPIX="$(awk "BEGIN {printf ..., $ANGPIX * $BINNING_FACTOR}")"`) are
resolved arithmetically: a bare `$VAR` reference and a `$A * $B` product are
the only two shapes recognised, and anything else is left as the literal
expression. The dashboard never sources a conf to expand them -- a read-only
viewer must not execute shell out of a file, so `$(rm -rf ~)` resolves to
nothing rather than running.

On clusters where `python3` is not on PATH in a non-interactive shell,
`validate.sh --json` cannot run and phase progress will show an error naming
the fix. Pass the environment prelude, e.g.:

```bash
--remote-init 'source ~/.bashrc && conda activate <env>'
```

Older SLURM (< 20.02) rejects `squeue --me`, so the user is selected with
`squeue -u "$(whoami)"` instead.

If the cluster becomes unreachable the dashboard keeps showing the last good
data behind a "stale" banner rather than blanking, and backs off its retries.

## Frames: CTF quality

The **Frames** tab answers the question `WarpTools filter_quality --settings
warp_frameseries.settings --histograms` answers, without running WarpTools.

It reads WARP's own quality cache -- `processed_items.json` in the frame-series
and tilt-series processing folders (from `pipeline.conf` or the `--*-dir`
options; `warp_frameseries/` and `warp_tiltseries/` by default) -- which is
where `filter_quality` reads from. If the tilt-series folder has no cache, the
defocus/astig/CTF-res/inclination columns and the sparklines stay empty and the
notes say which folder was read. Two reasons not to shell out to the tool itself:

- WarpTools is a .NET binary and its GC cannot reserve its address space under
  a login node's `ulimit -v`. It dies with *"Failed to create CoreCLR,
  HRESULT: 0x8007000E"* before printing anything. Submitting a SLURM job to
  draw a histogram is not what a status dashboard should do.
- The same per-movie numbers otherwise live in `warp_frameseries/*.xml`, which
  is ~200 MB for a 400-movie run. The cache is ~100 KB.

Nothing is re-estimated: every number shown is one WARP already wrote.

**Histograms** are drawn for defocus, astigmatism (the magnitude of WARP's
`AsX`/`AsY` components, which is the `DefocusDelta` the per-movie XML records),
CTF resolution, phase shift, motion, masked percentage and particle count --
but only for metrics that both exist and vary. A metric WARP never measured
(`null`, e.g. motion on single-frame data) and one that is identical
everywhere (phase shift with no phase plate) are named in a line under the
grid instead of drawn as an empty card. `null` is kept distinct from `0`: an
unmeasured metric is not a measured zero.

**CTF check** (last column, plus an attention item) flags a series whose fit
looks wrong: tilts piled at the search floor, tilts more than 1.5 um from the
series median (single low-dose tilts can lock onto the third CTF ring and fit
at a third of the true defocus), per-tilt scatter over 0.75 um, or a median
more than 1 um from the mdoc `TargetDefocus`. The search range is the one each
fit recorded (`*ctf_frameseries.settings`, `ctf_tiltseries.settings`), not the
defaults in the main `.settings`. Fits *at* the ceiling are not flagged per
tilt -- a true defocus can sit there -- but a range leaving less than 1 um of
margin around the target is raised once for the run. (2026-09: a 0.5-4 um
search around a 4 um target aliased many tilts to ~1.3 um while this table
looked normal.)

**Per tilt series** shows the tilt-series-level fit -- tilt range, defocus
range, astigmatism, CTF resolution, specimen inclination and the largest
alignment shift -- plus a sparkline of per-movie CTF resolution across the
series, on a scale shared by every row so the rows can be compared with each
other. Best resolution is at the top, so a drooping line is a series
degrading across its tilts.

Frames are grouped by the `Tlts` array each tilt series lists, never by
splitting a movie name on `_`. That is WARP's own mapping, so it holds for
`TS_034_01`, `Position_1_01`, `L1G1_ts_001_01` alike. A tilt WARP lists but
has no entry for stays a gap in the sparkline rather than shifting the
remaining tilts left.

**Worst CTF resolution** names the eight worst fits with their series. One bad
tilt rarely matters; several from one series is a reason to look at that
series.

## Template-matching scores

The score distribution is what Gate 2 turns on, and it exists in exactly one
place: `template_matching/<species>/particles/<TS>_particles.xml`. **Neither
STAR file carries it** -- not PyTOM's `star_files/` nor WARP's
`warp_star/*_warp.star`, both of which stop at coordinates and Euler angles.

Scores are binned on the cluster over the fixed [0, 1] domain of a correlation
coefficient, so no range scan is needed and 100 counts cross the wire instead
of thousands of floats per tilt series.

The bars are **log-scaled**, because the counts span orders of magnitude
(thousands at the noise peak against single digits in the tail) and the tail
is where the real particles are. The green curve is the cumulative count at or above each score,
which answers the actual question -- cut here, keep how many? -- without
needing the conf.

Each series reports whether it hit `extractCandidates --numberCandidates`,
read from the extraction log rather than guessed from round counts -- the cap
is set per series and need not be one number everywhere. When a particle file
holds *more* particles than its log claims, the log is stale (PyTOM re-run
without rewriting it) and the cap is reported as unknown rather than wrong.

## Dose and alignment

Accumulated dose comes from WARP's **tomostar** `_wrpDose`, which is already
cumulative e⁻/Å² per movie. SerialEM `ExposureDose` is often left at 0, so
summing the mdoc produces a vertical line at x=0; that field is used only
when it is actually filled in. Tomostar rows are typically geometric, so
acquisition order is the `_wrpDose` sort. Joined to the CTF resolution in
WARP's frame cache on the movie name (stem, so `.tif` still matches `.mrc`),
that gives resolution against dose (the damage curve) rather than against
tilt. Stage drift still comes from the mdoc when present. The scheme is
inferred from how often the tilt angle changes sign in acquisition order.

The **alignment** table reads AreTomo's `.aln` per series: fitted tilt axis,
per-tilt shift track, and the count of tilts discarded as too dark. WARP's own
`MaxShiftX/Y` is deliberately not shown beside it -- WARP imports this same
alignment and stores the same movement in angstrom. From
`warp_tiltseries/<TS>.xml` only `AreAnglesInverted` is taken; its `PlaneNormal`
inclination reproduces the `CtfInclination` the per-series table already shows.

## Visual QC

The **Visual QC** tab browses PNGs the pipeline produced: reconstructed
tomogram slices (`qc/<ts>_{xy,xz}.png`), the handedness montage, and
template-matching pick overlays (`gate2_qc/`, and nested folders such as
`qc/gate2_<species>/`).

A **check strip** (Reconstruction / Gate 1 / Gate 2 / …) is the primary
navigation: you are always in one check. The tab opens on the latest check
that has images, so Gate 2 is not buried under reconstruction. Within a check
every tilt series gets a row, so the eye runs down a column of the same view
across series — which is the actual QC question, *which one is bad?*. Dataset-
wide figures (template checks, all-series montages) sit in an **Overview** row,
not a fake tilt series. Clicking a row's label narrows to that series and
clicking it again restores the rest.

Images are shown as a **thumbnail grid**, not a list of filenames — a QC
browser is useless if you must open each image to find out what it holds.
Thumbnails are generated once on the cluster into `qc_thumbs/` (280 px colour
JPEG) and returned base64 in a single request. Clicking one opens the full
image in an overlay, captioned as series · species · view, with a filmstrip
of neighbours. Arrow keys step through the filtered images; `Esc` closes.

Renders you make here appear as **Rendered here**, above the archive; the
Render form itself is folded under the listing so browsing stays the default
job of the tab.

The archive is scanned **three levels deep** under `qc/`, `gate1_qc/` …
`gate4_qc/`, so overlays the pipeline wrote into `qc/gate2_j360/` are found
without copying them to the top level. A nested `gate2_*` folder is Gate 2,
not reconstruction. Species is taken from that folder name when the filename
does not carry one.

There are **two filters, not three**, plus a picks all/top-N chip when both
variants exist. `kind` and the source directory said almost the same thing
(`qc/` holds the slices, `gate2_qc/` the overlays), so filtering on both
narrowed nothing while costing two dropdowns. What remains is tilt series
(defaulting to *all*, so the comparison is the default view) and species,
which is the axis that actually splits the overlays.

The species filter is **strict about what the filenames (or folder) claim**.
A slice has no species and is never filtered out by one. An overlay whose
filename carries no species and whose folder names none either is matched
only by an explicit **unlabelled** chip, never by a species name, which
would be an attribution nothing on disk supports. The section says how many
are unattributed and that re-rendering produces labelled copies.

Only the discovered listing is servable: `/api/qc/image?path=…` matches the
requested path against that listing and refuses anything else with 403, so a
client path never builds a filesystem path. Images are fetched base64 over ssh,
so a large slice (a few MB) takes a moment.

### Rendering on demand

Pick a tilt series and a kind, then **Render**:

- **tomogram slices** → `qc_tools/slice_preview.py` → `qc_ondemand/<ts>[_z<N>]_{xy,xz}.png`.
  Set **z** (plane for the XY view) and **y** (plane for the XZ view); blank
  means central. The depth goes into the filename, so rendering another depth
  does not overwrite the previous one. Out-of-range values are clamped to the
  edge slice rather than failing.
- **TM pick overlay** → `qc_tools/tm_picks_overlay.py` → `qc_ondemand/<label>_<ts>_slab*.png`

For overlays you can set **slabs** (how many z-slabs to sample, 1–50),
**thickness** (tomogram px), **top-N** and **projection** (mean/min/max). These
are whitelisted and range-checked server-side before reaching the command line.

`tm_picks_overlay.py` **plans slab centres automatically**, evenly spaced across
the picks' z-range, so you choose how densely z is sampled rather than an
individual slab depth. Twelve slabs on a 500 px tomogram gives one roughly every
36 px. Naming an exact z would require adding a `--slab-z` option to the tool.

The overlay has its own **species** selector, so you can render FAS picks
without leaving the tab; it defaults to whatever the Config tab has selected.
The chosen conf's `TM_LABEL` and the pick-star path are resolved server-side,
never supplied by the browser. The tilt-series name is matched against the discovered tomostar listing
and additionally checked against `^[A-Za-z0-9][A-Za-z0-9._-]*$` before it can
reach a shell glob.

The depth controls require the deployed `qc_tools/slice_preview.py` to carry
`--z`/`--y`. Keep it in step with `opus-et-visualize/scripts/slice_preview.py`:

```bash
scp opus-et-visualize/scripts/slice_preview.py <CLUSTER_HOST>:<RUN_DIR>/qc_tools/
```

This **runs on the login node** (about 10–20 s per tomogram here) and needs
`--remote-init` where python3 is not on PATH non-interactively. New images
appear immediately — the QC source is invalidated rather than waiting out its
300 s TTL.


### Prerequisites for on-demand rendering

Browsing existing PNGs does not require remote scientific packages. The Render
buttons do: copy `opus-et-visualize/scripts/slice_preview.py` and
`tm_picks_overlay.py` into `$WORK_DIR/qc_tools/` on the cluster, and make sure the
remote `python3` has numpy, mrcfile and matplotlib. Use `--remote-init` to activate
an existing suitable environment if needed. These render operations run on the
SSH host; use pre-generated images if its login-node policy disallows this work.
Local thumbnail generation optionally uses Pillow; without it thumbnails may
be unavailable even when full PNGs are readable.
