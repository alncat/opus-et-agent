# Serialize changes even when population files share refinement_temp.
lock_m_workspace() {
    local lock_dir="$M_DIR/.m-write.lock"
    if command -v flock >/dev/null 2>&1; then
        exec 8<"$M_DIR" || return 1
        if [ -e "$lock_dir" ] || ! flock -n 8; then
            echo "Cannot lock $M_DIR. Check active M jobs and stale locks." >&2
            return 1
        fi
    else
        if ! mkdir "$lock_dir"; then
            echo "Cannot lock $M_DIR. Check active M jobs before clearing a stale lock." >&2
            return 1
        fi
        trap 'rmdir "$M_DIR/.m-write.lock"' EXIT
    fi
}
lock_m_workspace
