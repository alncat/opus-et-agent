#!/usr/bin/env python3
"""Preview, check, apply or restore exclusions for a phase's actual input directory."""
import argparse
import json
from pathlib import Path
import shlex
import sys


PATTERNS = {"tomostar": "*.tomostar", "jobs": "**/job.xml", "particles": "**/*_particles.xml",
            "star": "**/*.star", "export": "*_warp.star"}


def recorded(state, species):
    entries = list(state.get("excluded_tomostar", []))
    entries.extend(state.get("species_exclusions", {}).get(species, []))
    return {Path(name).name.removesuffix(".tomostar") for name in entries}


def series_names(path, kind):
    if kind == "jobs":
        return {path.parent.name}
    if kind == "export":
        # Converted external pilots can have a longer basename than their series.
        cols = []
        names = set()
        with path.open() as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if line.startswith("data_") or line == "loop_":
                    cols = []
                elif line.startswith("_"):
                    cols.append(line.split()[0])
                elif "_rlnMicrographName" in cols:
                    name = shlex.split(line)[cols.index("_rlnMicrographName")]
                    names.add(Path(name).name.removesuffix(".tomostar"))
        if names:
            return names
    suffix = {"export": "_warp.star", "tomostar": ".tomostar", "particles": "_particles.xml", "star": ".star"}[kind]
    return {path.name.removesuffix(suffix)}


def relocate(state, root, kind, species, action):
    excluded = recorded(state, None if kind == "tomostar" else species)
    # Recursive readers must not discover the quarantine directory.
    quarantine = root / "excluded" if kind in ("tomostar", "export") else root.with_name(root.name + ".excluded")
    source, dest = (quarantine, root) if action == "restore" else (root, quarantine)
    pairs = []
    if excluded:
        for path in sorted(source.glob(PATTERNS[kind])):
            names = series_names(path, kind)
            if names & excluded:
                if names - excluded:
                    raise ValueError(f"Mixed included and excluded series in {path}; split this STAR first")
                item = path.parent if kind == "jobs" else path
                pairs.append((item, dest / item.relative_to(source)))
    for a, b in pairs:
        print(f"{a} -> {b}")
        if action in ("apply", "restore") and (b.exists() or b.is_symlink()):
            raise FileExistsError(b)
    if action in ("apply", "restore"):
        for a, b in pairs:
            b.parent.mkdir(parents=True, exist_ok=True)
            a.rename(b)
    return pairs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-dir", required=True, type=Path)
    parser.add_argument("--input-dir", required=True, type=Path)
    parser.add_argument("--kind", choices=PATTERNS, required=True)
    parser.add_argument("--species")
    parser.add_argument("--action", choices=("preview", "check", "apply", "restore", "active"), default="preview")
    args = parser.parse_args()
    path = args.work_dir / ".opus_run_state.json"
    state = json.loads(path.read_text())
    owner = state.get("project", {}).get("work_dir")
    if owner and Path(owner).resolve() != args.work_dir.resolve():
        raise ValueError(f"Run state belongs to {owner}")
    if args.action == "active":
        if args.kind != "tomostar":
            parser.error("active lists eligible tomostars")
        excluded = recorded(state, args.species)
        for item in sorted(args.input_dir.glob("*.tomostar")):
            if item.stem not in excluded:
                print(item)
        return 0
    pairs = relocate(state, args.input_dir.resolve(), args.kind, args.species, args.action)
    return int(bool(pairs) and args.action == "check")


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, IndexError) as exc:
        sys.exit(str(exc))
