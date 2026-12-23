#!/bin/bash
#SBATCH --job-name=reconstruct_m_halfmaps
#SBATCH --partition=normal
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=8
#SBATCH --mem=32G
#SBATCH --time=08:00:00
#SBATCH --output=logs/reconstruct_m_halfmaps_%j.out
#SBATCH --error=logs/reconstruct_m_halfmaps_%j.err

# Phase 8c. Submit once for the complete Gate 3 selection.
SCRIPT_DIR="${SKILL_DIR:-$(cd "$(dirname "$0")/.." && pwd)}"
source "${SCRIPT_DIR}/pipeline.conf" || exit 1
SPECIES_CONF="${SPECIES_CONF:-${SCRIPT_DIR}/species.conf}"
source "$SPECIES_CONF" || exit 1
source ~/.bashrc
conda activate "$OPUSET_ENV" || exit 1
cd "$WORK_DIR" || exit 1
set -eu
export OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 OMP_NUM_THREADS=1
run="${OUTPUT_DIR_OVERRIDE:-$OUTPUT_DIR}"
selection="${M_SELECTION_STAR:-${OUT_STAR:-$run/sel_${TM_LABEL}.star}}"
args=(--run "$run" --selection "$selection" --epoch "${ANALYZE_EPOCH:?Set the selected epoch}"
      --out "${M_RECON_DIR:?Set M_RECON_DIR in species.conf}" --apix "$OUTPUT_ANGPIX"
      --workers "${SLURM_CPUS_PER_TASK:-1}" --seed "${M_SPLIT_SEED:-0}")
if [[ -n "${M_FRAME_JSON:-}" ]]; then
    args+=(--frame "$M_FRAME_JSON")
elif [[ "${M_AUTO_FRAME:-1}" == 1 ]]; then
    args+=(--auto-frame "${SYM:?Set SYM for frame fitting}" --diameter "${DIAMETER:?Set DIAMETER in A}")
elif [[ "$M_AUTO_FRAME" != 0 ]]; then
    echo 'ERROR: M_AUTO_FRAME must be 0 or 1' >&2
    exit 1
fi
if [[ -n "${M_FOURIER_RADIUS:-}" ]]; then args+=(--radius "$M_FOURIER_RADIUS"); fi
python "$SCRIPT_DIR/scripts/reconstruct_m_halfmaps.py" "${args[@]}"
echo "Next: prepare_m_halfmaps.slurm (Phase 8d)"
