"""Direct CTF-weighted reconstruction of a selected Warp particle set for MTools."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import pickle
import sys
import tempfile

import mrcfile
import numpy as np
import pandas as pd
from scipy import fft, ndimage
from scipy.spatial.transform import Rotation
import starfile


XYZ = ['rlnCoordinate' + axis for axis in 'XYZ']
EULER = ['rlnAngle' + angle for angle in ('Rot', 'Tilt', 'Psi')]
ORIGIN = ['rlnOrigin' + axis for axis in 'XYZ']
TOMO = 'rlnMicrographName'
SUBSET = 'rlnRandomSubset'


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha(path):
    with path.open('rb') as stream:
        h = hashlib.sha256()
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(block)
        return h.hexdigest()


def table(path, root):
    names = [TOMO, 'rlnImageName', 'rlnCtfImage']
    blocks = starfile.read(path, always_dict=True, parse_as_string=names)
    frames = [v for v in blocks.values() if isinstance(v, pd.DataFrame) and 'rlnImageName' in v]
    require(len(frames) == 1 and not frames[0].empty, f'Expected one particle table in {path}')
    df = frames[0].copy()
    for col in names:
        require(not df[col].isna().any() and not df[col].isin(['', '.', '?']).any(),
                f'Missing {col} in {path}')
    for col in names[1:]:
        df[col] = [(root / p).resolve() for p in df[col]]
    require(df.rlnImageName.is_unique, f'Duplicate images in {path}. De-expand particles first.')
    return df.set_index('rlnImageName')


def split(df, seed):
    if SUBSET in df:
        labels = df[SUBSET].to_numpy(float)
        require(np.isin(labels, [1, 2]).all() and len(np.unique(labels)) == 2,
                'Expected both half labels 1 and 2')
        return labels.astype(int)
    require(len(df) >= 2, 'At least two particles are required')
    # Stable under reordering the same selection.
    order = np.random.default_rng(seed).permutation(np.argsort(df.index.to_numpy()))
    labels = np.ones(len(df), int)
    labels[order[len(df) // 2:]] = 2
    return labels


def particle_inputs(args):
    cfg_path = args.run / 'config.pkl'
    pose = args.run / f'pose.{args.epoch}.pkl'
    cfg = pickle.loads(cfg_path.read_bytes())
    data = cfg['dataset_args']
    require(data.get('ind') is None, 'Indexed training requires an explicit index mapping')
    box = int(cfg['lattice_args']['D']) - 1
    require(box >= 16 and box % 2 == 0, 'Expected an even subtomogram box')
    source = args.run / data['particles']
    root = args.run / data['datadir']
    paths = [cfg_path, pose, source, args.selection]
    receipt = Path(str(args.selection) + '.selection.json')
    if receipt.exists():
        record = json.loads(receipt.read_text())
        require(record['epoch'] == args.epoch and record['run'] == str(args.run.resolve())
                and record['sha256'] == sha(args.selection), 'Selection run, epoch or checksum mismatch')
        paths.append(receipt)
    elif args.selection.parent.parent.name.startswith('analyze.'):
        require(args.selection.parent.parent.resolve() == (args.run / f'analyze.{args.epoch}').resolve(),
                'Selection path belongs to another run or epoch')
    if args.frame:
        paths.append(args.frame)
    hashes = {str(p.resolve()): sha(p) for p in paths}
    full = table(source, root)
    selected = table(args.selection, root)
    idx = full.index.get_indexer(selected.index)
    require((idx >= 0).all(), 'Selection contains images outside the training STAR')
    rows = full.iloc[idx].copy()
    require(rows[[TOMO, 'rlnCtfImage']].equals(selected[[TOMO, 'rlnCtfImage']]),
            'Tomogram or CTF mismatch for selected image')
    require(np.isfinite(rows[XYZ].to_numpy(float)).all() and
            np.allclose(rows[XYZ], selected[XYZ], atol=0.0001, rtol=0),
            'Particle coordinate mismatch')
    require(not rows.duplicated([TOMO, *XYZ]).any(), 'Duplicate physical coordinates')
    for df in (rows, selected):
        for key in ('rlnPixelSize', 'rlnImagePixelSize'):
            if key in df:
                require(np.allclose(df[key], args.apix, atol=0.001), f'Inconsistent {key}')
        if 'rlnDetectorPixelSize' in df:
            scale = df.rlnDetectorPixelSize * 1e4 / df.rlnMagnification
            require(np.allclose(scale, args.apix, atol=0.001), 'Inconsistent coordinate scale')
    if SUBSET in selected:
        if SUBSET in rows:
            require(np.array_equal(rows[SUBSET], selected[SUBSET]), 'Conflicting half labels')
        rows[SUBSET] = selected[SUBSET]
    labels = split(rows, args.seed)
    # The selected STAR can contain picking angles or already-injected origins.
    # Always take the full pose once from the training checkpoint.
    _, trans, angles = pickle.loads(pose.read_bytes())
    require(trans.shape == angles.shape == (len(full), 3), 'Pose count or shape mismatch')
    origins = trans[idx].astype(float) * box
    eulers = angles[idx].astype(float)
    require(np.isfinite(origins).all() and np.isfinite(eulers).all(), 'Nonfinite poses')
    rotations = Rotation.from_euler('zyz', -eulers, degrees=True).as_matrix()
    frame_transform = None
    if args.frame:
        # Map coordinates in XYZ voxels relative to box//2: q_new = R q_old + t.
        frame = json.loads(args.frame.read_text())
        R = np.asarray(frame.get('rotation_xyz', frame.get('R')), float)
        t = np.asarray(frame.get('translation_xyz_pixels', frame.get('t')), float)
        require(R.shape == (3, 3) and np.allclose(R.T @ R, np.eye(3), atol=1e-6)
                and np.isclose(np.linalg.det(R), 1) and t.shape == (3,) and np.isfinite(t).all(),
                'Expected a proper rotation and a finite XYZ translation')
        frame_transform = R, t
    out = rows[[*XYZ, TOMO]].reset_index(drop=True)
    out[EULER] = eulers
    out[ORIGIN] = origins
    out['rlnMagnification'] = 10000.
    out['rlnDetectorPixelSize'] = args.apix
    out[SUBSET] = labels
    return box, rows, rotations, origins, out, hashes, frame_transform


def volume(path, shape, apix):
    with mrcfile.open(path) as m:
        require(m.data.shape == shape and int(m.header.mode) in (2, 12)
                and (m.header.mapc, m.header.mapr, m.header.maps) == (1, 2, 3),
                f'Expected float MRC, XYZ axes and ZYX shape {shape} in {path}')
        require(np.allclose(m.voxel_size.tolist(), apix, atol=0.001), f'Pixel size mismatch in {path}')
        a = np.asarray(m.data, np.float32)
        require(np.isfinite(a).all(), f'Nonfinite values in {path}')
        return a


def grid(n, radius):
    require(4 <= radius < n // 2, 'Fourier radius must lie in [4, box/2)')
    z, y, x = np.ogrid[-radius:radius+1, -radius:radius+1, :radius+1]
    iz, iy, ix = np.nonzero(z*z + y*y + x*x <= radius**2)
    return np.stack([ix, iy-radius, iz-radius]).astype('f')


def contribution(image, ctf_path, rotation, origin, n, apix, k):
    a = volume(image, (n, n, n), apix)
    ctf = volume(ctf_path, (n, n, n//2+1), apix)
    obs = fft.rfftn(fft.ifftshift(a), workers=1)
    # Consensus frequency q samples the observation at R q. Compute the phase
    # on the original signed grid before reflecting negative X for sampling.
    xyz = rotation.astype('f') @ k
    phase = np.exp((-2j*np.pi/n) * (origin.astype('f') @ xyz))
    neg = xyz[0] < 0
    xyz[:, neg] *= -1

    def sample(field):
        return ndimage.map_coordinates(field, xyz[::-1], order=1, mode='grid-wrap', prefilter=False)
    num = sample(obs * ctf)
    num[neg] = num[neg].conj()
    return num * phase, sample(ctf * ctf)


def reconstruct(n, k, numerator, denominator):
    r = np.linalg.norm(k, axis=0)
    radius = r.max()
    # Integer shells reproduce the original (9, 22) and (12, 27) bands at
    # radii 30 and 38. Exclude the DC term and taper to zero at the cutoff.
    band = (r > round(.31 * radius)) & (r < np.ceil(.71 * radius))
    reg = .10 * np.median(denominator[band])
    require(np.isfinite(reg) and reg > 0, 'Insufficient CTF support')
    start = round(.76 * radius)
    taper = .5 + .5*np.cos(np.pi*np.clip((r - start) / (radius - start), 0, 1))
    taper[r == 0] = 0
    f = np.zeros((n, n, n//2+1), np.complex128)
    f[tuple(k[::-1].astype(int))] = numerator / (denominator + reg) * taper
    a = fft.fftshift(fft.irfftn(f))
    sigma = a.std()
    require(np.isfinite(sigma) and sigma > 0, 'Empty or nonfinite reconstruction')
    return (a / sigma).astype('f')


def transform_map(result, frame):
    if frame is not None:
        # Apply one common fitted transform after inversion, as in the original
        # species exports. scipy samples old ZYX coordinates for each new voxel.
        R, t = frame
        inverse = R.T[::-1, ::-1]
        center = np.full(3, len(result) // 2)
        result = ndimage.affine_transform(result, inverse,
                                           offset=center - inverse @ (center + t[::-1]), order=3)
        require(result.std() > 0, 'Frame moves the map outside the box')
    return result


def save(path, array, apix):
    with mrcfile.new(path) as m:
        m.set_data(np.ascontiguousarray(array, dtype='f'))
        m.voxel_size = apix
        m.update_header_stats()


def build(args):
    require(not args.out.exists(), f'Choose a new M_RECON_DIR. Already exists: {args.out}')
    require(args.epoch >= 0 and args.workers > 0 and 0 < args.apix < np.inf, 'Invalid parameters')
    n, rows, rotations, origins, star, inputs, frame = particle_inputs(args)
    radius = args.radius if args.radius is not None else round(.30*n)
    k = grid(n, radius)
    num = np.zeros((2, k.shape[1]), complex)
    den = np.zeros_like(num.real)
    images, ctfs = rows.index.to_numpy(), rows.rlnCtfImage.to_numpy()
    labels = star[SUBSET].to_numpy()

    def one(i):
        return contribution(images[i], ctfs[i], rotations[i], origins[i], n, args.apix, k)

    with ThreadPoolExecutor(args.workers) as pool:
        # Bound in-flight Fourier arrays, including on Python before 3.14.
        for start in range(0, len(star), args.workers):
            batch = range(start, min(start + args.workers, len(star)))
            for i, (a, b) in zip(batch, pool.map(one, batch)):
                num[labels[i]-1] += a
                den[labels[i]-1] += b
            if start % (100 * args.workers) == 0:
                print(f'{batch.stop}/{len(star)} particles', flush=True)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=args.out.parent) as tmp:
        dest = Path(tmp) / 'ready'
        dest.mkdir()
        halves = [reconstruct(n, k, num[i], den[i]) for i in range(2)]
        consensus = reconstruct(n, k, num.sum(0), den.sum(0))
        if args.auto_frame:
            from m_frame import fit_frame
            require(args.diameter is not None, 'Set --diameter in angstroms for --auto-frame')
            report = fit_frame(consensus, halves, args.auto_frame, args.diameter / args.apix)
            frame = np.array(report['rotation_xyz']), np.array(report['translation_xyz_pixels'])
            (dest / 'frame.json').write_text(json.dumps(report, indent=2, allow_nan=False) + '\n')
            print('Fitted frame:', report, flush=True)
        if frame is not None:
            # Keep each particle fixed in the tomogram when q_new = R q_old + t.
            R, t = frame
            exported = rotations @ R.T
            star[EULER] = Rotation.from_matrix(exported.transpose(0, 2, 1)).as_euler('ZYZ', degrees=True)
            star[ORIGIN] = origins + exported @ t
        for name, data in zip(('half1', 'half2', 'consensus'), [*halves, consensus]):
            save(dest / f'{name}.mrc', transform_map(data, frame), args.apix)
        starfile.write(star, dest / 'poses.star', float_format='%.9f')
        require(all(sha(Path(p)) == h for p, h in inputs.items()), 'Inputs changed during reconstruction')
        counts = np.bincount(labels)[1:].tolist()
        record = dict(epoch=args.epoch, box=n, apix=args.apix, seed=args.seed, radius=radius,
                      frame=str(args.frame.resolve()) if args.frame else None,
                      auto_frame=args.auto_frame,
                      split='provided' if SUBSET in rows else 'seeded',
                      counts=counts, inputs=inputs, outputs={p.name: sha(p) for p in dest.iterdir()})
        (dest / 'reconstruction.json').write_text(json.dumps(record, indent=2) + '\n')
        dest.rename(args.out)
    print(f'Wrote {args.out}, halves {counts}, {n}^3 at {args.apix} Å/voxel')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ('run', 'selection', 'out'):
        parser.add_argument('--'+arg, type=Path, required=True)
    parser.add_argument('--epoch', type=int, required=True)
    parser.add_argument('--apix', type=float, required=True)
    parser.add_argument('--seed', type=int, default=0)
    parser.add_argument('--workers', type=int, default=1)
    parser.add_argument('--radius', type=int)
    frames = parser.add_mutually_exclusive_group()
    frames.add_argument('--frame', type=Path)
    frames.add_argument('--auto-frame', metavar='SYM')
    parser.add_argument('--diameter', type=float, help='Molecular diameter in angstroms')
    try:
        build(parser.parse_args())
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(1, f'ERROR: {exc}\n')


def verify(directory):
    record = json.loads((directory / 'reconstruction.json').read_text())
    expected = {'half1.mrc', 'half2.mrc', 'consensus.mrc', 'poses.star'}
    if record.get('auto_frame'):
        expected.add('frame.json')
    require(set(record['outputs']) == expected, 'Incomplete reconstruction record')
    for name, checksum in record['outputs'].items():
        require(sha(directory / name) == checksum, f'Changed reconstruction output: {name}')
    for name, checksum in record['inputs'].items():
        require(sha(Path(name)) == checksum, f'Changed reconstruction input: {name}')
    print(f"Verified epoch {record['epoch']}, halves {record['counts']}")


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == 'verify':
        verify(Path(sys.argv[2]))
    elif len(sys.argv) == 4 and sys.argv[1] == 'check-mask':
        info = json.loads((Path(sys.argv[2]) / 'reconstruction.json').read_text())
        mask = volume(Path(sys.argv[3]), (info['box'],) * 3, info['apix'])
        require(mask.min() == 0 and mask.max() == 1 and np.all((mask == 0) | (mask == 1)),
                'Expected a nonempty binary molecule mask')
    else:
        main()
