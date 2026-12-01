#!/bin/bash
#SBATCH --job-name=tm_pilot
#SBATCH --partition=normal
#SBATCH --nodes=1
#SBATCH --ntasks=4
#SBATCH --cpus-per-task=4
#SBATCH --gres=gpu:4
#SBATCH --mem=256G
#SBATCH --time=48:00:00
#SBATCH --output=logs/tm_pilot_%j.out
#SBATCH --error=logs/tm_pilot_%j.err

# Run the ordinary TM stages against exactly one active series in fresh output directories.
set -e
SCRIPT_DIR="${SKILL_DIR:-$(cd "$(dirname "$0")/.." && pwd)}"
export SKILL_DIR="$SCRIPT_DIR"
if [[ $# == 0 && -n ${TM_TUNE_SPEC:-} ]]; then
    source "$SCRIPT_DIR/pipeline.conf"
    mkdir -p "$WORK_DIR/tm_pilots"
    sweep=$(mktemp -d "$WORK_DIR/tm_pilots/sweep.XXXXXXXX")
    echo "Sweep report directory: $sweep/results"
    exec "${OPUS_ET_PYTHON:-python3}" "${OPUS_TM_TUNER:-$SCRIPT_DIR/../opus-et-analysis/scripts/tm_auto_tune.py}" run \
        "$TM_TUNE_SPEC" --scripts "$SCRIPT_DIR/scripts" --out "$sweep/results"
fi
if [[ $# != 1 || ! $1 =~ ^[[:alnum:]_][[:alnum:]_.-]*$ ]]; then
    echo "Usage: sbatch tm_pilot.slurm <tomostar basename without extension>" >&2
    exit 2
fi
series=$1
source "$SKILL_DIR/pipeline.conf"
species_conf=${SPECIES_CONF:-"$SKILL_DIR/species.conf"}
species_conf=$(realpath "$species_conf")
source "$species_conf"
cd "$WORK_DIR"
TOMOSTAR_DIR=$(realpath "$TOMOSTAR_DIR")
input="$TOMOSTAR_DIR/$series.tomostar"
if [[ -f "$WORK_DIR/.opus_run_state.json" ]]; then
    eligible=$(python3 "$SCRIPT_DIR/scripts/apply_exclusions.py" --work-dir "$WORK_DIR" --input-dir "$TOMOSTAR_DIR" \
        --kind tomostar --species "$TM_LABEL" --action active) || exit 1
    grep -Fxq -- "$input" <<< "$eligible" || { echo "Series not eligible for $TM_LABEL: $series" >&2; exit 1; }
fi
if [[ ! -f "$input" ]]; then
    echo "No active tomostar at $input" >&2
    exit 1
fi

# Repeated or concurrent pilots must never reuse scores or scratch STARs.
mkdir -p "$WORK_DIR/tm_pilots"
pilot=$(mktemp -d "$WORK_DIR/tm_pilots/$series.XXXXXXXX")
echo "Pilot directory: $pilot"
mkdir "$pilot/tomostar"
cp -- "$input" "$pilot/tomostar/"
export SPECIES_CONF="$pilot/species.conf"
# Each phase sources the normal project configuration first. Preserve the resolved
# input paths before moving its working directory here.
{
    printf 'source %q || return 1\n' "$species_conf"
    for key in TILTSTACK_DIR TEMPLATE_MRC TM_MASK_MRC; do
        printf '%s=%q\n' "$key" "$(realpath "${!key}")"
    done
    if [[ -f "$ANGLE_LIST" ]]; then
        printf 'ANGLE_LIST=%q\n' "$(realpath "$ANGLE_LIST")"
    fi
    printf 'WORK_DIR=%q\n' "$pilot"
    printf '%s\n' 'TOMOSTAR_DIR="$WORK_DIR/tomostar"' 'TM_JOBS_DIR="$WORK_DIR/jobs"' \
        'TM_PARTICLES_DIR="$WORK_DIR/particles"'
} > "$SPECIES_CONF"

for stage in gen_tm_jobs_aretomo run_tm_sequential extract_tm_candidates_parallel; do
    bash "$SKILL_DIR/scripts/$stage.slurm"
done
source ~/.bashrc
conda activate "$PYTOM_ENV"
result="$pilot/${series}_scored.star"
python3 "$SKILL_DIR/scripts/tm_pilot_star.py" "$pilot/particles/${series}_particles.xml" "$result"
echo "Pilot candidate STAR: $result"

if [[ ${OPUS_PILOT_BACKGROUND:-0} == 1 ]]; then
    python3 - "$pilot" <<'PYBG'
import json, sys
from pathlib import Path
import numpy as np
from pytom.agnostic.io import read
base = Path(sys.argv[1])
scoremap, = (base / "jobs").rglob("scores_*.em")
sample = np.asarray(read(str(scoremap)))[::4, ::4, ::4]
sample = sample[np.isfinite(sample) & (sample != 0)]
if not sample.size or sample.std() == 0:
    sys.exit("No nonconstant score-map background")
(base / "background.json").write_text(json.dumps({"mean": float(sample.mean()), "std": float(sample.std())}))
PYBG
fi
if [[ -n ${OPUS_PILOT_RESULT:-} ]]; then printf '%s\n' "$result" > "$OPUS_PILOT_RESULT"; fi
