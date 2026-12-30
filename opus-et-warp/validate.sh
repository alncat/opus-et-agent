#!/bin/bash
# =============================================================================
# Pipeline Pre-flight Validation — Phase-Aware
# =============================================================================
# Usage:
#   bash validate.sh                          # full validation
#   bash validate.sh --phase 1                # only Phase 1
#   bash validate.sh --phase 6 --species species_ribo.conf  # Phase 6, specific species
#   bash validate.sh --phase 7 --dry-run      # print commands, don't check paths
#   bash validate.sh --config-only --json     # value checks for dashboard edits
# =============================================================================

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
SCRIPTS="$SCRIPT_DIR/scripts"
ERRORS=0
WARNINGS=0

PHASE=""
SPECIES_CONF="${SPECIES_CONF:-$SCRIPT_DIR/species.conf}"
DRY_RUN=0
CONFIG_ONLY=0
BEFORE_SUBMIT=0

# --- parse args ---
JSON_MODE=0
export_keys=()
export_values=()
ASSUME_ENV=0            # --assume-env: skip env/tool existence checks (preflight owns them)
while [[ $# -gt 0 ]]; do
    case "$1" in
        --phase) PHASE="$2"; shift 2 ;;
        --before-submit) BEFORE_SUBMIT=1; shift ;;
        --expect-export)
            [[ "$2" =~ ^[A-Z_][A-Z_0-9]*$ ]] || exit 2
            export_keys+=("$2")
            export_values+=("${!2-}")
            shift 2 ;;
        --species) SPECIES_CONF="$2"; shift 2 ;;
        --dry-run) DRY_RUN=1; shift ;;
        --config-only) CONFIG_ONLY=1; DRY_RUN=1; ASSUME_ENV=1; shift ;;
        --json) JSON_MODE=1; shift ;;
        --assume-env) ASSUME_ENV=1; shift ;;
        *) echo "Unknown: $1"; exit 2 ;;
    esac
done

PIPELINE_CONF="${PIPELINE_CONF:-$SCRIPT_DIR/pipeline.conf}"

# --- JSON mode: record structured results, silence human output ---
JSON_TSV=""
if [ "$JSON_MODE" = "1" ]; then
    JSON_TSV="$(mktemp)"
    exec 3>&1        # save real stdout on fd 3
    exec 1>/dev/null # send all human output to the void
fi

json_record() {
    # status \t message \t phase \t done \t total
    [ "$JSON_MODE" = "1" ] || return 0
    printf '%s\t%s\t%s\t%s\t%s\n' \
        "$1" "${2//$'\t'/ }" "${3:-}" "${4:-}" "${5:-}" >> "$JSON_TSV"
}

# Step counter for banner progress (dry-run has one extra section)
STEP_NUM=0
if [ "$DRY_RUN" -eq 1 ]; then
    TOTAL_STEPS=9
else
    TOTAL_STEPS=8
fi

# --- helpers ---
red()    { echo -e "\033[31m$1\033[0m"; }
green()  { echo -e "\033[32m$1\033[0m"; }
yellow() { echo -e "\033[33m$1\033[0m"; }

banner() {
    ((STEP_NUM+=1))
    echo ""
    echo "============================================================"
    echo "[$STEP_NUM/$TOTAL_STEPS] $1"
    echo "============================================================"
}
fail()   { json_record fail "$1"; red "  ✗ $1"; ((ERRORS+=1)); return 0; }
pass()   { json_record pass "$1"; green "  ✓ $1"; }
warn()   { json_record warn "$1"; yellow "  ⚠ $1"; ((WARNINGS+=1)); return 0; }
info()   { json_record info "$1"; echo "  ⓘ $1"; }

is_number() { [[ "$1" =~ ^[0-9]+([.][0-9]+)?$ ]]; }

# Progress bar (only animated when stdout is a terminal)
PROGRESS_TTY=0
[ -t 1 ] && PROGRESS_TTY=1

progress_bar() {
    local current="$1" total="$2" msg="${3:-}"
    local width=30 pct=$((current * 100 / total))
    local filled=$((pct * width / 100))
    local empty=$((width - filled))
    local bar
    bar=$(printf '%*s' "$filled" '' | tr ' ' '=')
    bar+=$(printf '%*s' "$empty" '' | tr ' ' '-')
    printf "\r  [%s] %3d%% (%d/%d)" "$bar" "$pct" "$current" "$total"
    [ -n "$msg" ] && printf "  %s" "$msg"
}

progress_clear() {
    printf "\r%*s\r" 80 ''
}

scan_placeholders() {
    local file="$1"
    awk '
        /^[[:space:]]*#/ { next }
        /^[[:space:]]*echo[[:space:]]/ { next }
        {
            line = $0
            sub(/[[:space:]]+#.*/, "", line)
            if (line ~ /\/path\/to\// || line ~ /<[A-Za-z][A-Za-z0-9_.\/ -]*>/) {
                print FNR ":" $0
            }
        }
    ' "$file"
}

need_phase() {
    # exit 0 (true) if the given phase is needed given --phase N
    local p="$1"
    [ -z "$PHASE" ] && return 0
    [ "$PHASE" = "$p" ] && return 0
    return 1
}

# Read once. No eval, and no fallback that can silently skip a gate or check.
[ "$PHASE" = all ] && PHASE=""
if metadata=$(python3 "$SCRIPTS/phase_manifest.py" "${PHASE:-all}" 2>&1); then
    pass "Loaded manifest.yml"
else
    fail "Invalid phase manifest: $metadata"
    metadata=""
fi
while IFS='=' read -r key value; do
    case "$key" in
        scripts) phase_scripts="$value" ;;
        requires_species) phase_species="$value" ;;
        required_vars) phase_vars="$value" ;;
        required_tools) phase_tools="$value" ;;
        required_conda) phase_conda="$value" ;;
        checks) phase_checks="$value" ;;
        exclusions) phase_exclusions="$value" ;;
    esac
done <<< "$metadata"

need_species() { [ "$phase_species" = true ]; }
needs_check() { [[ " $phase_checks " == *" $1 "* ]]; }

submission_example() {
    local exports="ALL,SKILL_DIR=$SCRIPT_DIR" args=""
    if need_species; then exports="$exports,SPECIES_CONF=$SPECIES_CONF"; fi
    case "$1" in
        tm_pilot.slurm) args=' "${TOMO:?set the tomostar basename}"' ;;
        reconstruct_m_halfmaps.slurm) exports="$exports,"'ANALYZE_EPOCH=${ANALYZE_EPOCH:?set reviewed epoch}' ;;
        select_state.slurm) exports="$exports,"'SELECT_CLUSTERS=${SELECT_CLUSTERS:?set approved indices}' ;;
    esac
    echo "  sbatch --export=\"$exports\" \"$SCRIPT_DIR/scripts/$1\"$args"
}

need_tool() {
    local tool="$1" phase="$2"
    # only require the tool if validating a phase that needs it
    if need_phase "$phase"; then
        if [ -x "$tool" ] || command -v "$tool" >/dev/null 2>&1; then
            pass "$tool found"
        else
            fail "$tool not found (needed from Phase $phase)"
        fi
    else
        pass "$tool (skipped — Phase $phase)"
    fi
}

need_dir() {
    local path="$1" desc="$2" required_phase="$3"
    if need_phase "$required_phase"; then
        if [ -d "$path" ]; then
            pass "$desc"
        else
            fail "$desc missing: $path (needed for Phase $required_phase)"
        fi
    else
        pass "$desc (skipped — Phase $required_phase)"
    fi
}

maybe_dir() {
    local path="$1" desc="$2" phase="$3"
    if [ -d "$path" ]; then
        pass "$desc: $path"
    elif need_phase "$phase"; then
        warn "$desc not yet created: $path (will be created by scripts)"
    else
        pass "$desc (skipped — Phase $phase)"
    fi
}

