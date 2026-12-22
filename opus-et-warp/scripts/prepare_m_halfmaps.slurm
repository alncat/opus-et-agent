#!/bin/bash
#SBATCH --job-name=prep_halfmaps          # Job name
#SBATCH --partition=normal               # CPU partition
#SBATCH --nodes=1                        # Single node
#SBATCH --ntasks=1                       # Single task
#SBATCH --cpus-per-task=2                # CPU cores
#SBATCH --mem=16G                        # Memory
#SBATCH --time=00:30:00                  # Time limit
#SBATCH --output=logs/prep_halfmaps_%j.out
#SBATCH --error=logs/prep_halfmaps_%j.err

# =============================================================================
# Phase 8d: Prepare Half-Maps for M Refinement
# =============================================================================
# Verify the direct reconstruction and prepare a binary mask for M.

echo "============================================================"
echo "Prepare Half-Maps for M Refinement"
echo "Job ID: $SLURM_JOB_ID"
echo "Start time: $(date)"
echo "============================================================"
echo ""

# -----------------------------------------------------------------------------
# CONFIGURATION — source shared pipeline.conf + species.conf, then override per-script values
# -----------------------------------------------------------------------------
SCRIPT_DIR="${SKILL_DIR:-$(cd "$(dirname "$0")/.." && pwd)}"
source "${SCRIPT_DIR}/pipeline.conf" 2>/dev/null || { echo "ERROR: pipeline.conf not found. Set SKILL_DIR or copy pipeline.example.conf -> pipeline.conf and edit."; exit 1; }
SPECIES_CONF="${SPECIES_CONF:-${SCRIPT_DIR}/species.conf}"
source "$SPECIES_CONF" 2>/dev/null || { echo "ERROR: $SPECIES_CONF not found. Set SKILL_DIR or copy species.example.conf -> species.conf and edit."; exit 1; }

# Script-specific overrides
M_HALFMAP_THRESHOLD="${M_HALFMAP_THRESHOLD:-}"

# -----------------------------------------------------------------------------
# Setup
# -----------------------------------------------------------------------------

echo "Setting up environment..."

source ~/.bashrc
conda activate "$OPUSET_ENV" || exit 1

cd "$WORK_DIR" || exit 1
echo "Working directory: $(pwd)"
echo ""

# The direct path never searches for old fixed-subset maps.
if [[ -z "${M_INPUT_HALF1:-}" && -z "${M_INPUT_HALF2:-}" ]]; then
    set -eu
    : "${M_RECON_DIR:?Set M_RECON_DIR in species.conf}"
    python "$SCRIPT_DIR/scripts/reconstruct_m_halfmaps.py" verify "$M_RECON_DIR"
    [[ "$M_HALF1" -ef "$M_RECON_DIR/half1.mrc" && "$M_HALF2" -ef "$M_RECON_DIR/half2.mrc" &&
       "$M_PARTICLES_STAR" -ef "$M_RECON_DIR/poses.star" && "$M_MASK" == "$M_RECON_DIR/halfmap_mask.mrc" ]] ||
       { echo "ERROR: M inputs must refer to the same reconstruction directory"; exit 1; }
    # Generate a binary M mask. Use a separate soft mask for diagnostic FSC.
    tool="${M_MASK_TOOL:-$SCRIPT_DIR/../opus-et-analysis/scripts/gen_mask_from_map.py}"
    tmp=$(mktemp -d "$M_RECON_DIR/.mask.XXXXXXXX")
    trap 'rm -f "$tmp/mask.mrc" "$tmp/overlay.png" "$tmp/inputs.sha256"; rmdir "$tmp"' EXIT
    args=(--map "$M_RECON_DIR/consensus.mrc" --soft-edge 0 --dilate 1 --out "$tmp/mask.mrc" --qc "$tmp/overlay.png")
    if [[ -n "${M_HALFMAP_THRESHOLD:-}" ]]; then args+=(--threshold "$M_HALFMAP_THRESHOLD"); fi
    python "$tool" "${args[@]}"
    python "$SCRIPT_DIR/scripts/reconstruct_m_halfmaps.py" check-mask "$M_RECON_DIR" "$tmp/mask.mrc"
    mv "$tmp/mask.mrc" "$M_MASK"
    mv "$tmp/overlay.png" "$M_RECON_DIR/mask_overlay.png"
    (cd "$M_RECON_DIR" && sha256sum half1.mrc half2.mrc poses.star halfmap_mask.mrc) > "$tmp/inputs.sha256"
    mv "$tmp/inputs.sha256" "$M_RECON_DIR/inputs.sha256"
    echo "Gate 4: inspect $M_MASK and the two half-maps before M."
    exit 0
