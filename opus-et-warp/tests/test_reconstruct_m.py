"""Synthetic Warp data with known rotation, origin, frame, CTF and subset labels."""
import json
import pickle
from pathlib import Path
import runpy
import subprocess
import sys

import mrcfile
import numpy as np
import pandas as pd
import pytest
import starfile

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts' / 'reconstruct_m_halfmaps.py'
recon = runpy.run_path(str(SCRIPT))


def dataset(tmp_path):
    run = tmp_path / 'training'
    run.mkdir()
    rows = []
    for i in range(4):
        # Object at (2, 1, 0). Odd observations have a -90 degree Z rotation.
        x, y = (1, -2) if i % 2 else (2, 1)
        a = np.zeros((24, 24, 24), 'f')
        a[12, 12+y, 12+x-1] = -1
        for prefix, vol in [('p', a), ('c', -np.ones((24, 24, 13), 'f'))]:
            with mrcfile.new(tmp_path / f'{prefix}{i}.mrc') as m:
                m.set_data(vol.astype('f2' if i % 2 else 'f'))
                m.voxel_size = 3.
        rows.append(dict(rlnImageName=f'p{i}.mrc', rlnCtfImage=f'c{i}.mrc',
                         rlnCoordinateX=i, rlnCoordinateY=20, rlnCoordinateZ=30,
                         rlnMicrographName='ts.tomostar', rlnPixelSize=3.,
                         rlnRandomSubset=1+i%2, rlnAngleRot=174., rlnOriginX=10.))
    df = pd.DataFrame(rows)
    starfile.write(df, run / 'all.star')
    starfile.write(df.iloc[[3, 0, 2, 1]], run / 'sel.star')
    cfg = dict(lattice_args=dict(D=25), dataset_args=dict(particles='all.star', datadir=str(tmp_path)))
    (run / 'config.pkl').write_bytes(pickle.dumps(cfg))
    trans = np.tile([1/24, 0, 0], (4, 1))
    angles = np.array([[90.*(i%2), 0., 0.] for i in range(4)])
    (run / 'pose.0.pkl').write_bytes(pickle.dumps((None, trans, angles)))
    frame = dict(R=[[0,-1,0],[1,0,0],[0,0,1]], t=[1,0,1])
    (run / 'frame.json').write_text(json.dumps(frame))
    return run


def execute(run, *extra):
    return subprocess.run([sys.executable, str(SCRIPT), '--run', str(run), '--epoch', '0',
                           '--selection', str(run/'sel.star'), '--apix', '3', '--workers', '2',
                           '--out', str(run/'result'), *extra], capture_output=True, text=True)


@pytest.mark.parametrize('transform', [True, False])
def test_direct_reconstruction(tmp_path, transform):
    run = dataset(tmp_path)
    proc = execute(run, *(['--frame', str(run/'frame.json')] if transform else []))
    assert proc.returncode == 0, proc.stderr
    out = run/'result'
    recon['verify'](out)
    for name in ['half1', 'half2', 'consensus']:
        with mrcfile.open(out/(name+'.mrc')) as m:
            assert m.voxel_size.x == 3.
            peak = np.unravel_index(m.data.argmax(), m.data.shape)
            assert peak == ((13,14,12) if transform else (12,13,14))
    poses = starfile.read(out/'poses.star')
    assert poses.rlnRandomSubset.tolist() == [2,1,1,2]
    assert poses.rlnCoordinateX.tolist() == [3,0,2,1]
    assert 'rlnImageName' not in poses and 'rlnCtfImage' not in poses
    assert np.allclose(poses.rlnOriginZ, int(transform))
    if not transform:
        assert np.allclose(poses.rlnOriginX, 1)
        assert poses.rlnAngleRot.tolist() == [90,0,0,90]
    assert execute(run).returncode != 0
    (out/'poses.star').write_text('changed')
    with pytest.raises(ValueError, match='poses.star'):
        recon['verify'](out)


@pytest.mark.parametrize('column,value', [('rlnCoordinateX', 999), ('rlnCtfImage','c0.mrc'),
                                           ('rlnImageName','p0.mrc'), ('rlnRandomSubset',1),
                                           ('rlnPixelSize',1)])
