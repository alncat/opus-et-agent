"""Recover a known off-axis frame from asymmetric Gaussian motifs."""
from pathlib import Path
import runpy

import numpy as np
import pytest
from scipy.spatial.transform import Rotation

scripts = Path(__file__).resolve().parents[1] / 'scripts'


def motif(sym):
    basis = Rotation.from_euler('xyz', [26, -38, 12], degrees=True).as_matrix()
    center = np.array([2., -3., 1.])
    xyz = np.indices((40,)*3)[::-1].reshape(3, -1).T - 20
    density = np.zeros(len(xyz))
    for op in Rotation.create_group(sym):
        for i, point in enumerate([[8, 0, 5], [-4, 3, -8], [4, 6, -3]]):
            delta = xyz - center - basis @ op.apply(point)
            density += (1+i*.3) * np.exp(-(delta**2).sum(1)/4)
    return density.reshape((40,)*3), basis, center


@pytest.mark.parametrize('sym', ['C2', 'C3', 'D3', 'D7'])
def test_recover_frame(sym):
    fit = runpy.run_path(str(scripts/'m_frame.py'))['fit_frame']
    a, basis, center = motif(sym)
    rng = np.random.default_rng(456)
    halves = [a + rng.normal(0, .025, a.shape) for _ in range(2)]
    report = fit(np.mean(halves, 0), halves, sym, 32)
    R = np.array(report['rotation_xyz'])
    t = np.array(report['translation_xyz_pixels'])
    assert np.linalg.det(R) == pytest.approx(1.)
    assert R[2] @ basis[:,2] > .999
    assert np.linalg.norm((R @ center + t)[:2]) < .25
    if sym.startswith('C'):
        assert t[2] == pytest.approx(0.)
    else:
        assert abs((R @ center + t)[2]) < .25
        assert max(abs(R[0] @ basis @ r.apply([1,0,0])) for r in Rotation.create_group(sym)) > .999
    assert min(report['half_cc']) > .75


def test_unreliable_fit():
    fit = runpy.run_path(str(scripts/'m_frame.py'))['fit_frame']
    a, _, _ = motif('C2')
    noise = np.random.default_rng(17).normal(size=a.shape)
    sphere = np.exp(-((np.indices(a.shape)-20)**2).sum(0)/30)
    for ref, halves, sym in [(a, [noise, a], 'C2'), (sphere, [sphere]*2, 'C3'),
                             (a, [noise, a], 'C1'),
                             (noise, [noise]*2, 'C2'), (a, [a]*2, 'O')]:
        with pytest.raises(ValueError):
            fit(ref, halves, sym, 32)