fi

# Compatibility for an explicitly supplied external pair with disjoint particle STARs.
if [[ -z "${M_INPUT_HALF1:-}" || -z "${M_INPUT_HALF2:-}" || -n "${M_RECON_DIR:-}" ]]; then
    echo "ERROR: supply both external maps and unset M_RECON_DIR, or use the Phase 8c bundle."
    exit 1
fi
if ! command -v dsdsh >/dev/null 2>&1; then
    echo "ERROR: dsdsh not found after activating $OPUSET_ENV"
    exit 1
fi

# -----------------------------------------------------------------------------
# Find half-maps
# -----------------------------------------------------------------------------

HALFMAP_BASE="$WORK_DIR/opuset/$TM_LABEL"

# Use the intended subset pair, never the first two files from multiple runs.
HALF1="$M_INPUT_HALF1"
HALF2="$M_INPUT_HALF2"
for half in "$HALF1" "$HALF2"; do
    if [ ! -s "$half" ]; then
        echo "ERROR: Missing or empty half-map: $half"
        echo "Set M_INPUT_HALF1 and M_INPUT_HALF2 to the intended disjoint subset outputs."
        exit 1
    fi
done
if [ "$HALF1" -ef "$HALF2" ]; then
    echo "ERROR: Half-maps refer to the same file; two independent subset maps are required."
    exit 1
fi

# -----------------------------------------------------------------------------
# Link half-maps
# -----------------------------------------------------------------------------

echo ""
echo "Linking half-maps to standardized names..."

python "$SCRIPT_DIR/scripts/halfmap_inputs.py" check "$HALF1" "$HALF2" \
    "$(dirname "$DATADIR")" --star1 "${M_INPUT_STAR1:-}" --star2 "${M_INPUT_STAR2:-}" || exit 1
mkdir -p "$HALFMAP_BASE" || exit 1
ln -sf "$(realpath "$HALF1")" "$HALFMAP_BASE/half1.mrc" || exit 1
ln -sf "$(realpath "$HALF2")" "$HALFMAP_BASE/half2.mrc" || exit 1

echo "  half1.mrc → $HALF1"
echo "  half2.mrc → $HALF2"

# -----------------------------------------------------------------------------
# Create mask (optional — only if threshold is set)
# -----------------------------------------------------------------------------

if [ -n "$M_HALFMAP_THRESHOLD" ]; then
    MASK_OUT="${M_MASK:-$HALFMAP_BASE/halfmap_mask.mrc}"

    echo ""
    echo "Creating mask from half1 with threshold=$M_HALFMAP_THRESHOLD..."

    dsdsh create_mask "$HALF1" \
        -o "$MASK_OUT" \
        --threshold "$M_HALFMAP_THRESHOLD" \
        


    if [ $? -ne 0 ] || [ ! -f "$MASK_OUT" ]; then
        echo "ERROR: Failed to create mask: $MASK_OUT"
        exit 1
    fi

    echo "  Mask: $MASK_OUT"
    ls -lh "$MASK_OUT"
else
    echo ""
    echo "WARNING: M_HALFMAP_THRESHOLD not set — skipping mask creation."
    echo "  Set it in species.conf and re-run, or create the mask manually:"
    echo "  dsdsh create_mask $HALFMAP_BASE/half1.mrc -o $HALFMAP_BASE/halfmap_mask.mrc --threshold <value> 
"
fi

# -----------------------------------------------------------------------------
# Summary
# -----------------------------------------------------------------------------

echo ""
echo "============================================================"
echo "Half-Map Preparation Complete"
echo "============================================================"
echo "End time: $(date)"
echo ""
echo "Outputs:"
echo "  half1.mrc: $HALFMAP_BASE/half1.mrc"
echo "  half2.mrc: $HALFMAP_BASE/half2.mrc"
if [ -n "$M_HALFMAP_THRESHOLD" ]; then
    echo "  mask:      $MASK_OUT"
fi
echo ""
echo "M_HALF1, M_HALF2, and M_MASK in species.conf default to these paths."
echo "  → Before M, complete Gate 4 and verify M_MASK exists; then start with warp_m_setup:"
echo "     sbatch --export=ALL,SKILL_DIR=\"$SCRIPT_DIR\" \"$SCRIPT_DIR/scripts/warp_m_setup.slurm\""
echo "============================================================"
