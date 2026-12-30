#!/bin/bash
#SBATCH --job-name=warp_m_species         # Job name
#SBATCH --partition=normal                # GPU partition
#SBATCH --nodes=1                         # Number of nodes
#SBATCH --ntasks=1                        # Number of tasks
#SBATCH --cpus-per-task=4                 # CPU cores per task
#SBATCH --mem=64G                         # Memory per node
#SBATCH --time=02:00:00                   # Time limit (2 hours)
#SBATCH --gres=gpu:1                      # create_species trains its denoiser on a GPU
#SBATCH --output=logs/warp_m_species_%j.out    # Standard output log
#SBATCH --error=logs/warp_m_species_%j.err     # Standard error log

# =============================================================================
# Step 2 of M refinement: create_species.
# Run once per species you want to add to the population. Multiple species can
# coexist in one population — re-run this script with a different SPECIES_BASE.
# =============================================================================

# Do not use set -e here; input checks below report explicit failures.

# -----------------------------------------------------------------------------
# CONFIGURATION — source shared pipeline.conf + species.conf, then override per-script values
# -----------------------------------------------------------------------------
SCRIPT_DIR="${SKILL_DIR:-$(cd "$(dirname "$0")/.." && pwd)}"
source "${SCRIPT_DIR}/pipeline.conf" 2>/dev/null || { echo "ERROR: pipeline.conf not found. Set SKILL_DIR or copy pipeline.example.conf -> pipeline.conf and edit."; exit 1; }
SPECIES_CONF="${SPECIES_CONF:-${SCRIPT_DIR}/species.conf}"
source "$SPECIES_CONF" 2>/dev/null || { echo "ERROR: $SPECIES_CONF not found. Set SKILL_DIR or copy species.example.conf -> species.conf and edit."; exit 1; }

# Script-specific values come from species.conf; override with environment vars if needed.
HALF1="${M_HALF1:-}"
HALF2="${M_HALF2:-}"
MASK="${M_MASK:-}"
PARTICLES_STAR="${M_PARTICLES_STAR:-}"
M_DIR="${M_DIR:-m}"                      # M workspace: M_DIR from pipeline.conf, else m/
TEMPORAL_SAMPLES=1

# -----------------------------------------------------------------------------
# Environment
# -----------------------------------------------------------------------------
source ~/.bashrc
conda activate "$WARP_ENV" || exit 1
ulimit -v unlimited
export LD_LIBRARY_PATH="${CONDA_LIB}:${WARP_DIR}:$LD_LIBRARY_PATH"
export PATH="${WARP_DIR}:$PATH"
export WARP_FORCE_MRC_FLOAT32=1

cd "$WORK_DIR" || exit 1

source "$SCRIPT_DIR/scripts/m_guard.sh" || exit 1
POPULATION_FILE="${M_DIR}/${POPULATION_NAME}.population"
if [ ! -f "$POPULATION_FILE" ]; then
    echo "ERROR: population not found: $POPULATION_FILE"
    echo "       Run scripts/warp_m_setup.slurm first."
    exit 1
fi

for label in HALF1 HALF2 MASK PARTICLES_STAR; do
    value="${!label}"
    if [ -z "$value" ]; then
        echo "ERROR: $label is empty. Fill M_${label} in $SPECIES_CONF."
        exit 1
    fi
done

for f in "$HALF1" "$HALF2" "$MASK" "$PARTICLES_STAR"; do
    if [ ! -f "$f" ]; then echo "ERROR: missing input: $f"; exit 1; fi
done

verify_import() (
    conda activate "${OPUSET_ENV:?Set OPUSET_ENV}" || exit 1
    python "$SCRIPT_DIR/scripts/verify_m_import.py" "$1" --population "$POPULATION_FILE" \
        --source "${PROCESSING_DIR:?Set PROCESSING_DIR}/${SOURCE_NAME:?Set SOURCE_NAME}.source" \
        --bundle "$M_RECON_DIR" --name "$SPECIES_BASE" --sym "$SYM" \
        --diameter "$DIAMETER" --apix "$ANGPIX_RESAMPLE"
)
if [[ "${M_VERIFY_ONLY:-0}" != 0 && "${M_VERIFY_ONLY:-0}" != 1 ]]; then
    echo "ERROR: M_VERIFY_ONLY must be 0 or 1"; exit 1
fi
if [[ -n "${M_RECON_DIR:-}" ]]; then
    [[ "$HALF1" -ef "$M_RECON_DIR/half1.mrc" && "$HALF2" -ef "$M_RECON_DIR/half2.mrc" &&
       "$MASK" -ef "$M_RECON_DIR/halfmap_mask.mrc" && "$PARTICLES_STAR" -ef "$M_RECON_DIR/poses.star" ]] ||
       { echo "ERROR: M input paths differ from the verified Phase 8d inputs"; exit 1; }
    # A truncated list can pass sha256sum -c while omitting a required input.
    (cd "$M_RECON_DIR" && set -o pipefail &&
        sha256sum half1.mrc half2.mrc poses.star halfmap_mask.mrc | cmp -s - inputs.sha256) ||
        { echo "ERROR: Phase 8d checksums are incomplete or M inputs have changed"; exit 1; }
    if [[ "${M_VERIFY_ONLY:-0}" == 1 ]]; then
        verify_import verify || exit 1
        exit 0
    fi
elif [[ "${M_VERIFY_ONLY:-0}" == 1 || -e "$POPULATION_FILE.import-pending" ]]; then
    echo "ERROR: Resolve the pending import with its Phase 8c bundle first."; exit 1
fi

if ! [[ "$ANGPIX_RESAMPLE" =~ ^[0-9]+\.?[0-9]*$ ]]; then
    echo "ERROR: ANGPIX_RESAMPLE must be a number (got: $ANGPIX_RESAMPLE)"
    exit 1
fi

# -----------------------------------------------------------------------------
# Create species
# -----------------------------------------------------------------------------
echo "Creating species: $SPECIES_BASE"
echo "  diameter:  $DIAMETER A"
echo "  symmetry:  $SYM"
echo "  lowpass:   $LOWPASS A"
echo "  resample:  $ANGPIX_RESAMPLE A"

if [[ -n "${M_RECON_DIR:-}" ]]; then
    verify_import begin || exit 1
fi
MTools create_species \
--population "$POPULATION_FILE" \
--name "$SPECIES_BASE" \
--diameter "$DIAMETER" \
--sym "$SYM" \
--temporal_samples "$TEMPORAL_SAMPLES" \
--half1 "$HALF1" \
--half2 "$HALF2" \
--mask "$MASK" \
--particles_relion "$PARTICLES_STAR" \
--angpix_resample "$ANGPIX_RESAMPLE" \
--lowpass "$LOWPASS" || exit 1

if [[ -n "${M_RECON_DIR:-}" ]]; then
    verify_import verify || exit 1
else
    echo "External half-maps: verify the imported species manually before refinement."
fi

echo ""
echo "Done. Next: sbatch --export=ALL,SKILL_DIR=\"$SCRIPT_DIR\" \"$SCRIPT_DIR/scripts/warp_m_refine.slurm\" (with SPECIES_BASE=$SPECIES_BASE)."