def test_reject_stale_or_ambiguous_selection(tmp_path, column, value):
    run = dataset(tmp_path)
    df = starfile.read(run/'sel.star')
    df.loc[0,column] = value
    starfile.write(df, run/'sel.star', overwrite=True)
    assert execute(run).returncode != 0
    assert not (run/'result').exists()


def test_reproducible_half_assignment():
    df = pd.DataFrame(index=list('fecadbg'))
    def assign(frame):
        return dict(zip(frame.index, recon['split'](frame, 89)))
    assert assign(df) == assign(df.iloc[::-1])
    assert sorted(assign(df).values()) == [1,1,1,2,2,2,2]


def test_epoch_mismatch(tmp_path):
    run = dataset(tmp_path)
    (run/'sel.star.selection.json').write_text(json.dumps({'epoch': 1}))
    assert 'epoch or checksum mismatch' in execute(run).stderr


def test_species_handoff(tmp_path):
    import os
    import shlex

    run = dataset(tmp_path)
    repo = SCRIPT.parents[2]
    skill = tmp_path/'skill'
    skill.mkdir()
    (skill/'scripts').symlink_to(SCRIPT.parent, target_is_directory=True)
    maps = run/'bundle'
    (tmp_path/'m').mkdir()
    (tmp_path/'m/test.population').touch()
    tools = tmp_path/'bin'
    tools.mkdir()
    mt = tools/'MTools'
    mt.write_text('#!/bin/bash\nprintf "%s\\n" "$@" > invoked\n')
    mt.chmod(0o755)
    conf = dict(WORK_DIR=tmp_path, OUTPUT_DIR=run, ANALYZE_EPOCH=0, OPUSET_ENV='test',
                M_SELECTION_STAR=run/'sel.star', M_RECON_DIR=maps, TM_LABEL='test', OUTPUT_ANGPIX=3,
                M_HALF1=maps/'half1.mrc', M_HALF2=maps/'half2.mrc', M_MASK=maps/'halfmap_mask.mrc',
                M_PARTICLES_STAR=maps/'poses.star', WARP_ENV='test', WARP_DIR=tools,
                M_MASK_TOOL=repo/'opus-et-analysis/scripts/gen_mask_from_map.py',
                POPULATION_NAME='test', SPECIES_BASE='test', ANGPIX_RESAMPLE=1, SYM='C1',
                LOWPASS=15, DIAMETER=50)
    (skill/'pipeline.conf').write_text('WORK_DIR=' + shlex.quote(str(tmp_path)) + '\n')
    (skill/'species.conf').write_text(''.join(f'{k}={shlex.quote(str(v))}\n' for k,v in conf.items()))
    wrapper = """source() { case "$1" in */.bashrc) return 0;; *) builtin source "$@";; esac; }
conda() { :; }
export -f source conda
exec bash "$1"
"""

    def phase(name):
        return subprocess.run(['bash','-c',wrapper,'_',str(SCRIPT.parent/(name+'.slurm'))],
                              cwd=tmp_path, text=True, capture_output=True,
                              env={**os.environ, 'SKILL_DIR': str(skill), 'MPLBACKEND': 'Agg',
                                   'PATH': os.pathsep.join([str(tools), str(Path(sys.executable).parent), os.environ['PATH']])})

    for name in ['reconstruct_m_halfmaps','prepare_m_halfmaps','warp_m_create_species']:
        proc = phase(name)
        assert proc.returncode == 0, proc.stdout+proc.stderr
    call = (tmp_path/'invoked').read_text().splitlines()
    for flag, key in [('--particles_relion','M_PARTICLES_STAR'),('--half1','M_HALF1'),
                      ('--half2','M_HALF2'),('--mask','M_MASK')]:
        assert call[call.index(flag)+1] == str(conf[key])
    assert (maps/'mask_overlay.png').stat().st_size > 0
    with mrcfile.open(conf['M_MASK']) as m:
        assert set(np.unique(m.data)) == {0., 1.}
    (tmp_path/'invoked').unlink()
    checksums = maps/'inputs.sha256'
    complete = checksums.read_text()
    checksums.write_text(complete.splitlines()[0] + '\n')
    assert phase('warp_m_create_species').returncode != 0
    assert not (tmp_path/'invoked').exists()
    checksums.write_text(complete)
    (maps/'poses.star').write_text('stale')
    assert phase('warp_m_create_species').returncode != 0
    assert not (tmp_path/'invoked').exists()
