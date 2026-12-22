<p align="center">
  <img src="assets/claude_scientist.png" width="150" alt="Pixel-art Claude in a lab coat and goggles at the bench"><br>
  <sub><em>Claude Code hosts the conductor in the demo.</em></sub>
</p>

# OPUS-ET-AGENT — agentic cryo-ET pipeline

The `opus-et-conductor` skill guides an agent in Claude Code, Codex, or Antigravity through
**WARP → AreTomo2 → PyTOM → OPUS-ET → M**. The agent runs reconstruction, prepares QC evidence,
and pauses for scientific sign-off. ChimeraX and ArtiaX place the refined molecules back inside the cell.

<p align="center">
  <img src="demo/qc/finale/finale_insitu_still.png" width="860" alt="Thousands of ribosomes (blue) and fatty-acid synthase (gold) placed at their refined poses inside one real tomogram"><br>
  <sub><em>The payoff — every ribosome (blue) and fatty-acid synthase (gold) placed back at its pose inside one real cell: <b>molecular sociology</b>, read straight off the data.&nbsp; ▶ <a href="demo/README.md#gate5">watch it rotate</a></em></sub>
</p>

<p align="center">
  <a href="https://www.youtube.com/watch?v=Kf_MkRYBOCo"><img src="https://img.youtube.com/vi/Kf_MkRYBOCo/maxresdefault.jpg" width="860" alt="Watch the OPUS-ET-AGENT demo walkthrough on YouTube"></a><br>
  <sub><em>▶ <a href="https://www.youtube.com/watch?v=Kf_MkRYBOCo"><b>Watch the demo walkthrough</b></a> — Claude Code drives the full cryo-ET pipeline end-to-end, pausing at each human gate for sign-off.</em></sub>
</p>

## The task — and why it matters

**Cryo-electron tomography (cryo-ET)** is the only technique that resolves macromolecules at
near-molecular detail *inside intact cells* — structural biology *in situ*, where you see not just
a molecule's shape but **where it sits and who it sits with** ("molecular sociology"). Getting
there means turning raw tilt-series — dose-fractionated movies of a frozen cell tilted in the
microscope — into 3D density maps of the molecules within: motion/CTF correction, tilt-series
alignment, tomogram reconstruction, particle picking, per-particle heterogeneity analysis, and
multi-particle refinement. That pipeline is long and fragile, spans half a dozen specialist
packages, and is gated by expert judgment at nearly every step — which is why in-cell structural
biology stays expensive and low-throughput.

