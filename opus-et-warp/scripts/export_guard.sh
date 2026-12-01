# Shared by the Phase 7 and M exporters after loading their run configuration.
lock_export_target() {
    local processing existing
    processing=$(python3 "$SCRIPT_DIR/scripts/warp_settings.py" processing-folder "$TILTSERIES_SETTINGS") || return 1
    export_lock="$processing/.subtomo-export.lock"
    if command -v flock >/dev/null 2>&1; then
        # Lock the stable directory inode. The kernel releases it on process exit,
        # including a cancelled job that never runs its shell EXIT trap.
        exec 9<"$processing" || return 1
        if [ -e "$export_lock" ] || ! flock -n 9; then
            echo "Cannot lock $processing for export. Check for an active job or legacy lock directory." >&2
            return 1
        fi
    else
        if ! mkdir "$export_lock"; then
            echo "Cannot lock $processing for export. Check active jobs before clearing a stale lock." >&2
            return 1
        fi
        trap 'rmdir "$export_lock"' EXIT
    fi
    export_processing_dir="$processing"
    if [ -f "$processing/.subtomo-relocation.json" ] && [ -n "${1:-}" ]; then
        python3 "$SCRIPT_DIR/scripts/isolate_subtomo_export.py" --processing-dir "$processing" \
            --datadir "$2" --export-star "$1" --abort-on-existing "${ABORT_ON_EXISTING_SUBTOMO:-1}" || return 1
        export_recovered=1
        return 0
    fi
    if [ -f "$processing/.subtomo-relocation.json" ]; then
        echo "Pending relocation: rerun isolate_subtomo_export.py with the original DATADIR and STAR before starting another export." >&2
        return 1
    fi
    if [ -d "$processing/subtomo" ]; then
        existing=$(find -H "$processing/subtomo" -name '*.mrc' -print -quit) || return 1
        if [ -n "$existing" ] && { [ "${ABORT_ON_EXISTING_SUBTOMO:-1}" != 0 ] ||
            { [ -n "${2:-}" ] && [ "$(realpath -m "$2")" != "$(realpath -m "$processing/subtomo")" ]; }; }; then
            echo "ERROR: existing particle $existing. Preserve the subtomo tree and update its STAR paths, or set ABORT_ON_EXISTING_SUBTOMO=0 for intentional replacement." >&2
            return 1
        fi
    fi
    export_processing_dir="$processing"
}

isolate_export_target() {
    local processing="${export_processing_dir:-}"
    if [ -z "$processing" ]; then
        processing=$(python3 "$SCRIPT_DIR/scripts/warp_settings.py" processing-folder "$TILTSERIES_SETTINGS") || return 1
    fi
    python3 "$SCRIPT_DIR/scripts/isolate_subtomo_export.py" \
        --processing-dir "$processing" \
        --datadir "${DATADIR:-}" \
        --export-star "$EXPORT_STAR" \
        --abort-on-existing "${ABORT_ON_EXISTING_SUBTOMO:-1}"
}
