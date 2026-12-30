"""Population checks use synthetic picks and stand-ins for both Warp executables."""
import os
from pathlib import Path
import runpy
import subprocess

import pandas as pd
import pytest
import starfile

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
helpers = runpy.run_path(str(SCRIPTS/'m_population.py'))


def picks(path, coords, halves, apix):
    starfile.write(pd.DataFrame(dict(
        rlnMicrographName=[ts for ts, x in coords], rlnCoordinateX=[x for ts, x in coords],
        rlnCoordinateY=0, rlnCoordinateZ=0, rlnOriginX=apix,
        rlnDetectorPixelSize=apix, rlnMagnification=10000, rlnRandomSubset=halves)), path)
    return path


def test_overlap_uses_physical_pick_coordinates(tmp_path):
    a = picks(tmp_path/'a.star', [('01', 1), ('02', 1), ('02', 5)], [1, 1, 2], 2)
    b = picks(tmp_path/'b.star', [('02', 10), ('01', 2), ('03', 2)], [2, 2, 1], 1)
    report = helpers['overlap'](a, b, 0.01)
    assert report['unique_pairs'] == 2
    assert report['half_counts'] == [[0, 1], [0, 1]]
    assert report['opposite_half'] == 1
    assert report['left']['ambiguous_rows'] == 0


def test_ambiguous_candidates_are_excluded(tmp_path):
    a = picks(tmp_path/'a.star', [('a', 2), ('a', 2)], [1, 2], 1)
    b = picks(tmp_path/'b.star', [('a', 2.1)], [1], 1)
    report = helpers['overlap'](a, b, 0.2)
    assert report['unique_pairs'] == 0
    assert report['left']['duplicate_rows'] == 1
    assert report['left']['ambiguous_rows'] == 2 and report['right']['ambiguous_rows'] == 1
    c = picks(tmp_path/'c.star', [('b', 2)], [1], 1)
    with pytest.raises(ValueError, match='No common'):
        helpers['overlap'](a, c, 1)
    bad = picks(tmp_path/'bad.star', [('a', 2)], [3], 1)
    with pytest.raises(ValueError, match='half-set'):
        helpers['overlap'](a, bad, 1)


def population(root):
    ts = root/'tilts'
    ts.mkdir(parents=True)
    (ts/'ts.source').write_text('<Source><Param Name="GUID" Value="src"/>'
                                '<Files><File Name="t.tomostar" Hash="h"/></Files></Source>')
    (ts/'t.xml').write_text('<TiltSeries/>')
    pop = root/'joint.population'
    links = ''
    for name in ('atp', 'resp'):
        folder = root/'species'/f'{name}_1234'
        folder.mkdir(parents=True)
        item = folder/f'{name}.species'
        item.write_text(f'<Species><Param Name="GUID" Value="{name}"/>'
                        f'<Param Name="Name" Value="{name}"/></Species>')
        links += f'<Species GUID="{name}" Path="{item.relative_to(root)}"/>'
        for suffix in ['half1.mrc', 'half2.mrc', 'mask.mrc', 'particles.star', 'filt.mrc']:
            (folder/f'{name}_{suffix}').touch()
    pop.write_text(f'<Population><Species>{links}</Species>'
                   '<Sources><Source GUID="src" Path="tilts/ts.source"/></Sources></Population>')
    return pop


def test_isolated_copies_may_share_guids_but_never_metadata(tmp_path):
    a, b = [population(tmp_path/key) for key in ('a', 'b')]
    audit = helpers['audit']
    assert len(audit([a, b])) == 2
    alias = a.with_name('other.population')
    alias.write_text(a.read_text())
    with pytest.raises(ValueError, match='Overlapping'):
        audit([a, alias])
    xml = b.parent/'tilts/t.xml'
    xml.unlink()
    xml.hardlink_to(a.parent/'tilts/t.xml')
    with pytest.raises(ValueError, match='Shared writable'):
        audit([a, b])
    xml.unlink()
    with pytest.raises(ValueError, match='Missing tilt metadata'):
        audit([b])
    Path(str(a)+'.import-pending').touch()
    with pytest.raises(ValueError, match='Unverified'):
        audit([a])


def test_joint_pass_and_mask_are_scoped_to_registered_members(tmp_path):
    root = tmp_path/'m'
    pop = population(root)
    skill = tmp_path/'skill'
    skill.mkdir()
    (skill/'scripts').symlink_to(SCRIPTS)
    (skill/'pipeline.conf').write_text(f'WORK_DIR="{tmp_path}"\nWARP_DIR="{tmp_path}"\n'
                                       'M_DIR=m\nPOPULATION_NAME=joint\nREFINE_IMAGEWARP=6x4\n')
    conf = skill/'species.conf'
    conf.write_text('SPECIES_BASE=atp_1234\nM_MASK_THRESHOLD=0.01\n')
    for tool in ('MCore', 'MTools'):
        path = tmp_path/tool
        path.write_text('#!/bin/bash\necho "$@" >> calls\nexit "${RESULT:-0}"\n')
        path.chmod(0o755)
    wrapper = '''source() { case "$1" in */.bashrc) return 0;; *) builtin source "$@";; esac; }
conda() { :; }
export -f source conda
exec bash "$1"
'''

    def run(key, result=0):
        return subprocess.run(['bash', '-c', wrapper, '_', str(SCRIPTS/f'warp_m_{key}.slurm')],
                              cwd=tmp_path, text=True, capture_output=True,
                              env={**os.environ, 'SKILL_DIR': str(skill), 'RESULT': str(result)})

    lock = root/'.m-write.lock'
    lock.mkdir()
    for phase in ('setup', 'create_species', 'refine', 'update_mask'):
        blocked = run(phase)
        assert blocked.returncode and 'Cannot lock' in blocked.stderr
    assert lock.exists()
    lock.rmdir()
    proc = run('refine')
    assert proc.returncode == 0, proc.stderr
    assert 'atp.species' in proc.stdout and 'resp.species' in proc.stdout
    assert run('update_mask', 19).returncode == 19
    refine, mask = (tmp_path/'calls').read_text().splitlines()
    assert '--population m/joint.population --perdevice_refine 1 --refine_imagewarp 6x4' in refine
    assert 'atp_1234/atp.species' in mask and 'atp_1234/atp_filt.mrc' in mask
    conf.write_text('SPECIES_BASE=other\nM_MASK_THRESHOLD=0.01\n')
    assert run('update_mask').returncode != 0
    pop.write_text(pop.read_text().replace('GUID="resp"', 'GUID="other"'))
    assert run('refine').returncode != 0
    assert len((tmp_path/'calls').read_text().splitlines()) == 2
