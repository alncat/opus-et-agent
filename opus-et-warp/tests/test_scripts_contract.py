"""Contract tests for the SLURM scripts and the manifest that drives them.

The conductor submits every phase as `sbatch --export=ALL,SKILL_DIR=$(pwd)
scripts/<name>` and reads the result from `logs/<name>_<jobid>.out`. A script
that drifts from that contract does not fail loudly -- it runs with the wrong
config, or writes its log somewhere the dashboard cannot find. These checks
run with no cluster and no toolchain.
"""
import runpy
import py_compile
import re
import subprocess
from pathlib import Path

import pytest

SKILL = Path(__file__).resolve().parents[1]
SCRIPTS = SKILL / "scripts"
SLURM = sorted(SCRIPTS.glob("*.slurm"))
PY = sorted(SCRIPTS.glob("*.py"))


def _manifest():
    return runpy.run_path(str(SCRIPTS / "phase_manifest.py"))["load_manifest"]()


@pytest.mark.parametrize("script", [s.name for s in SLURM] + ["validate.sh"])
def test_shell_script_parses(script):
    path = SCRIPTS / script if script.endswith(".slurm") else SKILL / script
    proc = subprocess.run(["bash", "-n", str(path)], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr


@pytest.mark.parametrize("script", [p.name for p in PY])
def test_python_script_compiles(script):
    py_compile.compile(str(SCRIPTS / script), doraise=True)


@pytest.mark.parametrize("script", [s.name for s in SLURM])
def test_slurm_script_reads_its_config_the_standard_way(script):
    """SKILL_DIR is how sbatch tells a script where pipeline.conf is; a script
    that derives its directory any other way silently runs with defaults."""
    text = (SCRIPTS / script).read_text()
    assert 'SCRIPT_DIR="${SKILL_DIR:-' in text, "does not honour SKILL_DIR"
    assert '/pipeline.conf"' in text, "does not source pipeline.conf"


@pytest.mark.parametrize("script", [s.name for s in SLURM])
def test_slurm_script_logs_by_job_id_under_logs(script):
    """The dashboard and the log panel find a job's output by globbing
    logs/*_<jobid>.out; any other --output path makes the job invisible."""
    text = (SCRIPTS / script).read_text()
    assert re.search(r"^#SBATCH --output=logs/\S*%j", text, re.M), "--output"
    assert re.search(r"^#SBATCH --error=logs/\S*%j", text, re.M), "--error"
    assert re.search(r"^#SBATCH --job-name=", text, re.M), "--job-name"


_GPU_CALL = re.compile(r"\bMCore\b|MTools\s+create_species|WarpTools\s+(fs_motion_and_ctf|ts_ctf|"
                       r"ts_reconstruct|ts_export_particles|ts_stack|ts_defocus_hand)\b|"
                       r"\$\{?ARETOMO_EXE|localization\.py|train_tomo")


@pytest.mark.parametrize("script", [s.name for s in SLURM])
def test_slurm_script_that_runs_a_gpu_tool_requests_a_gpu(script):
    """Without --gres the job still sees the node's GPUs and runs on one that
    another job holds: in 2026-09 MTools create_species died with CUDA out of
    memory on a 32 GB GPU with 239 MB free, while an identical job that
    happened to land on an idle GPU succeeded."""
    lines = (SCRIPTS / script).read_text().splitlines()
    calls = [l for l in lines if _GPU_CALL.search(l)
             and not l.lstrip().startswith(("#", "echo"))]
    if calls:
        assert any(re.match(r"#SBATCH\s+--gres=gpu:", l) for l in lines), calls[0]


def test_every_manifest_script_exists():
    missing = [(ph, s) for ph, spec in _manifest().items()
               for s in spec.get("scripts", []) if not (SCRIPTS / s).exists()]
    assert not missing, missing


def test_species_conf_sourcing_matches_the_manifest():
    """A phase that declares requires_species promises SPECIES_CONF variables
    to its scripts. A script in such a phase that never sources species.conf
    runs with those variables unset -- and a pre-species script that does
    source it fails on a fresh run where species.conf does not exist yet."""
    phases = _manifest()
    problems = []
    for ph, spec in phases.items():
        need = str(spec.get("requires_species", "")).lower() == "true"
        for s in spec.get("scripts", []):
            if not s.endswith(".slurm"):
                continue
            sources = "SPECIES_CONF" in (SCRIPTS / s).read_text()
            if need != sources:
                problems.append((ph, s, "needs species" if need else "pre-species",
                                 "sources it" if sources else "never sources it"))
    assert not problems, problems


def test_every_slurm_script_is_reachable():
    listed = {s for spec in _manifest().values() for s in spec["scripts"]}
    assert listed == {s.name for s in SLURM}


@pytest.mark.parametrize("field", ["required_gates", "checks", "exclusions"])
def test_missing_policy_fails_closed(tmp_path, field):
    bad = tmp_path / "manifest.yml"
    bad.write_text((SCRIPTS / "manifest.yml").read_text().replace(f"    {field}:", "    typo:", 1))
    with pytest.raises(ValueError, match="typo"):
        runpy.run_path(str(SCRIPTS / "phase_manifest.py"))["load_manifest"](bad)


@pytest.mark.parametrize("script", [s.name for s in SLURM])
def test_convert_warp_is_called_with_its_real_signature(script):
    """`dsdsh convert_warp <star> <angpix>` takes the pixel size positionally and
    writes <star>_relion.star itself; it has no -o. The old `-o <out>` call died
    on argparse ("invalid float value"), and dsdsh discards the converter's exit
    code, so a failed conversion has to be caught by checking the output file."""
    text = (SCRIPTS / script).read_text()
    calls = [l for l in text.splitlines()
             if re.search(r"dsdsh\s+convert_warp\b", l) and not l.lstrip().startswith(("#", "echo"))]
    for call in calls:
        assert " -o " not in call, call
        assert re.search(r"convert_warp\s+\S+\s+\S*ANGPIX", call), call
    if calls:
        assert re.search(r"\[\s*!\s*-s\s", text), "check the converted STAR exists"


def test_conda_and_optional_metadata():
    phases = _manifest()
    assert phases['legacy_fixed']['optional'] is True
    assert 'legacy_fixed' not in phases['8']['members']
    assert set(phases['M']['required_conda']) == {'WARP_ENV', 'OPUSET_ENV'}
    for key, spec in phases.items():
        if 'members' in spec:
            continue
        script = (SCRIPTS / spec['scripts'][0]).read_text()
        activations = set(re.findall(r'conda activate "\$\{?(\w+)', script))
        assert set(spec.get('required_conda', [])) == activations, key
