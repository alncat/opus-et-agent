import json
import os
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
WARP = REPO / "opus-et-warp"


def _minimal_pipeline_conf(tmp_path):
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    conf = tmp_path / "pipeline.conf"
    conf.write_text(
        "WORK_DIR={work}\n"
        "WARP_DIR=/nonexistent/publish\n"
        "CONDA_LIB=/nonexistent/lib\n"
        "ANGPIX=1.0\n"
        "EXPOSURE=2.0\n"
        "FILE_EXTENSION=.eer\n"
        "FRAME_MODE=fs_motion_and_ctf\n"
        "CTF_RANGE_MAX=4.0\n"
        "CTF_DEFOCUS_MAX=6\n"
        "CTF_GRID=2x2x1\n"
        "BINNING_FACTOR=4\n"
        "ALIGN_ANGPIX=4.0\n"
        "TOMO_DIM_Z=2000\n"
        "MIN_INTENSITY=0\n"
        "TOMOSTAR_DIR={work}/tomostar\n"
        "TILTSTACK_DIR={work}/warp_tiltseries/tiltstack\n"
        "FRAMESERIES_DIR={work}/warp_frameseries/average\n"
        "TEMPLATES_DIR={work}/templates\n".format(work=work)
    )
    return conf, work


def _run_validate_json(tmp_path):
    """Run validate.sh --json --phase 1 and return parsed JSON data and return code."""
    conf, _ = _minimal_pipeline_conf(tmp_path)
    proc = subprocess.run(
        ["bash", str(WARP / "validate.sh"), "--json", "--phase", "1"],
        capture_output=True, text=True,
        env={**os.environ, "PIPELINE_CONF": str(conf)},  # inherit PATH so python3/awk resolve
    )
    # stdout must be exactly one parseable JSON object, no ANSI/human text
    data = json.loads(proc.stdout)
    return data, proc.returncode


def test_json_mode_emits_valid_json_only(tmp_path):
    data, returncode = _run_validate_json(tmp_path)
    assert data["phase"] == "1"
    assert isinstance(data["errors"], int)
    assert isinstance(data["checks"], list)
    assert all("status" in c and "message" in c for c in data["checks"])
    # exit code equals error count
    assert returncode == data["errors"]


def test_json_mode_emits_phase_completion_data(tmp_path):
    data, _ = _run_validate_json(tmp_path)
    # At least one check should have status == "phase_completion"
    phase_completion_checks = [c for c in data["checks"] if c.get("status") == "phase_completion"]
    assert len(phase_completion_checks) > 0, "Expected at least one phase_completion check"
    # For each phase_completion check, verify data fields
    for check in phase_completion_checks:
        assert isinstance(check.get("done"), int), f"'done' must be int, got {type(check.get('done'))}"
        assert isinstance(check.get("total"), int), f"'total' must be int, got {type(check.get('total'))}"
        assert "phase" in check, "'phase' must be present in check"


def _run_validate(tmp_path, *extra):
    """Run validate.sh --json --phase 1 with optional extra flags; return parsed JSON."""
    conf, _ = _minimal_pipeline_conf(tmp_path)
    proc = subprocess.run(
        ["bash", str(WARP / "validate.sh"), "--json", "--phase", "1", *extra],
        capture_output=True, text=True,
        env={**os.environ, "PIPELINE_CONF": str(conf)},
    )
    return json.loads(proc.stdout)


def test_assume_env_skips_env_and_tool_checks(tmp_path):
    # WARP_DIR/CONDA_LIB in the minimal conf are bogus, so the tool-existence
    # checks fail without --assume-env and must be skipped with it (preflight owns them).
    off = _run_validate(tmp_path)
    on = _run_validate(tmp_path, "--assume-env")
    assert any(c["status"] == "fail" and "WarpTools not found" in c["message"] for c in off["checks"]), \
        "expected a WarpTools-not-found failure without --assume-env"
    assert not any("WarpTools not found" in c["message"] for c in on["checks"]), \
        "--assume-env must skip the WarpTools existence check"
    # Errors strictly decrease once env/tool failures are removed.
    assert on["errors"] < off["errors"]


@pytest.mark.parametrize('change', [None, 'angles', 'pixel', 'missing_angles',
                                   'legacy', 'wrong_angles', 'wrong_stack'])
def test_alignment_qc_requires_current_inputs(tmp_path, change):
    conf, work = _minimal_pipeline_conf(tmp_path)
    stars = work / 'tomostar'
    stars.mkdir()
    (stars / 'TS_1.tomostar').write_text('data_\n')
    stack_dir = work / 'warp_tiltseries' / 'tiltstack' / 'TS_1'
    stack_dir.mkdir(parents=True)
    for suffix in ('st', 'xf', 'rawtlt'):
        path = stack_dir / ('TS_1.' + suffix)
        path.touch()
        os.utime(path, (100, 100))
    qc_dir = work / 'gate1_qc' / 'alignment'
    qc_dir.mkdir(parents=True)
    result = qc_dir / 'TS_1_alignment.json'
    record = {'pass': True, 'xf': str(stack_dir / 'TS_1.xf'),
              'stack': str(stack_dir / 'TS_1.st'),
              'tilt_file': str(stack_dir / 'TS_1.rawtlt'), 'stack_angpix': 4.0}
    if change == 'angles':
        (stack_dir / 'TS_1.rawtlt').write_text('3\n0\n-3\n')
        os.utime(stack_dir / 'TS_1.rawtlt', (400, 400))
    elif change == 'pixel':
        conf.write_text(conf.read_text().replace('ALIGN_ANGPIX=4.0', 'ALIGN_ANGPIX=8.0'))
    elif change == 'missing_angles':
        (stack_dir / 'TS_1.rawtlt').unlink()
    elif change == 'legacy':
        record.pop('tilt_file')
    elif change == 'wrong_angles':
        record['tilt_file'] = '/another/TS_1.rawtlt'
    elif change == 'wrong_stack':
        record['stack'] = '/another/TS_1.st'
    result.write_text(json.dumps(record))
    os.utime(result, (200, 200))
    summary = qc_dir.parent / 'alignment_metrics.tsv'
    summary.write_text('TS\tverdict\nTS_1\tpass\n')
    os.utime(summary, (300, 300))
    proc = subprocess.run(
        ['bash', str(WARP / 'validate.sh'), '--json', '--phase', '3c', '--assume-env'],
        env={**os.environ, 'PIPELINE_CONF': str(conf)}, capture_output=True, text=True)
    data = json.loads(proc.stdout)
    checks = [c for c in data['checks'] if c['message'].startswith('Phase 3c alignment QC')]
    assert len(checks) == 1, data
    assert checks[0]['status'] == ('pass' if change is None else 'fail'), checks


