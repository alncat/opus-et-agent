#!/bin/bash
#SBATCH --job-name=warp_m_mask            # Job name
#SBATCH --partition=normal                # CPU partition
#SBATCH --nodes=1                         # Number of nodes
#SBATCH --ntasks=1                        # Number of tasks
#SBATCH --cpus-per-task=2                 # CPU cores per task
#SBATCH --mem=32G                         # Memory per node
#SBATCH --time=00:30:00                   # Time limit (30 minutes)
#SBATCH --output=logs/warp_m_mask_%j.out       # Standard output log
#SBATCH --error=logs/warp_m_mask_%j.err        # Standard error log

# =============================================================================
# update_mask: regenerate the soft mask from the current half-map filtered
# reconstruction. Run ONLY BETWEEN refinement passes — it reads
# <SPECIES_BASE>_filt.mrc, which is produced by MCore, so at least one
# warp_m_refine.slurm pass must have completed first. Running it after the
# final pass has no effect since no further refinement consumes the new mask.
# After running this, submit scripts/warp_m_refine.slurm for the next pass.
# =============================================================================

# -----------------------------------------------------------------------------
# CONFIGURATION — source shared pipeline.conf + species.conf, then override per-script values
# -----------------------------------------------------------------------------
SCRIPT_DIR="${SKILL_DIR:-$(cd "$(dirname "$0")/.." && pwd)}"
source "${SCRIPT_DIR}/pipeline.conf" 2>/dev/null || { echo "ERROR: pipeline.conf not found. Set SKILL_DIR or copy pipeline.example.conf -> pipeline.conf and edit."; exit 1; }
SPECIES_CONF="${SPECIES_CONF:-${SCRIPT_DIR}/species.conf}"
source "$SPECIES_CONF" 2>/dev/null || { echo "ERROR: $SPECIES_CONF not found. Set SKILL_DIR or copy species.example.conf -> species.conf and edit."; exit 1; }

# Script-specific values come from species.conf; override with environment vars if needed.
THRESHOLD="${M_MASK_THRESHOLD:-}"        # density threshold (inspect _filt.mrc)
DILATE="2"                               # dilation in pixels (soft-edge padding)
M_DIR="${M_DIR:-m}"                      # M workspace: M_DIR from pipeline.conf, else m/
MAP_OVERRIDE=""                          # absolute path; "" = use resolved species prefix

# -----------------------------------------------------------------------------
# Environment
# -----------------------------------------------------------------------------
source ~/.bashrc
conda activate "$WARP_ENV"
ulimit -v unlimited
export LD_LIBRARY_PATH="${CONDA_LIB}:${WARP_DIR}:$LD_LIBRARY_PATH"
export PATH="${WARP_DIR}:$PATH"
export WARP_FORCE_MRC_FLOAT32=1

cd "$WORK_DIR" || exit 1

source "$SCRIPT_DIR/scripts/m_guard.sh" || exit 1
POPULATION_FILE="${M_DIR}/${POPULATION_NAME}.population"
SPECIES_FILE=$(python3 "$SCRIPT_DIR/scripts/m_population.py" member "$POPULATION_FILE" "$SPECIES_BASE") || exit 1
SPECIES_DIR=$(dirname "$SPECIES_FILE")
MAP="${MAP_OVERRIDE:-${SPECIES_FILE%.species}_filt.mrc}"

if [ ! -f "$MAP" ]; then
    echo "ERROR: input map not found: $MAP"
    echo "       Either run a refinement pass first, or set MAP_OVERRIDE."
    exit 1
fi
if [ -z "$THRESHOLD" ]; then
    echo "ERROR: M_MASK_THRESHOLD is empty in $SPECIES_CONF."
    echo "       Inspect the filtered map and set a density threshold before updating the mask."
    exit 1
fi

echo "Updating mask for species: $(basename "$SPECIES_DIR")"
echo "  map:       $MAP"
echo "  threshold: $THRESHOLD"
echo "  dilate:    $DILATE"

MTools update_mask \
--population "$POPULATION_FILE" \
--species "$SPECIES_FILE" \
--map "$MAP" \
--threshold "$THRESHOLD" \
--dilate "$DILATE" || exit $?

echo ""
echo "Done. Next: re-run scripts/warp_m_refine.slurm to refine with the new mask."