# =============================================================================
# 1. Load config
# =============================================================================
banner "1. Loading configuration"

if [ ! -f "$PIPELINE_CONF" ]; then
    fail "pipeline.conf not found (copy pipeline.example.conf -> pipeline.conf and edit it)"
else
    pass "pipeline.conf found"
    source "$PIPELINE_CONF"

    # Ensure logs directory exists (all SLURM scripts write to logs/).
    # Only create it after WORK_DIR has been loaded and sanity-checked enough to
    # avoid accidentally writing to /logs when pipeline.conf is missing.
    if [ -n "$WORK_DIR" ] && [[ "$WORK_DIR" != /path/to/* ]]; then
        mkdir -p "$WORK_DIR/logs" 2>/dev/null || warn "Could not create logs directory: $WORK_DIR/logs"
    fi
fi

validated_species=""
if need_species; then
    if [ ! -f "$SPECIES_CONF" ]; then
        fail "Species config not found: $SPECIES_CONF (copy species.example.conf -> species_<label>.conf and pass --species)"
    else
        pass "$(basename "$SPECIES_CONF") found"
        if source "$SPECIES_CONF"; then
            validated_species="${TM_LABEL:-}"
        else
            fail "Could not load species config: $SPECIES_CONF"
        fi
    fi
else
    pass "Species config (skipped — Phase ${PHASE:-all})"
fi

# =============================================================================
# Check the inputs the selected phase will actually consume.
for i in "${!export_keys[@]}"; do
    key="${export_keys[$i]}"
    [[ "${!key-}" == "${export_values[$i]}" ]] ||
        fail "$key export conflicts with the loaded configuration. Edit the configuration or omit this export."
done

check_exclusions() {
    local kind="$1" dir="$2" details
    [ -n "$dir" ] || return 0
    if ! details=$(cd "$WORK_DIR" && python3 "$SCRIPTS/apply_exclusions.py" --work-dir . \
        --input-dir "$dir" --kind "$kind" --species "${TM_LABEL:-}" --action check 2>&1); then
        fail "Excluded series in $kind inputs or unreadable exclusion state: $details"
    fi
}
if [ "$CONFIG_ONLY" != 1 ] && [ -f "${WORK_DIR:-}/.opus_run_state.json" ]; then
    for kind in $phase_exclusions; do
        case "$kind" in
            tomostar) check_exclusions "$kind" "${TOMOSTAR_DIR:-}" ;;
            jobs) check_exclusions "$kind" "${TM_JOBS_DIR:-}" ;;
            particles) check_exclusions "$kind" "${TM_PARTICLES_DIR:-}" ;;
            star) check_exclusions "$kind" "${TM_STAR_DIR:-}" ;;
            export) check_exclusions "$kind" "${TM_WARP_DIR:-}" ;;
        esac
    done
fi

# 2. Placeholder and manifest checks
# =============================================================================
banner "2. Placeholder and manifest checks"
if [ "$CONFIG_ONLY" != "1" ]; then

# The selected epoch may come from the job export. Training and general
# config validation can run before a scientist chooses that epoch.
if [[ "$PHASE" == 8c && ! "${ANALYZE_EPOCH:-}" =~ ^(0|[1-9][0-9]*)$ ]]; then
    fail "Phase 8c requires ANALYZE_EPOCH set to the reviewed nonnegative epoch"
fi
if [[ "$PHASE" == 8c && -z "${M_FRAME_JSON:-}" ]]; then
    if [[ "${M_AUTO_FRAME:-1}" == 1 ]]; then
        [[ "${SYM:-}" =~ ^([Cc][1-9][0-9]?|[Dd]([2-9]|[1-9][0-9]))$ ]] ||
            fail "Set SYM to C1–C99 or D2–D99 for automatic frame fitting, or provide M_FRAME_JSON"
        [[ "${DIAMETER:-}" =~ ^[0-9]+([.][0-9]+)?$ && "$DIAMETER" =~ [1-9] ]] ||
            fail "Automatic frame fitting needs a positive DIAMETER in angstroms"
    elif [[ "$M_AUTO_FRAME" != 0 ]]; then
        fail "M_AUTO_FRAME must be 0 or 1"
    fi
fi
if [[ "$PHASE" == Mb ]]; then
    [[ "${M_VERIFY_ONLY:-0}" =~ ^[01]$ ]] || fail "M_VERIFY_ONLY must be 0 or 1"
    if [[ -n "${M_RECON_DIR:-}" ]]; then
        for var_name in PROCESSING_DIR SOURCE_NAME OPUSET_ENV; do
            [[ -n "${!var_name:-}" ]] || fail "Set $var_name for Phase Mb import verification"
        done
    elif [[ "${M_VERIFY_ONLY:-0}" == 1 ]]; then
        fail "M_VERIFY_ONLY requires M_RECON_DIR from the pending import"
    fi
fi
if [[ "$PHASE" == Mc || "$PHASE" == Mb ]]; then
    pending_dir="${M_DIR:-m}"
    [[ "$pending_dir" == /* ]] || pending_dir="$WORK_DIR/$pending_dir"
    pending_file="$pending_dir/$POPULATION_NAME.population.import-pending"
    if [[ "$PHASE" == Mb && "${M_VERIFY_ONLY:-0}" == 1 ]]; then
        [[ -f "$pending_file" ]] || fail "M_VERIFY_ONLY requires a pending import at $pending_file"
    elif [[ -e "$pending_file" ]]; then
        fail "Unverified species import. Resolve $pending_file before continuing."
    fi
fi

for conf_file in "$PIPELINE_CONF"; do
    if [ ! -f "$conf_file" ]; then
        continue
    fi
    issues=$(scan_placeholders "$conf_file")
    if [ -n "$issues" ]; then
        fail "Unresolved placeholders in $(basename "$conf_file"):"
        echo "$issues" | while read line; do echo "      $line"; done
    else
        pass "No placeholders in $(basename "$conf_file")"
    fi
done

if need_species && [ -f "$SPECIES_CONF" ]; then
    issues=$(scan_placeholders "$SPECIES_CONF")
    if [ -n "$issues" ]; then
        fail "Unresolved placeholders in $(basename "$SPECIES_CONF"):"
        echo "$issues" | while read line; do echo "      $line"; done
    else
        pass "No placeholders in $(basename "$SPECIES_CONF")"
    fi
fi

while IFS= read -r var_name; do
    [ -z "$var_name" ] && continue
    if [ -z "${!var_name+x}" ]; then
        fail "Required variable $var_name is not defined for Phase ${PHASE:-all}"
    elif [ -z "${!var_name}" ]; then
        fail "Required variable $var_name is empty for Phase ${PHASE:-all}"
    fi
done < <(printf '%s\n' $phase_vars)

# Match the activation in each selected script. Skip existence probes only
# when preflight has verified the environment or this is a dry run.
QC_ENV="${QC_ENV:-$OPUSET_ENV}"
for var_name in $phase_conda; do
    [[ "$PHASE" == Mb && "$var_name" == OPUSET_ENV && -z "${M_RECON_DIR:-}" ]] && continue
    env_name="${!var_name:-}"
    if [[ -z "$env_name" ]]; then
        [[ " $phase_vars " == *" $var_name "* ]] || fail "Set $var_name for Phase ${PHASE:-all}"
    elif [[ "$DRY_RUN" != 1 && "$ASSUME_ENV" != 1 ]]; then
        env_flag=-n
        [[ "$env_name" == /* ]] && env_flag=-p
        if ! command -v conda >/dev/null 2>&1; then
            fail "Conda unavailable to check $var_name=$env_name"
        elif conda run "$env_flag" "$env_name" /bin/true >/dev/null 2>&1; then
            pass "Conda environment available: $var_name=$env_name"
        else
            fail "Cannot run Conda environment $var_name=$env_name"
        fi
    fi
done

for s in $phase_scripts; do
    script="$SCRIPTS/$s"
    [ ! -f "$script" ] && fail "Missing script: $s" && continue
    issues=$(scan_placeholders "$script")
    if [ -n "$issues" ]; then
        fail "$s: unresolved placeholders"
        echo "$issues" | while read line; do echo "      $line"; done
    fi
done

fi # full preflight checks; config-only validates loaded values below

# =============================================================================
# 3. Environment paths (always needed)
# =============================================================================
if [ "$DRY_RUN" != "1" ]; then
    banner "3. Environment paths"

    [ -d "$WORK_DIR" ] && pass "WORK_DIR: $WORK_DIR" || fail "WORK_DIR not found: $WORK_DIR"
    if [ "$ASSUME_ENV" = "1" ]; then
        info "WarpTools / CONDA_LIB — assumed present (preflight verified; --assume-env)"
    else
        [ -x "$WARP_DIR/WarpTools" ] && pass "WarpTools: $WARP_DIR/WarpTools" || fail "WarpTools not found"
        [ -f "$CONDA_LIB/libstdc++.so.6" ] && pass "CONDA_LIB" || fail "CONDA_LIB/libstdc++.so.6 not found"
    fi
else
    banner "3. Environment paths"
    info "Skipped in --dry-run mode"
fi

# =============================================================================
# 4. Tools — phase-aware
# =============================================================================
if [ "$DRY_RUN" != "1" ]; then
    banner "4. Required tools"

  if [ "$ASSUME_ENV" = "1" ]; then
    info "Required tools — assumed present (preflight verified; --assume-env)"
  else
    while IFS= read -r tool_name; do
        [ -z "$tool_name" ] && continue
        case "$tool_name" in
            WarpTools)
                if [ -x "$WARP_DIR/WarpTools" ]; then
                    pass "WarpTools found: $WARP_DIR/WarpTools"
                else
                    fail "WarpTools not found at WARP_DIR/WarpTools"
                fi
                ;;
            AreTomo2)
                if [ -x "$ARETOMO_EXE" ] || command -v "$ARETOMO_EXE" >/dev/null 2>&1; then
                    pass "AreTomo2 found: $ARETOMO_EXE"
                else
                    fail "AreTomo2 not found: $ARETOMO_EXE"
                fi
                ;;
            dsdsh)
                if command -v dsdsh >/dev/null 2>&1 || \
                   (command -v conda >/dev/null 2>&1 && conda run -n "$OPUSET_ENV" which dsdsh >/dev/null 2>&1); then
                    pass "dsdsh found (in PATH or OPUSET_ENV=$OPUSET_ENV)"
                else
                    fail "dsdsh not found (expected in PATH or OPUSET_ENV=$OPUSET_ENV)"
                fi
                ;;
            MTools|MCore)
                if command -v "$tool_name" >/dev/null 2>&1 || [ -x "$WARP_DIR/$tool_name" ]; then
                    pass "$tool_name found"
                else
                    fail "$tool_name not found (expected in PATH or WARP_DIR)"
                fi
                ;;
            create_template.py|create_mask.py|localization.py|convert.py|extractCandidates.py|headerPyTom)
                if command -v "$tool_name" >/dev/null 2>&1 || \
                   (command -v conda >/dev/null 2>&1 && conda run -n "$PYTOM_ENV" which "$tool_name" >/dev/null 2>&1); then
                    pass "$tool_name found (in PATH or PYTOM_ENV=$PYTOM_ENV)"
                else
                    fail "$tool_name not found (expected in PATH or PYTOM_ENV=$PYTOM_ENV)"
                fi
                ;;
            torchrun)
                if command -v torchrun >/dev/null 2>&1 || \
                   (command -v conda >/dev/null 2>&1 && conda run -n "$OPUSET_ENV" which torchrun >/dev/null 2>&1); then
                    pass "torchrun found (in PATH or OPUSET_ENV=$OPUSET_ENV)"
                else
                    fail "torchrun not found (expected in PATH or OPUSET_ENV=$OPUSET_ENV)"
                fi
                ;;
            *)
                if command -v "$tool_name" >/dev/null 2>&1; then
                    pass "$tool_name found"
                else
                    warn "$tool_name not found by generic PATH check"
                fi
                ;;
        esac
    done < <(printf '%s\n' $phase_tools)
  fi
else
    banner "4. Required tools"
    info "Skipped in --dry-run mode"
fi

# =============================================================================
# 5. Project directories — phase-aware
# =============================================================================
if [ "$DRY_RUN" != "1" ]; then
    banner "5. Project directories"

    need_dir "$WORK_DIR/mdoc"                         "MDOC dir"                  1
    need_dir "$FRAMESERIES_DIR"                       "Frame series dir"          1
    need_dir "$TOMOSTAR_DIR"                          "Tomostar dir"              2
    need_dir "$TILTSTACK_DIR"                         "Tiltstack dir"             3
    need_dir "$WORK_DIR/warp_tiltseries/reconstruction" "Recon dir"               5
    need_dir "$TEMPLATES_DIR"                         "Templates dir"             6

    maybe_dir "$TM_JOBS_DIR"        "TM jobs dir"        6
    maybe_dir "$TM_PARTICLES_DIR"   "TM particles dir"   6
    maybe_dir "$TM_STAR_DIR"        "TM star_files dir"  6
    maybe_dir "$TM_WARP_DIR"        "TM warp_star dir"   6
    maybe_dir "$DATADIR"            "Subtomogram dir"    7
else
    banner "5. Project directories"
    info "Skipped in --dry-run mode"
fi

# =============================================================================
# 6. Derived values
# =============================================================================
banner "6. Derived value sanity"

echo "  ANGPIX:           $ANGPIX Å"
echo "  BINNING_FACTOR:   ${BINNING_FACTOR}x"
echo "  ALIGN_ANGPIX:     $ALIGN_ANGPIX Å"
echo "  TOMO_DIMS:        ${TOMO_DIM_X:-?} × ${TOMO_DIM_Y:-?} × ${TOMO_DIM_Z:-?} (unbinned)"

# If AreTomo output exists, show actual binned dims
ali_sample=$(find "$TILTSTACK_DIR" -name "*_ali.mrc" -type f -print -quit 2>/dev/null)
dim_args=()
dim_status="Phase 3.5 done"
if [[ "$BEFORE_SUBMIT" == 1 && "$PHASE" == 3.5 && "$CONFIG_ONLY" != 1 ]]; then
    dim_args=(--inputs-only)
    dim_status="Phase 3.5 inputs ready"
    [ -n "$ali_sample" ] || fail "Phase 3.5 needs AreTomo *_ali.mrc volumes"
    [ -f "$TILTSERIES_SETTINGS" ] || fail "Phase 3.5 needs tilt-series settings"
fi
# Alignment QC precedes the dimension update and only reads the tilt stacks.
if [[ "$CONFIG_ONLY" != 1 && "$PHASE" != 3c && -n "$ali_sample" && -f "$TILTSERIES_SETTINGS" ]]; then
    ali_files=()
    while IFS= read -r -d '' ali_file; do
        ali_files+=("$ali_file")
    done < <(find "$TILTSTACK_DIR" -name "*_ali.mrc" -type f -print0)
    if check_output=$(conda run -n "$PYTOM_ENV" python \
        "$SCRIPTS/warp_settings.py" check-dimensions \
        "$TILTSERIES_SETTINGS" "${FRAMESERIES_DIR}.settings" \
        "$ALIGN_ANGPIX" "${ali_files[@]}" "${dim_args[@]}" 2>&1); then
        pass "$check_output ($dim_status)"
    else
        fail "Phase 3.5 geometry mismatch: $check_output"
    fi
fi

if need_species; then
    echo "  DIAMETER:         $DIAMETER Å"
    echo "  TM_BOX_SIZE:      $TM_BOX_SIZE px (at ALIGN_ANGPIX)"
    echo "  SUBTOMO_BOX_SIZE: $SUBTOMO_BOX_SIZE px (at OUTPUT_ANGPIX)"
    echo "  ANGPIX_RESAMPLE:  $ANGPIX_RESAMPLE Å (M refinement working px; default=ANGPIX, set coarser for speed)"
    echo "  TEMPLATERES:      $TEMPLATERES px"
fi

# Sampling contract: ANGPIX stays the raw pixel recorded at frame import, and
# ALIGN_ANGPIX = ANGPIX × BINNING_FACTOR. Replacing ANGPIX with a working pixel
# size after import is the 2026-09 bug; every WARP/TM phase script refuses it too.
if [ -f "${FRAMESERIES_DIR}.settings" ]; then
    contract_args=("${FRAMESERIES_DIR}.settings" "$ANGPIX" "$BINNING_FACTOR" "$ALIGN_ANGPIX")
    [ -f "$TILTSERIES_SETTINGS" ] && contract_args+=(--settings "$TILTSERIES_SETTINGS")
    if contract_output=$(python3 "$SCRIPTS/warp_settings.py" contract "${contract_args[@]}" 2>&1); then
        pass "$contract_output"
    else
        fail "Sampling contract: $contract_output"
    fi
fi

# CTF_VOLTAGE has no default: WARP would silently fit at 300 kV
if [[ "${CTF_VOLTAGE:-}" =~ ^(80|100|120|200|300)$ ]]; then
    pass "CTF_VOLTAGE=$CTF_VOLTAGE kV"
else
    fail "CTF_VOLTAGE='${CTF_VOLTAGE:-}' must be set to the microscope voltage (80, 100, 120, 200 or 300 kV)"
fi

# Defocus search must bracket the collection defocus (mdoc TargetDefocus)
if ctf_range=$(python3 "$SCRIPTS/warp_settings.py" ctf-range "$MDOC_DIR" \
        --min "${CTF_DEFOCUS_MIN:-}" --max "${CTF_DEFOCUS_MAX:-}" 2>&1); then
    read -r ctf_dmin ctf_dmax ctf_target <<< "$ctf_range"
    pass "CTF defocus search ${ctf_dmin}-${ctf_dmax} µm (collection target ${ctf_target:-unknown} µm)"
else
    fail "CTF defocus search: $ctf_range"
fi

# CTF_RANGE_MAX ≥ 2×ANGPIX
if is_number "$ANGPIX" && is_number "$CTF_RANGE_MAX"; then
    min_ctf=$(awk "BEGIN {printf \"%.2f\", 2 * $ANGPIX}")
    if awk "BEGIN {exit !($CTF_RANGE_MAX >= $min_ctf)}"; then
        pass "CTF_RANGE_MAX=$CTF_RANGE_MAX ≥ 2×ANGPIX=$min_ctf"
    else
        fail "CTF_RANGE_MAX=$CTF_RANGE_MAX < 2×ANGPIX=$min_ctf"
    fi
fi

# Box sanity (species vars only)
if need_species; then
    if needs_check tm_box && is_number "$TM_BOX_SIZE" && is_number "$ALIGN_ANGPIX" && is_number "$DIAMETER"; then
        tm_box_ang=$(awk "BEGIN {printf \"%.0f\", $TM_BOX_SIZE * $ALIGN_ANGPIX}")
        if awk "BEGIN {exit !($tm_box_ang >= $DIAMETER)}"; then
            pass "TM box covers particle: ${tm_box_ang}Å ≥ ${DIAMETER}Å"
        else
            fail "TM box (${tm_box_ang}Å) smaller than particle (${DIAMETER}Å)"
        fi
    fi
    if is_number "$SUBTOMO_BOX_SIZE" && is_number "$OUTPUT_ANGPIX" && is_number "$DIAMETER"; then
        sub_box_ang=$(awk "BEGIN {printf \"%.0f\", $SUBTOMO_BOX_SIZE * $OUTPUT_ANGPIX}")
        if awk "BEGIN {exit !($sub_box_ang >= $DIAMETER)}"; then
            pass "Subtomo box covers particle: ${sub_box_ang}Å ≥ ${DIAMETER}Å"
        else
            fail "Subtomo box (${sub_box_ang}Å) smaller than particle (${DIAMETER}Å)"
        fi
    fi
    if [ -n "$TEMPLATERES" ] && [ -n "$SUBTOMO_BOX_SIZE" ] && [ "$TEMPLATERES" != "$SUBTOMO_BOX_SIZE" ]; then
        info "Decoder size TEMPLATERES=$TEMPLATERES differs from export box $SUBTOMO_BOX_SIZE; check decoder sizing and DOWNSAMPLE_FRAC"
    fi
fi

# =============================================================================
# 7. Phase-completion checks — per-tomostar verification
# =============================================================================
banner "7. Phase completion status"

# Helper: for each tomostar, check that required outputs exist
check_per_ts() {
    local phase="$1" desc="$2"; shift 2
    local ts_ok=0 ts_total=0 ts_missing=0

    local -a members
    local ts_file listing
    members=()
    if [[ "$phase" == 6* || "$phase" == 7 ]] && [[ -n "${TM_LABEL:-}" && -f "$WORK_DIR/.opus_run_state.json" ]]; then
        listing=$(python3 "$SCRIPTS/apply_exclusions.py" --work-dir "$WORK_DIR" --input-dir "$TOMOSTAR_DIR" \
            --kind tomostar --species "$TM_LABEL" --action active) || { fail "Cannot read active series for $TM_LABEL"; return; }
        while IFS= read -r ts_file; do
            [[ -f "$ts_file" ]] && members+=("$ts_file")
        done <<< "$listing"
    else
        for ts_file in "$TOMOSTAR_DIR"/*.tomostar; do
            [[ -f "$ts_file" ]] && members+=("$ts_file")
        done
    fi
    local ts_count=${#members[@]}
    if [ "$ts_count" -eq 0 ]; then
        info "Phase $phase: no tomostar files to check ($desc)"
        return
    fi

    local ts_idx=0
    for ts_file in "${members[@]}"; do
        ((ts_total+=1))
        ((ts_idx+=1))

        if [ "$PROGRESS_TTY" -eq 1 ]; then
            progress_bar "$ts_idx" "$ts_count" "$desc"
        fi

        local ts_name=$(basename "$ts_file" .tomostar)
        local ok=1
        for pattern in "$@"; do
            # pattern can contain __TS__ which gets replaced with the ts_name
            local expanded="${pattern//__TS__/$ts_name}"
            if ! compgen -G "$expanded" >/dev/null 2>&1; then
                ok=0
                break
            fi
        done
        if [ "$ok" -eq 1 ]; then
            ((ts_ok+=1))
        else
            ((ts_missing+=1))
        fi
    done

    # Clear progress bar before printing result
    if [ "$PROGRESS_TTY" -eq 1 ]; then
        progress_clear
    fi

    json_record phase_completion "$desc" "$phase" "$ts_ok" "$ts_total"
    if [ "$ts_ok" -eq "$ts_total" ]; then
        pass "Phase $phase done: $ts_ok/$ts_total tomograms ($desc)"
    elif [ "$ts_ok" -gt 0 ]; then
        warn "Phase $phase partial: $ts_ok/$ts_total tomograms ($desc) — $ts_missing missing"
    else
        info "Phase $phase not yet run: 0/$ts_total tomograms ($desc)"
    fi
}

# Phase 1: frame series CTF — at least one .xml per frameseries
check_phase_output() {
    local phase="$1" desc="$2"; shift 2
    local found=0 total=0
    for pattern in "$@"; do
        ((total+=1))
        if compgen -G "$pattern" >/dev/null 2>&1; then
            ((found+=1))
        fi
    done
    if [ "$total" -gt 0 ]; then
        json_record phase_completion "$desc" "$phase" "$found" "$total"
        if [ "$found" -eq "$total" ]; then
            pass "Phase $phase output found ($desc)"
        elif [ "$found" -gt 0 ]; then
            warn "Phase $phase partially done: $found/$total outputs found ($desc)"
        else
            info "Phase $phase not yet run ($desc)"
        fi
    fi
}

if [ "$DRY_RUN" != "1" ]; then
    check_phase_output 1 "frame series CTF" \
        "$FRAMESERIES_DIR"/*.xml

    check_phase_output 2 "tomostar files" \
        "$TOMOSTAR_DIR"/*.tomostar

    # Phase 3: per-tomostar — _ali.mrc, .tlt, .xf for each tomostar
    check_per_ts 3 "AreTomo output" \
        "$TILTSTACK_DIR/__TS__/__TS___ali.mrc" \
        "$TILTSTACK_DIR/__TS__/__TS__.tlt" \
        "$TILTSTACK_DIR/__TS__/__TS__.xf"

    # Phase 3c: AreTomo reports no residual for a global alignment and its shift
    # track cannot tell a stage jump from a lost track; the image check decides.
    if needs_check alignment; then
        aln_total=0; aln_have=0
        for ts_file in "$TOMOSTAR_DIR"/*.tomostar; do
            [ -f "$ts_file" ] || continue
            ((aln_total++))
            ts_name=$(basename "$ts_file" .tomostar)
            [ -f "$TILTSTACK_DIR/$ts_name/$ts_name.xf" ] && ((aln_have++))
        done
        if [[ "$BEFORE_SUBMIT" == 1 && "$PHASE" == 3c ]]; then
            [ "$aln_total" -gt 0 ] || fail "Phase 3c alignment QC has no active tomostars"
            for ts_file in "$TOMOSTAR_DIR"/*.tomostar; do
                [ -f "$ts_file" ] || continue
                ts_name=$(basename "$ts_file" .tomostar)
                for suffix in st xf rawtlt; do
                    input="$TILTSTACK_DIR/$ts_name/$ts_name.$suffix"
                    [ -f "$input" ] || fail "Phase 3c alignment QC missing input: $input"
                done
            done
            info "Phase 3c alignment QC will generate a new report"
        elif [ "$aln_total" -gt 0 ] && [ "$aln_have" -eq "$aln_total" ]; then
            aln_done=0
            aln_tsv="$WORK_DIR/gate1_qc/alignment_metrics.tsv"
            if [ ! -f "$aln_tsv" ]; then
                fail "Phase 3c alignment QC not run — sbatch --export=ALL,SKILL_DIR=\"$SCRIPT_DIR\" \"$SCRIPT_DIR/scripts/warp_alignment_qc.slurm\" before importing alignments"
            else
                aln_fail=$(awk -F'\t' 'NR > 1 && $2 != "pass" {print $1}' "$aln_tsv" | tr '\n' ' ')
                aln_n=$(awk 'NR > 1' "$aln_tsv" | wc -l | tr -d ' ')
                if [ -n "$aln_fail" ]; then
                    fail "Phase 3c alignment QC failed for: $aln_fail (see gate1_qc/alignment/*_alignment.png)"
                elif [ "$aln_n" -ne "$aln_total" ]; then
                    fail "Phase 3c alignment QC has $aln_n rows for $aln_total active tilt series — rerun with QC_MAX=0"
                else
                    aln_invalid=""
                    for ts_file in "$TOMOSTAR_DIR"/*.tomostar; do
                        [ -f "$ts_file" ] || continue
                        ts_name=$(basename "$ts_file" .tomostar)
                        d="$TILTSTACK_DIR/$ts_name"
                        result="$WORK_DIR/gate1_qc/alignment/${ts_name}_alignment.json"
                        if [ ! -f "$result" ] || [ ! -f "$d/$ts_name.st" ] || \
                           [ ! -f "$d/$ts_name.rawtlt" ] || [ "$d/$ts_name.xf" -nt "$result" ] || \
                           [ "$d/$ts_name.st" -nt "$result" ] || [ "$d/$ts_name.rawtlt" -nt "$result" ] || \
                           [ "$result" -nt "$aln_tsv" ] || \
                           ! python3 -c '
import json, math, sys
try:
    r = json.load(open(sys.argv[1]))
    valid = (r.get("pass") is True and r.get("xf") == sys.argv[2]
             and r.get("stack") == sys.argv[3] and r.get("tilt_file") == sys.argv[4]
             and math.isclose(float(r["stack_angpix"]), float(sys.argv[5]), rel_tol=1e-9))
except (OSError, ValueError, TypeError, KeyError, AttributeError):
    valid = False
sys.exit(0 if valid else 1)
' "$result" "$d/$ts_name.xf" "$d/$ts_name.st" "$d/$ts_name.rawtlt" "$ALIGN_ANGPIX"; then
                            aln_invalid="$aln_invalid $ts_name"
                        fi
                    done
                    if [ -n "$aln_invalid" ]; then
                        fail "Phase 3c alignment QC missing, stale or mismatched for:$aln_invalid — rerun scripts/warp_alignment_qc.slurm"
                    else
                        aln_done=$aln_total
                        pass "Phase 3c alignment QC: every tilt on its neighbours' track for all $aln_n tilt series"
                    fi
                fi
            fi
            json_record phase_completion "alignment QC" "3c" "$aln_done" "$aln_total"
        elif [ -n "$PHASE" ]; then
            fail "Phase 3c alignment QC needs .xf files for all active series ($aln_have/$aln_total found)"
        fi
    fi

    # Phase 5: per-tomostar — WARP reconstruction for each tomostar
    check_per_ts 5 "WARP reconstruction" \
        "$WORK_DIR/warp_tiltseries/reconstruction/__TS__"_*Apx.mrc

    # Once both volumes exist, require image geometry QC before Phase 6.
    if needs_check geometry; then
        phase3_ok=0; phase5_ok=0; ts_total=0
        # Pre-count for progress bar
        ts_cmp_count=0
        for ts_file in "$TOMOSTAR_DIR"/*.tomostar; do
            [ -f "$ts_file" ] && ((ts_cmp_count++))
        done
        ts_cmp_idx=0
        for ts_file in "$TOMOSTAR_DIR"/*.tomostar; do
            [ ! -f "$ts_file" ] && continue
            ((ts_total++))
            ((ts_cmp_idx++))
            if [ "$PROGRESS_TTY" -eq 1 ]; then
                progress_bar "$ts_cmp_idx" "$ts_cmp_count" "Checking Phase 3/5 outputs"
            fi
            ts_name=$(basename "$ts_file" .tomostar)
            if compgen -G "$TILTSTACK_DIR/$ts_name/${ts_name}_ali.mrc" >/dev/null 2>&1 && \
               compgen -G "$TILTSTACK_DIR/$ts_name/${ts_name}.tlt" >/dev/null 2>&1 && \
               compgen -G "$TILTSTACK_DIR/$ts_name/${ts_name}.xf" >/dev/null 2>&1; then
                ((phase3_ok++))
            fi
            if compgen -G "$PROCESSING_DIR/reconstruction/${ts_name}_*Apx.mrc" >/dev/null 2>&1; then
                ((phase5_ok++))
            fi
        done
        if [ "$PROGRESS_TTY" -eq 1 ] && [ "$ts_cmp_count" -gt 0 ]; then
            progress_clear
        fi
        if [[ "$BEFORE_SUBMIT" == 1 && "$PHASE" == 5c ]]; then
            # This job produces the report. Check the inputs it will actually open.
            rec_tag=$(awk -v px="$ALIGN_ANGPIX" 'BEGIN {printf "%.2f", px}')
            [ "$ts_total" -gt 0 ] || fail "Phase 5c geometry QC has no active tomostars"
            [ -f "${FRAMESERIES_DIR}.settings" ] || fail "Missing frame settings: ${FRAMESERIES_DIR}.settings"
            for ts_file in "$TOMOSTAR_DIR"/*.tomostar; do
                [ -f "$ts_file" ] || continue
                ts_name=$(basename "$ts_file" .tomostar)
                for vol in "$TILTSTACK_DIR/$ts_name/${ts_name}_ali.mrc" "$PROCESSING_DIR/reconstruction/${ts_name}_${rec_tag}Apx.mrc"; do
                    [ -f "$vol" ] || fail "Phase 5c geometry QC missing input: $vol"
                done
            done
            info "Phase 5c geometry QC will generate a new report"
        elif [ "$ts_total" -gt 0 ] && [ "$phase3_ok" -eq "$ts_total" ] && [ "$phase5_ok" -eq "$ts_total" ]; then
            echo ""
            # Phase 5c: matching dimensions/headers are not enough (2026-09: WARP
            # showed a 2x-magnified central half); the image geometry QC decides.
            geom_done=0
            geom_tsv="$WORK_DIR/gate1_qc/geometry_metrics.tsv"
            if [ ! -f "$geom_tsv" ]; then
                fail "Phase 5c geometry QC not run — sbatch --export=ALL,SKILL_DIR=\"$SCRIPT_DIR\" \"$SCRIPT_DIR/scripts/warp_geometry_qc.slurm\" before template matching"
            else
                geom_fail=$(awk -F'\t' 'NR > 1 && $2 != "pass" {print $1}' "$geom_tsv" | tr '\n' ' ')
                geom_n=$(awk 'NR > 1' "$geom_tsv" | wc -l | tr -d ' ')
                if [ -n "$geom_fail" ]; then
                    fail "Phase 5c geometry QC failed for: $geom_fail (see gate1_qc/geometry/*_geometry.png)"
                elif [ "$geom_n" -ne "$ts_total" ]; then
                    fail "Phase 5c geometry QC has $geom_n rows for $ts_total active tilt series — rerun with QC_MAX=0"
                else
                    geom_invalid=""
                    rec_tag=$(awk "BEGIN {printf \"%.2f\", $ALIGN_ANGPIX}")
                    for ts_file in "$TOMOSTAR_DIR"/*.tomostar; do
                        [ -f "$ts_file" ] || continue
                        ts_name=$(basename "$ts_file" .tomostar)
                        rec="$PROCESSING_DIR/reconstruction/${ts_name}_${rec_tag}Apx.mrc"
                        ali="$TILTSTACK_DIR/$ts_name/${ts_name}_ali.mrc"
                        result="$WORK_DIR/gate1_qc/geometry/${ts_name}_geometry.json"
                        preview="$WORK_DIR/gate1_qc/geometry/${ts_name}_geometry.png"
                        if ! awk -F'\t' -v ts="$ts_name" 'NR > 1 && $1 == ts {n++; if ($2 == "pass") p++} END {exit !(n == 1 && p == 1)}' "$geom_tsv" || \
                           [ ! -f "$result" ] || [ ! -s "$preview" ] || [ ! -f "$rec" ] || \
                           [ "$rec" -nt "$result" ] || [ "$ali" -nt "$result" ] || \
                           [ "$ts_file" -nt "$result" ] || \
                           [ "${FRAMESERIES_DIR}.settings" -nt "$result" ] || \
                           [ "$result" -nt "$geom_tsv" ] || \
                           ! python3 -c 'import json,sys; r=json.load(open(sys.argv[1])); sys.exit(0 if r.get("pass") is True and r.get("warp") == sys.argv[2] and r.get("ali") == sys.argv[3] else 1)' "$result" "$rec" "$ali"; then
                            geom_invalid="$geom_invalid $ts_name"
                        fi
                    done
                    if [ -n "$geom_invalid" ]; then
                        fail "Phase 5c geometry QC missing, stale or mismatched for:$geom_invalid — rerun scripts/warp_geometry_qc.slurm"
                    else
                        geom_done=$ts_total
                        pass "Phase 5c geometry QC: raw tilt, AreTomo and WARP agree for all $geom_n tilt series"
                    fi
                fi
            fi
            json_record phase_completion "image geometry QC" "5c" "$geom_done" "$ts_total"
        elif [ -n "$PHASE" ]; then
            fail "Phase 5c geometry QC needs complete active inputs ($phase3_ok/$ts_total aligned, $phase5_ok/$ts_total reconstructed)"
        fi
    fi

    if need_species; then
        check_phase_output "6a" "template" \
            "$TEMPLATE_MRC"
        check_phase_output "6b" "sphere mask" \
            "$TM_MASK_MRC"

        # Phase 6c: per-tomostar — job.xml for each tomostar
        check_per_ts "6c" "TM job XMLs" \
            "$TM_JOBS_DIR/__TS__/job.xml"

        # Phase 6d: per-tomostar — scores and angles for each tomostar
        check_per_ts "6d" "TM scores+angles" \
            "$TM_JOBS_DIR/__TS__/scores_*.em" \
            "$TM_JOBS_DIR/__TS__/angles_*.em"

        # Phase 6e: per-tomostar — extracted particles
        check_per_ts "6e" "extracted particles" \
            "$TM_PARTICLES_DIR/__TS___particles.xml"

        # Phase 6f: per-tomostar — STAR conversion
        check_per_ts "6f" "STAR files" \
            "$TM_STAR_DIR/__TS__.star"

        # Phase 6g: per-tomostar — WARP-compatible STAR
        check_per_ts "6g" "WARP STAR files" \
            "$TM_WARP_DIR/__TS___warp.star"

        # Phase 7: per-tomostar — exported subtomograms + combined STAR
        check_per_ts 7 "exported subtomograms" \
            "$DATADIR/__TS__/"*.mrc
        check_phase_output 7 "combined export STAR" \
            "$EXPORT_STAR"

        check_phase_output "8a" "training mask" \
            "$TRAINING_MASK_MRC"

        check_phase_output "8b" "training output" \
            "$WORK_DIR/$OUTPUT_DIR"/weights.*.pkl

        if [ -n "${M_RECON_DIR:-}" ]; then
            check_phase_output "8c" "direct reconstruction" \
                "$M_RECON_DIR/half1.mrc" "$M_RECON_DIR/half2.mrc" \
                "$M_RECON_DIR/poses.star" "$M_RECON_DIR/consensus.mrc" "$M_RECON_DIR/reconstruction.json"
            check_phase_output "8d" "M mask and verified inputs" \
                "$M_RECON_DIR/halfmap_mask.mrc" "$M_RECON_DIR/inputs.sha256"
        else
            check_phase_output "8d" "half-maps for M" \
                "${M_HALF1:-$WORK_DIR/opuset/$TM_LABEL/half1.mrc}" \
                "${M_HALF2:-$WORK_DIR/opuset/$TM_LABEL/half2.mrc}"
        fi
    fi
else
    info "Skipped in --dry-run mode"
fi

# =============================================================================
# 8. Dry-run command summary
# =============================================================================
if [ "$DRY_RUN" = "1" ] && [ "$CONFIG_ONLY" != "1" ]; then
    banner "8. Dry-run — Phase ${PHASE:-all}"
    echo ""
    echo "  ── Configuration ──"
    echo "  pipeline.conf:    $PIPELINE_CONF"
    need_species && echo "  species conf:     $SPECIES_CONF"
    echo ""
    echo "  ── Resolved paths ──"
    echo "  WORK_DIR:           $WORK_DIR"
    echo "  WARP_DIR:           $WARP_DIR"
    echo "  ANGPIX:             $ANGPIX Å | BINNING: ${BINNING_FACTOR}x | ALIGN_ANGPIX: $ALIGN_ANGPIX Å"
    need_species && echo "  TM_LABEL:           $TM_LABEL"
    need_species && echo "  DIAMETER:           $DIAMETER Å"
    need_species && echo "  TM_BOX_SIZE:        $TM_BOX_SIZE px (at ALIGN_ANGPIX)"
    need_species && echo "  SUBTOMO_BOX_SIZE:   $SUBTOMO_BOX_SIZE px (at OUTPUT_ANGPIX=$OUTPUT_ANGPIX)"
    need_species && echo "  TEMPLATERES:        $TEMPLATERES px"
    need_species && echo "  TEMPLATE_MRC:       $TEMPLATE_MRC"
    need_species && echo "  TM_MASK_MRC:        $TM_MASK_MRC"
    need_species && echo "  TRAINING_MASK_MRC:  $TRAINING_MASK_MRC"
    need_species && echo "  EXPORT_STAR:        $EXPORT_STAR"
    need_species && echo "  DATADIR:            $DATADIR"
    need_species && echo "  OPUSET_OUT_DIR:     $OPUSET_OUT_DIR"
    echo ""
    echo "  ── Tilt series (from tomostar) ──"
    ts_count=0
    for ts_file in "$TOMOSTAR_DIR"/*.tomostar; do
        [ ! -f "$ts_file" ] && continue
        ((ts_count+=1))
    done
    echo "  Count: $ts_count"
    if [ "$ts_count" -gt 0 ] && [ "$ts_count" -le 5 ]; then
        for ts_file in "$TOMOSTAR_DIR"/*.tomostar; do
            [ ! -f "$ts_file" ] && continue
            echo "    - $(basename "$ts_file" .tomostar)"
        done
    fi
    echo ""
    echo "  ── Slurm submit commands ──"
    for s in $phase_scripts; do
        submission_example "$s"
    done
    echo ""
    echo "  ── Key command preview ──"
    case "${PHASE:-all}" in
        3a) echo "  WarpTools ts_stack --angpix $ALIGN_ANGPIX" ;;
        3b) echo "  AreTomo2 -InMrc TS_XXX.st -OutMrc TS_XXX_ali.mrc -VolZ $((TOMO_DIM_Z / BINNING_FACTOR)) -AlignZ $((TOMO_DIM_Z / BINNING_FACTOR * 40 / 100)) -AngFile TS_XXX_neg.rawtlt" ;;
        3c)  echo "  python scripts/alignment_qc.py --stack TS.st --xf TS.xf --tilts TS.rawtlt --angpix $ALIGN_ANGPIX --aln TS.st.aln" ;;
        3.5) echo "  python scripts/warp_settings.py update-from-mrc <tilt.settings> <frame.settings> $ALIGN_ANGPIX <AreTomo _ali.mrc files>" ;;
        3)   echo "  WarpTools ts_stack --angpix $ALIGN_ANGPIX"; echo "  AreTomo2 ... -AngFile TS_XXX_neg.rawtlt" ;;
        4)   echo "  WarpTools ts_import_alignments --alignment_angpix $ALIGN_ANGPIX" ;;
        5a)  echo "  WarpTools ts_defocus_hand --check  (CTF_HAND=${CTF_HAND:-auto}; stops on failure, NaN or ambiguity)"; echo "  WarpTools ts_defocus_hand --set_flip|--set_noflip && WarpTools ts_ctf --voltage ${CTF_VOLTAGE:-?} --range_high $CTF_RANGE_MAX" ;;
        5b)  echo "  WarpTools ts_reconstruct --angpix $ALIGN_ANGPIX" ;;
        5c)  echo "  python scripts/geometry_qc.py --ali TS_ali.mrc --warp TS_${ALIGN_ANGPIX}Apx.mrc --tomostar TS.tomostar --frame-settings warp_frameseries.settings" ;;
        5)   echo "  WarpTools ts_defocus_hand --check  (CTF_HAND=${CTF_HAND:-auto}; stops on failure, NaN or ambiguity)"; echo "  WarpTools ts_defocus_hand --set_flip|--set_noflip && WarpTools ts_ctf --voltage ${CTF_VOLTAGE:-?} --range_high $CTF_RANGE_MAX"; echo "  WarpTools ts_reconstruct --angpix $ALIGN_ANGPIX" ;;
        6a)  echo "  create_template.py -f '$INPUT_MRC' -d '$TEMPLATES_DIR' -o '${TM_LABEL}_tm.mrc' -s $ANGPIX --map-spacing $MAP_ANGPIX -b $BINNING_FACTOR -x $TM_BOX_SIZE" ;;
        6b)
            if [ -f "$TEMPLATE_MRC" ]; then
                tpl_info=$(conda run -n "$PYTOM_ENV" headerPyTom "$TEMPLATE_MRC" 2>/dev/null | grep 'Number of columns' || true)
                if [ -n "$tpl_info" ]; then
                    tdim=$(echo "$tpl_info" | awk '{print $(NF-2)}')
                    echo "  create_mask.py -o '$TM_MASK_MRC' -b $tdim -r $MASK_RADIUS -s ${MASK_SIGMA:-1}"
                else
                    echo "  create_mask.py -o '$TM_MASK_MRC' -b <template_dim> -r $MASK_RADIUS -s ${MASK_SIGMA:-1}"
                fi
            else
                echo "  create_mask.py -o '$TM_MASK_MRC' -b <from template> -r $MASK_RADIUS -s ${MASK_SIGMA:-1}"
            fi
            ;;
        6c)  echo "  Loop tomostar/*.tomostar → job.xml per TS_XXX (gen_tm_jobs_aretomo.slurm)" ;;
        6d)  echo "  mpiexec -n 4 localization.py -j job.xml -x ${TM_SPLIT_X:-2} -y ${TM_SPLIT_Y:-2} -z ${TM_SPLIT_Z:-1} --gpuID 0,1,2,3   (per TS_XXX)" ;;
        6e)  echo "  extractCandidates.py --tm-dir ... --num-candidates $NUM_CANDIDATES --mask-radius ${EXTRACT_MASK_RADIUS:-14} --template $TEMPLATE"; echo "    → reads scores_${TEMPLATE}.em / angles_${TEMPLATE}.em per TS" ;;
        6f)  echo "  convert.py -f TS_XXX_particles.xml --outname TS_XXX.star --pixelSize $COORDS_ANGPIX --binPyTom <Origin MRC voxel / COORDS_ANGPIX> -o star" ;;
        6g)  echo "  dsdsh convert_pytom TS_XXX.star TS_XXX   (→ TS_XXX_warp.star)" ;;
        6)
            echo "  create_template.py -f '$INPUT_MRC' -d '$TEMPLATES_DIR' -o '${TM_LABEL}_tm.mrc' -s $ANGPIX --map-spacing $MAP_ANGPIX -b $BINNING_FACTOR -x $TM_BOX_SIZE"
            echo "  create_mask.py -o '$TM_MASK_MRC' -b <template_dim> -r $MASK_RADIUS -s ${MASK_SIGMA:-1}"
            echo "  gen_tm_jobs_aretomo.slurm → job.xml per TS_XXX"
            echo "  mpiexec -n 4 localization.py -j job.xml -x ${TM_SPLIT_X:-2} -y ${TM_SPLIT_Y:-2} -z ${TM_SPLIT_Z:-1} --gpuID 0,1,2,3   (per TS_XXX)"
            echo "  extractCandidates.py --tm-dir ... --num-candidates $NUM_CANDIDATES --mask-radius ${EXTRACT_MASK_RADIUS:-14} --template $TEMPLATE"
            echo "  convert.py -f TS_XXX_particles.xml --outname TS_XXX.star --pixelSize $COORDS_ANGPIX --binPyTom <Origin MRC voxel / COORDS_ANGPIX> -o star"
            echo "  dsdsh convert_pytom TS_XXX.star TS_XXX   (→ TS_XXX_warp.star)"
            ;;
        7)
            echo "  WarpTools ts_export_particles --output_angpix $OUTPUT_ANGPIX --box $SUBTOMO_BOX_SIZE --diameter $DIAMETER --coords_angpix $COORDS_ANGPIX"
            echo "    → $EXPORT_STAR"
            echo "    → $DATADIR/TS_XXX/*.mrc"
            ;;
        8a)
            echo "  dsdsh create_mask (sample subtomo from DATADIR) -o '$TRAINING_MASK_MRC'"
            echo "    --sphere-radius ${SPHERE_RADIUS:-<auto>} --soft-edge $MASK_SOFT_EDGE"
            ;;
        8b)
            echo "  torchrun --nproc_per_node=$NUM_GPUS -m cryodrgn.commands.train_tomo_dist \\"
            echo "    '$EXPORT_STAR' --poses ${POSE_PKL:-<auto>} -n $NUM_EPOCHS -b $BATCH_SIZE \\"
            echo "    --zdim $ZDIM --zaffinedim $ZAFFINEDIM --lr $LEARNING_RATE \\"
            echo "    --num-gpus $NUM_GPUS --multigpu --beta-control $BETA_CONTROL \\"
            echo "    -o '$OPUSET_OUT_DIR' -r '$TRAINING_MASK_MRC' --templateres $TEMPLATERES \\"
            echo "    --datadir '$(dirname $DATADIR)' --angpix ${ANGPIX:-(auto)} --downfrac ${DOWNSAMPLE_FRAC:-1.} --warp --tilt-range ${TILT_RANGE:-(auto)} --tilt-step ${TILT_STEP:-(auto)}"
            ;;
        8c)
            echo "  reconstruct_m_halfmaps.slurm: pose.${ANALYZE_EPOCH:-<epoch>}.pkl + selected STAR + 3DCTFs → ${M_RECON_DIR:-<M_RECON_DIR>}"
            ;;
        8d)
            echo "  prepare_m_halfmaps.slurm: verify reconstruction and generate M mask"
            ;;
        8)
            echo "  dsdsh create_mask (sample subtomo from DATADIR) -o '$TRAINING_MASK_MRC' --sphere-radius ${SPHERE_RADIUS:-<auto>} --soft-edge $MASK_SOFT_EDGE"
            echo "  torchrun --nproc_per_node=$NUM_GPUS -m cryodrgn.commands.train_tomo_dist --encode-mode grad ..."
            echo "  reconstruct_m_halfmaps.slurm (8c): direct CPU half-maps, consensus and poses.star"
            echo "  prepare_m_halfmaps.slurm (8d): verify maps + create mask → ready for M refinement"
            ;;
        Ma)
            echo "  MTools create_population --directory ${M_DIR:-m} --name $POPULATION_NAME (if absent)"
            echo "  MTools create_source --population ${M_DIR:-m}/$POPULATION_NAME.population --name $SOURCE_NAME --processing_settings $TILTSERIES_SETTINGS"
            ;;
        Mb)
            if [[ "${M_VERIFY_ONLY:-0}" != 1 ]]; then
                echo "  MTools create_species --population ${M_DIR:-m}/$POPULATION_NAME.population"
                echo "    --name $SPECIES_BASE --diameter $DIAMETER --sym $SYM --lowpass $LOWPASS"
                echo "    --half1 $M_HALF1 --half2 $M_HALF2 --mask $M_MASK"
                echo "    --particles_relion $M_PARTICLES_STAR --angpix_resample $ANGPIX_RESAMPLE --temporal_samples 1"
            fi
            if [[ -n "$M_RECON_DIR" ]]; then
                echo "  verify_m_import.py verify --bundle $M_RECON_DIR --name $SPECIES_BASE ..."
            fi
            ;;
        Mc)
            echo "  MCore --population ${M_DIR:-m}/$POPULATION_NAME.population --perdevice_refine 1 ${REFINE_IMAGEWARP:+--refine_imagewarp $REFINE_IMAGEWARP }--refine_particles --ctf_defocus"
            ;;
        Md) echo "  MTools update_mask --population ${M_DIR:-m}/$POPULATION_NAME.population --species <resolved.species> --map <filtered_map> --threshold $M_MASK_THRESHOLD --dilate 2" ;;
        Me)
            echo "  dsdsh convert_warp <particles.star> $COORDS_ANGPIX"
            echo "  WarpTools ts_export_particles --settings $TILTSERIES_SETTINGS --output_angpix $OUTPUT_ANGPIX --box $SUBTOMO_BOX_SIZE --diameter $DIAMETER --coords_angpix $COORDS_ANGPIX ..."
            ;;
        M)
            echo "  Ma: MTools create_population + create_source (one-time setup)"
            echo "  Mb: MTools create_species (per species)"
            echo "  Mc: MCore (iterative)"
            echo "  Md: MTools update_mask (between passes)"
            echo "  Me: dsdsh convert_warp + WarpTools ts_export_particles (re-export)"
            ;;
    esac
    echo ""
fi

# =============================================================================
# Summary
# =============================================================================
banner "Validation Summary"
echo ""
[ -n "$PHASE" ] && echo "  Phase:    $PHASE" || echo "  Phase:    all"
if need_species; then
    echo "  Species:  $(basename "$SPECIES_CONF")"
fi
echo "  Errors:   $ERRORS"
echo "  Warnings: $WARNINGS"
echo ""

if [ "$ERRORS" -eq 0 ]; then
    green "All checks passed."
    if [ "$CONFIG_ONLY" = "1" ]; then
        echo "Configuration values checked; run full phase preflight before submission."
    elif [ -n "$PHASE" ]; then
        echo ""
        echo "Next: submit Phase $PHASE:"
        for s in $phase_scripts; do
            submission_example "$s"
        done
    else
        echo ""
        echo "Next: submit Phase 1:"
        echo "  sbatch --export=ALL,SKILL_DIR=\"$SCRIPT_DIR\" \"$SCRIPT_DIR/scripts/warp_frameseries_import.slurm\""
    fi
else
    red "Fix $ERRORS error(s) before submitting."
fi

if [ "$JSON_MODE" = "1" ]; then
    PHASE="$PHASE" VALIDATED_SPECIES="$validated_species" ERRORS="$ERRORS" WARNINGS="$WARNINGS" \
    python3 - "$JSON_TSV" >&3 <<'PY'
import json, os, sys
rows = []
with open(sys.argv[1], encoding="utf-8") as fh:
    for line in fh:
        parts = line.rstrip("\n").split("\t")
        while len(parts) < 5:
            parts.append("")
        status, message, phase, done, total = parts[:5]
        item = {"status": status, "message": message}
        if status == "phase_completion":
            item["phase"] = phase
            item["done"] = int(done) if done else 0
            item["total"] = int(total) if total else 0
        rows.append(item)
print(json.dumps({
    "phase": os.environ.get("PHASE") or "all",
    "species": os.environ.get("VALIDATED_SPECIES") or None,
    "errors": int(os.environ.get("ERRORS", "0")),
    "warnings": int(os.environ.get("WARNINGS", "0")),
    "checks": rows,
}))
PY
    rm -f "$JSON_TSV"
fi

exit $ERRORS