def test_validator_resolves_manifest_and_qc_dependencies(tmp_path):
    conf, work = _minimal_pipeline_conf(tmp_path)
    (work / "tomostar").mkdir()
    (work / "tomostar/TS.tomostar").touch()
    stack = work / "warp_tiltseries/tiltstack/TS"
    stack.mkdir(parents=True)
    for ext in ("xf", "st", "rawtlt"):
        (stack / ("TS." + ext)).touch()

    def failures(phase, *args):
        proc = subprocess.run(
            ["bash", str(WARP / "validate.sh"), "--json", "--assume-env", "--phase", phase, *args],
            capture_output=True, text=True, env={**os.environ, "PIPELINE_CONF": str(conf)})
        data = json.loads(proc.stdout)
        assert proc.returncode == data["errors"]
        return "\n".join(c["message"] for c in data["checks"] if c["status"] == "fail")

    assert "Unknown phase" in failures("typo", "--config-only")
    assert "Phase 3c alignment QC" not in failures("3c", "--before-submit")
    assert "alignment QC not run" in failures("3c")
    species = tmp_path / "species.conf"
    species.write_text("TM_LABEL=ribo\nTM_BOX_SIZE=4\nDIAMETER=100\n")
    for phase in ("tm_pilot", "6c", "6"):
        assert "TM box (16Å) smaller" in failures(phase, "--species", str(species), "--config-only")
    pilot = failures("tm_pilot", "--species", str(species))
    assert "alignment QC not run" in pilot and "Phase 5c geometry QC" in pilot
    assert "M_MASK_THRESHOLD" in failures("Md")
    assert "M_MASK_THRESHOLD" not in failures("Ma")
    (stack / "TS.rawtlt").unlink()
    assert "TS.rawtlt" in failures("3c", "--before-submit")
    (stack / "TS.xf").unlink()
    assert "Phase 3c alignment QC" in failures("4")


def test_conda_probe_uses_manifest_and_respects_assume_env(tmp_path):
    conf, _ = _minimal_pipeline_conf(tmp_path)
    tool = tmp_path / 'conda'
    tool.write_text('#!/bin/bash\necho "$@" >> "$PROBES"\n[[ "$3" == warp ]]\n')
    tool.chmod(0o755)
    probes = tmp_path / 'probes'
    def check(name, *args):
        result = subprocess.run(['bash', str(WARP/'validate.sh'), '--json', '--phase', '1', *args],
                                text=True, capture_output=True,
                                env={**os.environ, 'PATH':str(tmp_path)+':'+os.environ['PATH'],
                                     'PROBES':str(probes), 'PIPELINE_CONF':str(conf), 'WARP_ENV':name})
        return [c['message'] for c in json.loads(result.stdout)['checks'] if c['status']=='fail']
    assert not any('Cannot run Conda' in e for e in check('warp'))
    assert any('Cannot run Conda' in e for e in check('/missing'))
    check('warp', '--assume-env')
    check('warp', '--dry-run')
    assert probes.read_text().splitlines() == ['run -n warp /bin/true','run -p /missing /bin/true']


def test_m_previews_and_species_identity(tmp_path):
    conf, work = _minimal_pipeline_conf(tmp_path)
    with conf.open('a') as f:
        f.write('POPULATION_NAME=sample\nM_DIR=m\nSOURCE_NAME=source\nWARP_ENV=warp\n'
                'TILTSERIES_SETTINGS=tilt.settings\nREFINE_IMAGEWARP=4x4\n')
    species = tmp_path/'species.conf'
    species.write_text('TM_LABEL=ribo\n')
    def preview(phase, *extra):
        return subprocess.run(['bash', str(WARP/'validate.sh'), '--phase', phase, '--dry-run',
                               '--species', str(species), *extra], env={**os.environ, 'PIPELINE_CONF':str(conf)},
                              capture_output=True, text=True, cwd=work).stdout
    assert json.loads(preview('Ma','--json'))['species']=='ribo'
    setup = preview('Ma')
    assert 'MTools create_population --directory m' in setup and '--processing_settings tilt.settings' in setup
    refine = preview('Mc')
    assert 'MCore --population m/sample.population' in refine and '--refine_imagewarp 4x4' in refine
    assert '--source ' not in refine
    group = preview('M')
    assert 'WarpTools create_population' not in group and 'MTools refine' not in group
