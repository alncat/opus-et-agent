"""Shared, dependency-free reader for the phase manifest's two-level YAML subset."""
from pathlib import Path
import re
import sys

MANIFEST = Path(__file__).with_name("manifest.yml")
FIELDS = ("scripts", "required_vars", "required_tools", "required_conda", "checks", "exclusions")
KNOWN_FIELDS = set(FIELDS) | {
    "description", "optional", "requires_species", "members", "also_in", "required_gates",
    "optional_vars", "outputs", "per_tomostar_outputs", "pre_checks",
}
CHECKS = {"alignment", "geometry", "tm_box"}
EXCLUSIONS = {"tomostar", "jobs", "particles", "star", "export"}


def _parse(path):
    phases = {}
    root = False
    spec = field = None
    lines = path.read_text(encoding="utf-8").splitlines()
    for n, line in enumerate(lines, 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not root:
            if line != "phases:":
                raise ValueError("Expected phases: at the root of the manifest")
            root = True
            continue
        if match := re.fullmatch(r'  (")?([\w.]+)(?(1)"):', line):
            phase = match[2]
            if phase in phases:
                raise ValueError(f"Duplicate phase {phase}")
            spec = phases[phase] = {}
            field = None
        elif spec is not None and (match := re.fullmatch(r"    (\w+):(?: (.+))?", line)):
            field, value = match.groups()
            if field not in KNOWN_FIELDS:
                raise ValueError(f"Unknown manifest field {phase}.{field}")
            if field in spec:
                raise ValueError(f"Duplicate {phase}.{field}")
            spec[field] = value.strip('"') if value else []
        elif spec is not None and isinstance(spec.get(field), list) and line.startswith("      - "):
            spec[field].append(line[8:].strip('"'))
        else:
            raise ValueError(f"Invalid manifest line {n}: {line}")
    if not phases:
        raise ValueError("Empty manifest")
    return phases


def load_manifest(path=MANIFEST):
    phases = _parse(path)
    scripts = set()
    for phase, spec in phases.items():
        if spec.get("requires_species") not in ("true", "false"):
            raise ValueError(f"Invalid requires_species for {phase}")
        spec["requires_species"] = spec["requires_species"] == "true"
        if spec.get("optional", "false") not in ("true", "false"):
            raise ValueError(f"Invalid optional for {phase}")
        spec["optional"] = spec.get("optional") == "true"
        if any(name not in {"WARP_ENV", "PYTOM_ENV", "OPUSET_ENV", "QC_ENV"}
               for name in spec.get("required_conda", [])):
            raise ValueError(f"Unknown Conda environment key for {phase}")
        for key in (*FIELDS, "required_gates", "members", "also_in"):
            values = spec.get(key, [])
            if (not isinstance(values, list) or len(set(values)) != len(values)
                    or any(not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", v) for v in values)):
                raise ValueError(f"Invalid {phase}.{key}")
        if set(spec.get("checks", [])) - CHECKS or set(spec.get("exclusions", [])) - EXCLUSIONS:
            raise ValueError(f"Unknown validation rule for {phase}")
        if "members" in spec:
            if not spec["members"] or "scripts" in spec or "required_gates" in spec:
                raise ValueError(f"Invalid group {phase}")
            continue
        if len(spec.get("scripts", [])) != 1 or not spec.get("required_gates"):
            raise ValueError(f"Phase {phase} needs one script and required_gates")
        script = spec["scripts"][0]
        if not script.endswith(".slurm") or script in scripts:
            raise ValueError(f"Invalid or duplicate script {script}")
        scripts.add(script)
        for alias in spec.get("also_in", []):
            if alias not in phases:
                raise ValueError(f"Unknown phase alias {alias}")

    for phase, spec in phases.items():
        for member in spec.get("members", []):
            child = phases.get(member)
            if not child or "members" in child or child["requires_species"] != spec["requires_species"]:
                raise ValueError(f"Invalid member {member} of {phase}")
            for key in FIELDS:
                for value in child.get(key, []):
                    if value not in spec.setdefault(key, []):
                        spec[key].append(value)
    return phases


def resolve(phases, phase, script=None):
    """Resolve a group or legacy invocation to its single authoritative phase."""
    choices = phases.get(phase, {}).get("scripts", [])
    if script is None and len(choices) == 1:
        script = choices[0]
    for name, spec in phases.items():
        if "members" not in spec and script in spec["scripts"]:
            if script in choices or phase in spec.get("also_in", []):
                return name, script
    raise ValueError(f"Expected a manifest script for phase {phase}: {choices}")


def emit(phase):
    phases = load_manifest()
    if phase != "all" and phase not in phases:
        raise ValueError(f"Unknown phase {phase!r}")
    selected = list(phases.values()) if phase == "all" else [phases[phase]]
    print("requires_species=" + str(any(s["requires_species"] for s in selected)).lower())
    for field in FIELDS:
        values = dict.fromkeys(v for spec in selected for v in spec.get(field, []))
        print(field + "=" + " ".join(values))


if __name__ == "__main__":
    try:
        emit(sys.argv[1])
    except (OSError, ValueError) as exc:
        sys.exit(str(exc))
