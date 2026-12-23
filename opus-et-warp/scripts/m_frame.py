"""Estimate a shared rigid frame in XYZ voxels. Never symmetrize the maps."""
import re

import numpy as np
from scipy import ndimage, optimize
from scipy.spatial.transform import Rotation


def density_center(a, radius):
    """Positive-density centroid within the central search region."""
    n = len(a)
    low = ndimage.gaussian_filter(a.astype(float), max(.8, radius/20))
    d = np.arange(n) - n//2
    outside = sum(x*x for x in np.ix_(d, d, d)) > min(1.25*radius, n/2-1)**2
    values = low[~outside]
    weights = np.maximum(low - (values.mean() + values.std()), 0)
    weights[outside] = 0
    if not np.isfinite(weights.sum()) or weights.sum() <= 0:
        raise ValueError('Insufficient density for centering')
    return np.array(ndimage.center_of_mass(weights))[::-1] - n//2


def basis(axis):
    # Shortest proper rotation onto +Z. Pick the northern representative.
    z = axis if axis[2] >= 0 else -axis
    return Rotation.from_quat([z[1], -z[0], 0, 1+z[2]]).as_matrix()


def scorer(a, points, smooth=None):
    # Bandpass to reduce sensitivity to spherical envelopes and high-frequency noise.
    field = (ndimage.gaussian_filter(a, smooth) if smooth else
             ndimage.gaussian_filter(a, .8) - ndimage.gaussian_filter(a, 3.))
    def sample(x):
        v = ndimage.map_coordinates(field, x[:, ::-1].T + len(a)//2,
                                    order=1, prefilter=False, output=float)
        v -= v.mean()
        return v / max(np.linalg.norm(v), 1e-30)
    original = sample(points)

    def score(axis, center, angles):
        total = 0.
        for angle in angles:
            matrix = Rotation.from_rotvec(axis*angle).as_matrix()
            total += original @ sample((points-center) @ matrix.T + center)
        return float(total / len(angles))
    return score


def fit_frame(consensus, halves, symmetry, diameter):
    """Search unoriented axes, then optimize angle and transverse line position."""
    sym = symmetry.upper()
    if not re.fullmatch(r'C[1-9][0-9]?|D(?:[2-9]|[1-9][0-9])', sym):
        raise ValueError('Automatic fitting supports Cn and Dn only. Supply M_FRAME_JSON or M_AUTO_FRAME=0')
    order = int(sym[1:])
    radius = min(len(consensus)/2-2, diameter/2)
    if radius < 4 or not np.isfinite(diameter):
        raise ValueError('Invalid molecular diameter or box for frame fitting')
    center = density_center(consensus, radius)
    report = dict(symmetry=sym, diameter_pixels=diameter, radius_pixels=radius)
    rng = np.random.default_rng(0)
    points = rng.uniform(-1, 1, (32000, 3))
    points = points[np.linalg.norm(points, axis=1) < 1][:12000] * (.90*radius) + center
    if order == 1:
        offsets = [np.linalg.norm(density_center(a, radius)-center) for a in halves]
        if max(offsets) > max(1.5, .15*radius):
            raise ValueError('Half-map density centers disagree')
        samples = [ndimage.map_coordinates(ndimage.gaussian_filter(a, 1.), points[:, ::-1].T
                                            + len(a)//2, order=1) for a in halves]
        agreement = float(np.corrcoef(samples)[0, 1])
        if not agreement >= .20:
            raise ValueError('Insufficient half-map agreement for centering')
        report.update(half_center_errors_pixels=offsets, half_density_cc=agreement)
        R = np.eye(3)
    else:
        # Include a large rotation for high orders to disfavor almost-identity fits.
        angles = [2*np.pi*k/order for k in sorted({1, order//2})]
        coarse = scorer(consensus, points[:1800], smooth=max(1., radius/14))
        fine = scorer(consensus, points)
        seeds = []
        for i in range(900):
            z = (i+.5)/900
            phi = i*np.pi*(3-np.sqrt(5))
            seeds.append(np.array([np.cos(phi), np.sin(phi), 0])*np.sqrt(1-z*z) + [0,0,z])

        def refine(axis, point, score):
            initial = basis(axis)
            def unpack(v):
                r = Rotation.from_rotvec([v[0]/radius, v[1]/radius, 0]).as_matrix() @ initial
                return r[2], point + v[2:] @ r[:2]
            result = optimize.minimize(lambda v: -score(*unpack(v), angles), np.zeros(4),
                                       method='L-BFGS-B', bounds=[(-.45*radius, .45*radius)]*4,
                                       options=dict(eps=.001, maxiter=50))
            return -result.fun, *unpack(result.x)

        candidates = [refine(u, center, coarse) for u in np.eye(3)]
        for axis in sorted(seeds, key=lambda u: -coarse(u, center, angles)):
            if all(abs(axis @ old) < .96 for _, old, _ in candidates):
                candidates.append(refine(axis, center, coarse))
                if len(candidates) == 8:
                    break
        _, axis, point = max((refine(u, p, fine) for _, u, p in candidates), key=lambda v: v[0])
        R = basis(axis)
        axis = R[2]
        center = point - axis*(axis @ point)
        cc = fine(axis, center, angles)
        # A sphere can have a perfect score for every axis. Require tilt contrast.
        tilted = [fine(np.cos(.35)*axis + np.sin(.35)*u, center, angles)
                  for u in (R[0], -R[0], R[1], -R[1])]
        if cc < .35 or cc - np.mean(tilted) < .04:
            raise ValueError('Weak or ambiguous symmetry axis. Inspect maps and SYM before overriding')
        checks = [scorer(a, points) for a in halves]
        half_cc = [score(axis, center, angles) for score in checks]
        report.update(axis_xyz=axis.tolist(), consensus_cc=cc, half_cc=half_cc,
                      tilted_cc=tilted, angles_deg=np.degrees(angles).tolist())
        if min(half_cc) < .20:
            raise ValueError('Insufficient half-map support for symmetry axis')
        if sym.startswith('D'):
            # A perpendicular C2 fixes both the azimuth and the axial offset.
            def secondary(v):
                phi = v[0]/radius
                return np.cos(phi)*R[0] + np.sin(phi)*R[1], center + v[1]*axis
            def loss(v):
                return -fine(*secondary(v), [np.pi])
            initial_z = axis @ point
            start = min(([phi*radius, initial_z] for phi in np.linspace(0, np.pi/order, 72,
                                                                        endpoint=False)), key=loss)
            result = optimize.minimize(loss, start, method='L-BFGS-B',
                                       bounds=[(-np.pi*radius/order, 2*np.pi*radius/order),
                                               (-.5*radius, .5*radius)], options=dict(eps=.001))
            x, center = secondary(result.x)
            support = [score(x, center, [np.pi]) for score in checks]
            mid = Rotation.from_rotvec(axis*np.pi/(2*order)).apply(x)
            mid_cc = fine(mid, center, [np.pi])
            if -result.fun < .35 or min(support) < .20 or -result.fun - mid_cc < .04:
                raise ValueError('Weak or ambiguous perpendicular twofold axis')
            report.update(twofold_xyz=x.tolist(), twofold_cc=float(-result.fun),
                          twofold_half_cc=support, twofold_midpoint_cc=mid_cc)
            R = np.stack([x, np.cross(axis, x), axis])
    if np.linalg.norm(center) > .5*radius:
        raise ValueError('Large fitted displacement. Inspect centering before overriding')
    report.update(center_xyz_pixels=center.tolist(), rotation_xyz=R.tolist(),
                  translation_xyz_pixels=(-R @ center).tolist())
    return report
