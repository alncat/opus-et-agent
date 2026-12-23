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


def test_auto_frame_preserves_world_coordinates(tmp_path):
    from scipy.spatial.transform import Rotation
    run = dataset(tmp_path)
    # Use an off-axis C2 motif in the training frame for both halves.
    motif = runpy.run_path(str(Path(__file__).with_name('test_m_frame.py')))['motif']
    density, basis, _ = motif('C2')
    cfg = pickle.loads((run/'config.pkl').read_bytes())
    cfg['lattice_args']['D'] = 41
    (run/'config.pkl').write_bytes(pickle.dumps(cfg))
    (run/'pose.0.pkl').write_bytes(pickle.dumps((None, np.zeros((4,3)), np.zeros((4,3)))))
    for i in range(4):
        for prefix, data in [('p',-density),('c',-np.ones((40,40,21)))]:
            with mrcfile.new(tmp_path/f'{prefix}{i}.mrc', overwrite=True) as m:
                m.set_data(data.astype('f'))
                m.voxel_size = 3.
    proc = execute(run, '--auto-frame', 'C2', '--diameter', '96')
    assert proc.returncode == 0, proc.stderr
    bundle = run/'result'
    frame = json.loads((bundle/'frame.json').read_text())
    pose = starfile.read(bundle/'poses.star')
    R = Rotation.from_euler('zyz', -pose[recon['EULER']].to_numpy(), degrees=True)
    assert np.allclose(R.apply([0.,0.,1.]), basis[:,2], atol=.01)
    q = np.array([1., 5., -2.])
    new = np.array(frame['rotation_xyz']) @ q + frame['translation_xyz_pixels']
    assert np.allclose(R.apply(new)-pose[recon['ORIGIN']].to_numpy(), q)
    for name in ['half1', 'half2', 'consensus']:
        with mrcfile.open(bundle/(name+'.mrc')) as m:
            rotated = np.roll(m.data[:, ::-1, ::-1], (1,1), axis=(1,2))
            assert np.corrcoef(rotated.ravel(), m.data.ravel())[0,1] > .98
    (bundle/'frame.json').write_text('{}')
    with pytest.raises(ValueError, match='frame.json'):
        recon['verify'](bundle)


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
    population = tmp_path/'m/test.population'
    source = '<Sources><Source GUID="src" Path="../ts.source"/></Sources>'
    (tmp_path/'ts.source').write_text('<Source><Param Name="GUID" Value="src"/>'
        '<Files><File Name="ts.tomostar" Hash="abc"/></Files></Source>')
    previous = '<Species GUID="old" Path="old.species"/>'
    (tmp_path/'m/old.species').write_text('<Species><Param Name="GUID" Value="old"/>'
                                           '<Param Name="Name" Value="other"/></Species>')
    population.write_text(f'<Population>{source}<Species>{previous}</Species></Population>')
    (tmp_path/'new.population').write_text(f'<Population>{source}<Species>{previous}'
        '<Species GUID="new" Path="test_new/test.species"/></Species></Population>')
    imported = tmp_path/'m/test_new'
    imported.mkdir()
    props = dict(Name='test', GUID='new', Symmetry='C1', DiameterAngstrom='50', PixelSize='1')
    (imported/'test.species').write_text('<Species>' + ''.join(
        f'<Param Name="{key}" Value="{v}"/>' for key,v in props.items()) + '</Species>')
    for name in ['half1','half2','mask']:
        with mrcfile.new(imported/f'test_{name}.mrc') as m:
            data = np.zeros((100,)*3, 'f')
            data[50,50,50] = 1
            m.set_data(data)
            m.voxel_size = 1
    tools = tmp_path/'bin'
    tools.mkdir()
    mt = tools/'MTools'
    mt.write_text('#!/bin/bash\nprintf "%s\\n" "$@" > invoked\ncp new.population m/test.population\n')
    mt.chmod(0o755)
    conf = dict(WORK_DIR=tmp_path, OUTPUT_DIR=run, ANALYZE_EPOCH=0, OPUSET_ENV='test',
                M_SELECTION_STAR=run/'sel.star', M_RECON_DIR=maps, TM_LABEL='test', OUTPUT_ANGPIX=3,
                M_HALF1=maps/'half1.mrc', M_HALF2=maps/'half2.mrc', M_MASK=maps/'halfmap_mask.mrc',
                M_PARTICLES_STAR=maps/'poses.star', WARP_ENV='test', WARP_DIR=tools,
                M_MASK_TOOL=repo/'opus-et-analysis/scripts/gen_mask_from_map.py',
                POPULATION_NAME='test', SPECIES_BASE='test', ANGPIX_RESAMPLE=1, SYM='C1',
                SOURCE_NAME='ts', PROCESSING_DIR=tmp_path, LOWPASS=15, DIAMETER=50)
    (skill/'pipeline.conf').write_text('WORK_DIR=' + shlex.quote(str(tmp_path)) + '\n')
    (skill/'species.conf').write_text(''.join(f'{k}={shlex.quote(str(v))}\n' for k,v in conf.items()))
    wrapper = """source() { case "$1" in */.bashrc) return 0;; *) builtin source "$@";; esac; }
conda() { :; }
export -f source conda
exec bash "$1"
"""

    def phase(name, **extra):
        return subprocess.run(['bash','-c',wrapper,'_',str(SCRIPT.parent/(name+'.slurm'))],
                              cwd=tmp_path, text=True, capture_output=True,
                              env={**os.environ, 'SKILL_DIR': str(skill), 'MPLBACKEND': 'Agg', **extra,
                                   'PATH': os.pathsep.join([str(tools), str(Path(sys.executable).parent), os.environ['PATH']])})

    for name in ['reconstruct_m_halfmaps','prepare_m_halfmaps']:
        proc = phase(name)
        assert proc.returncode == 0, proc.stdout+proc.stderr
    frame = json.loads((maps/'frame.json').read_text())
    assert np.allclose(frame['translation_xyz_pixels'], [-2,-1,0], atol=.12)
    with mrcfile.open(maps/'consensus.mrc') as m:
        assert np.unravel_index(m.data.argmax(), m.data.shape) == (12,12,12)
    poses = starfile.read(maps/'poses.star')
    assert np.allclose(poses[recon['ORIGIN']], [[0,2,0],[-1,-1,0],[-1,-1,0],[0,2,0]], atol=.12)
    particles = pd.DataFrame()
    for ax in 'XYZ':
        particles[f'wrpCoordinate{ax}1'] = 3*(poses['rlnCoordinate'+ax]-poses['rlnOrigin'+ax])
    for ax in ['Rot','Tilt','Psi']:
        particles[f'wrpAngle{ax}1'] = poses['rlnAngle'+ax]
    particles['wrpRandomSubset'] = poses.rlnRandomSubset
    particles['wrpSourceName'] = 'ts.tomostar'
    particles['wrpSourceHash'] = 'abc'
    table = imported/'test_particles.star'
    pending = Path(str(population)+'.import-pending')
    report = imported/'import_verification.json'
    for i, (column, value, error) in enumerate([
            ('wrpSourceHash','def','Source hash'), ('wrpRandomSubset',1,'Half-set'),
            ('wrpCoordinateX1',1234.,'Position error'), ('wrpAngleTilt1',13.,'Rotation error')]):
        bad = particles.copy()
        bad.loc[0, column] = value
        starfile.write(bad, table, overwrite=True)
        proc = phase('warp_m_create_species', M_VERIFY_ONLY=str(int(i>0)))
        assert proc.returncode and error in proc.stderr, proc.stdout+proc.stderr
        assert pending.exists() and not report.exists()
    assert 'Unverified species' in phase('warp_m_refine').stdout
    starfile.write(particles, table, overwrite=True)
    with mrcfile.open(imported/'test_mask.mrc', mode='r+') as m:
        m.voxel_size = 2.
    assert 'Invalid imported mask' in phase('warp_m_create_species', M_VERIFY_ONLY='1').stderr
    with mrcfile.open(imported/'test_mask.mrc', mode='r+') as m:
        m.voxel_size = 1.
    proc = phase('warp_m_create_species', M_VERIFY_ONLY='1')
    assert proc.returncode == 0, proc.stdout+proc.stderr
    assert not pending.exists() and json.loads(report.read_text())['half_counts'] == [2,2]
    call = (tmp_path/'invoked').read_text().splitlines()
    for flag, key in [('--particles_relion','M_PARTICLES_STAR'),('--half1','M_HALF1'),
                      ('--half2','M_HALF2'),('--mask','M_MASK')]:
        assert call[call.index(flag)+1] == str(conf[key])
    assert (maps/'mask_overlay.png').stat().st_size > 0
    with mrcfile.open(conf['M_MASK']) as m:
        assert set(np.unique(m.data)) == {0., 1.}
    (tmp_path/'invoked').unlink()
    assert 'already exists' in phase('warp_m_create_species').stderr
    assert not (tmp_path/'invoked').exists()
    checksums = maps/'inputs.sha256'
    complete = checksums.read_text()
    checksums.write_text(complete.splitlines()[0] + '\n')
    assert phase('warp_m_create_species').returncode != 0
    assert not (tmp_path/'invoked').exists()
    checksums.write_text(complete)
    (maps/'poses.star').write_text('stale')
    assert phase('warp_m_create_species').returncode != 0
    assert not (tmp_path/'invoked').exists()