**This project puts an AI agent in the driver's seat.** In the demo, Claude Code ran the whole chain
end-to-end. It discovered the toolchain, configured and submitted cluster jobs, and presented
QC evidence to the scientist for review at each checkpoint. On a real dataset ([EMPIAR-10988](https://www.ebi.ac.uk/empiar/EMPIAR-10988/))
it drove **two** molecular species to high resolution at once — the **ribosome to 7.76 Å** and
**fatty-acid synthase to 13.88 Å** — and mapped both back into the cell as *molecular sociology*.
Why it matters: a weeks-long, expert-only workflow becomes a reproducible, test-covered,
agent-driven one that still keeps the scientist in command of every call that matters — and
mapping molecules back into the cell turns isolated structures into a map of *who sits next to
whom*, where the crowding, exclusion zones, and neighbour relationships that purified structures
can't show make subtler in-cell molecular mechanisms discoverable.

**The whole arc at a glance** — raw movies → tomogram → picks → OPUS-ET states → M-refined maps →
the two molecules mapped back into the cell:

![pipeline overview](demo/qc/pipeline_strip.png)

## The gates

The conductor prepares the evidence. The scientist reviews it and records a decision at each checkpoint.

| Checkpoint | Scope | What the scientist reviews |
| --- | --- | --- |
| Gate 0 · Setup (`setup`) | Shared | Confirm acquisition settings, including pixel size and tomogram dimensions. |
| Gate 1 · Alignment and reconstruction (`alignment_qc`) | Shared | Review per-tomogram slices, tilt alignment, and agreement between the raw tilt, AreTomo and WARP volumes. |
| TM parameters (`tm_params`) | Per species | Choose the template, mask and search parameters. An optional single-tomogram sweep compares candidate settings before full matching. |
| Gate 2 · Picks (`picks_qc`) | Per species | Inspect pick overlays and scores, choose a threshold, and record excluded series. |
| Gate 3 · State selection (`state_selection`) | Per species | Compare OPUS-ET cluster maps and consistency metrics to select the states to refine. |
| Gate 4 · Resolution and refinement (`refine`) | Per species | Inspect the mask overlay and phase-randomization-corrected half-map FSC, then decide whether to proceed to M. |

After Gate 4, joint M refinement uses particles from the participating species to refine their shared tilt-series model. The demo calls this finale “Gate 5” and shows FAS improving from 25.6 Å to 13.88 Å. [Demo refinement results](demo/README.md#gate5)

## Components

- **opus-et-warp** — reconstruction engine (WARP / AreTomo2 / PyTOM / OPUS-ET / M), SLURM.
- **opus-et-analysis** — interpretation + QC tools (mask/FSC, k-means states, map consistency, pose parsing).
- **opus-et-conductor** — orchestration brain: run-state, checkpoints, monitor/diagnose loop.
- **opus-et-visualize** — in-cell ChimeraX/ArtiaX scenes (each map placed at every pose, colored by state/species).
- **opus-et-status** — local web dashboard: what is running, what failed, what is waiting on you.

## Architecture

The agent client runs `opus-et-conductor`. The diagram shows a desktop client connected to cluster and desktop MCP tools. Skills-only installations follow the same checkpoint protocol using the scripts directly.

```mermaid
flowchart TD
    Scientist["Scientist"]
    Agent["Claude Code, Codex or Antigravity<br/>opus-et-conductor"]
    Scientist -->|"Dataset, goals and checkpoint decisions"| Agent
    Agent -->|"QC evidence for review"| Scientist

    subgraph Cluster["Cluster"]
        Control["Cluster MCP tools<br/>Preflight, validate, submit, poll, diagnose"]
        Jobs["SLURM jobs · opus-et-warp<br/>Reconstruction, matching, training and refinement"]
        State[(".opus_run_state.json<br/>Approvals, exclusions, phases and job IDs")]
        Files["Outputs and logs<br/>Tomograms, picks, maps and QC"]
        Control -->|"Guarded submission"| Jobs
        Jobs --> Files
        Files -->|"Verify outputs"| Control
        Control -->|"Read and record progress"| State
    end

    Agent -->|"Submit, poll or recover a request"| Control
    Control -->|"Verified results or failure details"| Agent
    Agent -->|"Desktop MCP scene tools"| Scene["Local ChimeraX and ArtiaX<br/>Render maps at refined particle poses"]
    Files -->|"Transfer maps and poses"| Scene
    Scene -->|"In-cell view"| Scientist
    Dashboard["opus-et-status<br/>Local dashboard"] -.->|"Read progress and QC over SSH"| Cluster
```

**When a phase advances.** `opus_submit_phase` checks approvals and inputs, records a submission request, and tracks the SLURM job ID. If the scheduler reply is lost, retrying with the same request ID reconciles the original request. Once the jobs leave the queue, `opus_poll_jobs` moves the phase to `verifying`. The conductor checks outputs before marking it done and advancing. [Conductor workflow](opus-et-conductor/SKILL.md)

**How species share a run.** Reconstruction through Phase 5c is shared. From template matching onward, each species has its own phase records, approvals and particle export directory (by default `subtomo_<label>/`). An exclusion can apply to one species or the whole project. Joint M refinement checks refinement approval for all registered species and records one job with its participant list. [Checkpoint protocol](opus-et-conductor/references/gate_protocols.md)

## Getting started

Install all five OPUS-ET skills together for Claude Code, Codex, or Antigravity. They share the conductor’s run state, rules and [phase manifest](opus-et-warp/scripts/manifest.yml). Describe your dataset to `opus-et-conductor` to run the pipeline and review the evidence at each scientific gate. The conductor coordinates `opus-et-warp`, `opus-et-analysis` and `opus-et-visualize`. Use `opus-et-status` to inspect progress.

**Prerequisites**
- An agent that runs the skills. Supported clients include Antigravity, [Claude Code](https://code.claude.com/docs), and [Codex](https://developers.openai.com/codex/).
- **For a real run** — an HPC cluster (SLURM + GPUs) with the cryo-ET toolchain the skills drive: **WARP** (the [`alncat` fork](https://github.com/alncat/warp), required for `--dont_correct_ctf_3d` / `--output_ctf_csv`), **AreTomo2**, **PyTOM**, **OPUS-ET** (`dsdsh`), and **M** (`MTools` / `MCore`), each in its conda env. The conductor's preflight probes for these and reports whatever is missing — it does not install them.
- **For the in-cell finale** — a local **ChimeraX 1.10 + ArtiaX 0.7.0** desktop (the render runs locally, not on the cluster).

### Install and update with Git

From a checkout of this repository, run the installer once on your desktop. It detects installed clients. Use repeatable `--client codex`, `--client claude`, or `--client antigravity` to choose them explicitly.

```bash
git clone https://github.com/alncat/opus-et-agent.git
cd opus-et-agent
./tools/opus-et install
```

The installer puts `opus-et` in `~/.local/bin`. Add that directory to your shell's `PATH` or use the full path. From then on, run these commands from any directory, including a client's terminal:

```bash
opus-et update                 # update this machine from GitHub main
opus-et status                 # show installed revisions on this machine
opus-et update --remote super  # deploy the same commit to the SSH host
opus-et status --remote super  # verify desktop and cluster installations
```

The updater keeps its own Git checkout under `~/.local/share/opus-et/`. Codex and Claude skills link to the active release. Antigravity receives a complete plugin in its global plugin directory. When the Codex CLI is available, the installer registers the desktop MCP server and, with `--remote`, the SSH connection. An existing MCP entry with a different launch command is reported for review. Open a fresh client session after updating. [Antigravity global plugin directory](https://antigravity.google/docs/plugins/#manual-plugin-installation)

For a cluster install, supply the SSH alias on either `install` or `update`. Only the desktop fetches Git. The cluster receives a checksum-verified bundle, updates its stable MCP path, and links the five skills for Codex and Claude. Existing Agents and Kimi installations on that host are also migrated. Matching skill directories are backed up under `~/.local/share/opus-et/backups/` before conversion. If a copy has local changes, the updater identifies the directory so you can review or move it and retry. `status` checks installed files and identifies modified, missing or mixed installations.

### Manual Claude Code setup

Clone the repo and make the five skill directories discoverable by Claude Code — a skill is just a folder with a `SKILL.md`, auto-discovered from `.claude/skills/` (this project only) or `~/.claude/skills/` (everywhere). No registration step. Symlink (shown) or copy all five in together: status imports conductor from the sibling directory, and the shared agent rules ship in the conductor’s references directory. Demo assets remain in the cloned repository.

```bash
git clone https://github.com/alncat/opus-et-agent.git
cd opus-et-agent
mkdir -p .claude/skills
for s in opus-et-conductor opus-et-warp opus-et-analysis opus-et-visualize opus-et-status; do
  ln -s "../../$s" ".claude/skills/$s"   # or: cp -r "$s" ".claude/skills/$s"
done
```

### Manual Codex setup

From the root of your local OPUS-ET checkout, link the five skills so Codex can use them from any dataset directory. For a project-only install, set `skill_dir` to that project's `.agents/skills` directory. [Codex skill discovery](https://developers.openai.com/codex/skills/)

```bash
repo=$(git rev-parse --show-toplevel)
skill_dir="$HOME/.agents/skills"
mkdir -p "$skill_dir"
for skill in opus-et-conductor opus-et-warp opus-et-analysis opus-et-visualize opus-et-status; do
  ln -s "$repo/$skill" "$skill_dir/"
done
```

To use the MCP tools from desktop Codex, register the local server for visualization and the SSH server for cluster work. Run these commands from the checkout on your desktop. The `super` command uses the deployed plugin and an explicit Python path because its non-interactive SSH shell has no `python3` on `PATH`. For another cluster, substitute its SSH alias, interpreter and plugin path. [Codex MCP configuration](https://developers.openai.com/codex/mcp/)

```bash
codex mcp add opus-desktop -- python3 "$PWD/.agents/plugins/opus-et/scripts/mcp_server.py" --role desktop
codex mcp add opus-super -- ssh -T super '~/.local/share/uv/tools/kimi-cli/bin/python ~/.agents/plugins/opus-et/scripts/mcp_server.py --role cluster'
codex mcp list
```

Open a new Codex session and select `$opus-et-conductor`. To verify the connection against an existing run, give it the absolute project path on the cluster:

> Use $opus-et-conductor and the opus-super connection to read the existing run state at `<cluster project path>`. Report the execution host and the latest checkpoint. Keep this check read-only.

### Manual Antigravity setup

**Standalone Antigravity plugin.** From the checkout, run `python3 tools/build_antigravity_plugin.py dist/opus-et.zip`. The ZIP contains the MCP server, submission hook, shared rules and all five skill directories. Extract it into an empty directory before installing it on another machine. Set `OPUS_ET_PYTHON` to the scientific environment’s Python executable for NumPy-backed training configs, FSC and visualization.

**Desktop and cluster MCP connections.** The default connection runs all tools on one machine. For a desktop plus `super`, extract the same ZIP on each host and configure two connections as below. Replace the example install paths with the actual directories. Configure `OPUS_ET_PYTHON` on the host running the scientific tool.

```json
{
  "mcpServers": {
    "opus-desktop": {
      "command": "python3",
      "args": ["/absolute/local/opus-et/scripts/mcp_server.py", "--role", "desktop"]
    },
    "opus-super": {
      "command": "ssh",
      "args": ["-T", "super", "python3 /absolute/cluster/opus-et/scripts/mcp_server.py --role cluster"]
    }
  }
}
```

Preflight, project state, checkpoint decisions, validation and `opus_check_sbatch` belong to the cluster connection. Scene generation belongs to the desktop connection. Both can run analysis on locally accessible data. The handshake and tool results report the execution hostname. Supply that name as `expected_host` when an operation must run on a particular host. The SSH alias can differ from the login node’s hostname.

For a checkpoint decision, the server asks the scientist through the MCP client's confirmation form. The record includes the supplied reviewer name, decision time and confirmation channel. Clients without form support can open the checkpoint. The scientist then runs `python3 /path/to/opus-et-conductor/scripts/run_state.py confirm "$WORK_DIR" <gate>` in an interactive terminal on the project host.

### Plan the next step and check provenance

Call `opus_next_action` on the cluster with `{"work_dir":"/project/run","phase":"7","species":"ribo"}`. For grouped phases such as `M`, include the script basename. The recommendation uses saved state and current file hashes. It cannot submit a job, approve a gate or verify live queue and output status. A `validate` recommendation means to check readiness next.

Use the same `skill_dir` and `species_conf` for checkpoint review and submission, particularly when configuration files live outside the project. Review captures available pipeline and species configurations. Reopen the checkpoint if a reviewed file changes. Older approvals without fingerprints have no retrospective freshness guarantee.

New MCP submissions record SHA-256 fingerprints of the pipeline configuration, applicable species configuration and SLURM script. `opus_get_run_state` reports changes or missing files in `stale_phases` separately from job status. Whole-file checks include comments. They do not track sourced files, raw volumes or every environment variable. A retry with changed inputs stops for reconciliation. An intentional rerun needs a fresh request ID after review. All new submissions and dry runs require validation.

Preflight reports Python import failures under `environment.scientific_python` for the affected scientific tools. See the [offline decision benchmark](benchmarks/README.md) for replay and agent comparison instructions.

### Preview a pilot or state selection

Use the cluster’s `opus_submit_phase` after checking the proposed command with `opus_check_sbatch`. These examples validate and preview the job without submitting it. Replace the paths, species, tomogram and cluster indices with the reviewed values.

After Gate 1, test one active tomogram before approving `tm_params`. Use `opus_tm_auto_tune` for a parameter sweep.

```json
{"work_dir":"/project/run","phase":"tm_pilot","script":"tm_pilot.slurm","species":"ribo","species_conf":"/project/species_ribo.conf","tomo":"TS_034","dry_run":true}
```

After Gate 3 approves the chosen clusters, combine their particles before Phase 8c.

```json
{"work_dir":"/project/run","phase":"select_state","script":"select_state.slurm","species":"ribo","species_conf":"/project/species_ribo.conf","extra_exports":{"SELECT_CLUSTERS":"8 9"},"dry_run":true}
```

### Inspect geometry and picks through MCP

| Tool | Example arguments | Result |
| --- | --- | --- |
| `opus_check_geometry` | `{"work_dir":"/project/run"}` | Reads the recorded Phase 5c summary on the cluster. Each row includes the scale, correlations, recorded verdict, problems and available preview path. |
| `opus_evaluate_picks` | `{"work_dir":"/project/run","candidate":"ribo_scored.star","reference":"reference.star","tomo":"tomo6","radius_A":80}` | Scores existing picks and returns candidate and reference counts plus precision, recall and F1 at the best observed threshold. Choose the match radius for your target. |

Geometry reads report the last recorded measurements. A series with a missing or empty result JSON or preview PNG appears in `failed_series`. Its numerical verdict is reported separately. Use phase validation to check freshness and coverage before approving Gate 1. To recompute, pass `"action":"submit"` to `opus_check_geometry` and poll the returned job ID. Use a fresh `request_id` for a new run and reuse it on retry.

Pick evaluation runs on the host holding the STAR files. If a STAR lacks `rlnPixelSize`, supply its pixel size in Å with `coords_angpix` or `ref_angpix`. The best-F1 threshold describes agreement with the supplied reference set.

### Training and analysis through MCP

After picks QC approval, the cluster MCP connection accepts these tool calls. The examples preview each job.

| Tool | Example arguments |
| --- | --- |
| `opus_train` | `{"work_dir":"/project/run","species":"ribo","epochs":20,"dry_run":true}` |
| `opus_analyze` | `{"work_dir":"/project/run","species":"ribo","epoch":19,"clusters":20,"dry_run":true}` |

Omit `dry_run` to submit. Each tool returns a SLURM job ID. Use `opus_poll_jobs` to monitor it and verify the outputs after it leaves the queue. Run analysis after training has written the config, latent vectors and weights for the chosen epoch. The tools record training and analysis separately for each species.

Use `skill_dir` to select the configured WARP skill directory. The tools look there for `species_<label>.conf`, then `species.conf`, and check the label. Pass `species_conf` to select another file. Reuse the same arguments and request ID on retry. Use a new request ID for an intentional repeat. [Configuration](opus-et-warp/references/configuration.md)

### Start a run

Open your agent client in the working directory and give the conductor the dataset location.

> *"I have a cryo-ET dataset to process end-to-end, on my `<cluster>` cluster; frames + acquisition MDOCs are under `<DATA_DIR>`. Use the OPUS-ET conductor: preflight the toolchain, auto-detect the acquisition parameters, write and validate `pipeline.conf`, and begin the pipeline — pausing at each scientific checkpoint for my sign-off."*

Progress lives in `.opus_run_state.json`, so a fresh session can resume from disk. The [per-gate runbook](opus-et-conductor/references/demo_recording.md) gives the prompt for each checkpoint.

**Watch the run in a browser.** A pipeline run is hours of SLURM jobs, so `opus-et-status` puts the run's state on one page. It is stdlib-only Python — nothing to install, and nothing left running on the cluster:

```bash
python3 opus-et-status/scripts/status_server.py \
    --host <CLUSTER_HOST> --work-dir <RUN_DIR> --port 8080
```

Then open <http://127.0.0.1:8080>. `--host` is any SSH alias that already works without a password prompt; `--work-dir` is the run directory on the cluster. Where `python3` is not on `PATH` in a non-interactive shell, pass the environment prelude:

```bash
--remote-init 'source ~/.bashrc && conda activate <env>'
```

Nine tabs, in pipeline order: **Run** (gates, phases, SLURM jobs, log tails), **Frames** (per-movie CTF quality, dose, tilt-series alignment), **Dataset**, **Visual QC** (browse the QC images, or render new slices and pick overlays on demand), **Training**, **Inventory** (template-matching scores and the particle funnel), **Refinement** (gold-standard FSC), **Config** (allowlisted, type-checked edits to the tuning knobs) and **Runs**.

Everything shown is read from what the pipeline already wrote — WARP's `processed_items.json`, PyTOM's particle XML, the acquisition MDOCs, AreTomo's `.aln` files and the run's own `logs/` — so routine polling does not rerun processing. Generating missing thumbnails requires Pillow on the cluster login node; on-demand scientific rendering requires the remote dependencies listed in `opus-et-status/references/panels.md`. The server binds `127.0.0.1` and has **no authentication**: keep it local.

**Try it without a cluster.** The QC / analysis / viz tools are plain Python and test-covered — run the suite and browse the results bundle:

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/pytest          # run the complete regression suite
```

[`demo/README.md`](demo/README.md) tells the figure-by-figure scientific story.

## Results & demo

**Two molecules, resolved together and mapped back into the cell.** With one config change and no new code, the same pipeline drove a ribosome to **7.76 Å** and the far rarer fatty-acid synthase to **13.88 Å**, refined jointly in a single M population. *(Click any figure to jump to its full write-up in the [results bundle](demo/README.md).)*

<p align="center">
  <a href="demo/README.md#gate5"><img src="demo/qc/finale/m_refined_maps.png" width="860" alt="M-refined maps — ribosome 7.76 Å (blue) and FAS 13.88 Å D3 (gold), refined together at the same scale"></a><br>
  <a href="demo/README.md#gate5"><img src="demo/qc/finale/m_refined_fsc.png" width="700" alt="Gold-standard, phase-randomization-corrected FSC — ribosome 7.76 Å and FAS 13.88 Å at the 0.143 threshold"></a>
</p>

At **Gate 3**, OPUS-ET's latent space is clustered into 20 compositional states; the agent brings four converging, mostly template-free signals to name the genuine high-resolution core instead of trusting one biased score:

<p align="center">
  <a href="demo/README.md#gate3"><img src="demo/qc/gate3_states/ribo_state_gallery_3d.png" width="820" alt="20 k-means compositional-state maps from the OPUS-ET latent space, each fair-colored"></a>
</p>

The **same workflow generalizes to a second species, zero code changes.** Fatty-acid synthase is far sparser, so its latent space is clustered into 30 states — most are junk, and the clean **D3 barrels** (with their 3-fold central pore) stand out as the real high-resolution population:

<p align="center">
  <a href="demo/README.md#gate3b"><img src="demo/qc/gate3_states/fas_state_gallery_3d.png" width="820" alt="30 FAS k-means state maps — most junk, several resolving the D3 barrel with its 3-fold central pore"></a><br>
  <sub><em>The rarer molecule, same honest playbook — see the D3 barrels emerge from the junk clusters. <a href="demo/README.md#gate3b">Full write-up →</a></em></sub>
</p>

- **[demo/README.md](demo/README.md)** — the curated results bundle (Gates 1–5), figure by figure.

## Future directions

**State-resolved molecular sociology.** OPUS-ET's distinctive power is resolving each particle's
conformational/compositional **state**; the natural next step is to carry that per-particle state
into the in-cell map — colouring every placed molecule not just by *where* it sits but by *what
functional state it's in there*. Combining position with state turns the finale from a map of
locations into a map of *behaviour* — which ribosomes are actively translating and where, which
assemblies are engaged vs. idle — the biological context you can only read when you know both a
molecule's place and its state. Deeply integrating OPUS-ET this way is how OPUS-ET-AGENT delivers
progressively richer biological context over time.

## Acknowledgements

- **Anthropic** — for sponsoring this hackathon and for Claude; Claude Code drove the entire
  pipeline and built every tool here.
- **MRICS** — for the HPC compute this work ran on.
- **J. Mahamid lab** — for the cryo-ET dataset ([EMPIAR-10988](https://www.ebi.ac.uk/empiar/EMPIAR-10988/)).
