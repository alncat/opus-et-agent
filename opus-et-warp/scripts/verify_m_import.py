"""Check an MTools create_species transaction against a Phase 8c/8d bundle."""
import argparse
import json
from pathlib import Path
import xml.etree.ElementTree as ET

import mrcfile
import numpy as np
from scipy.spatial.transform import Rotation
import starfile

from reconstruct_m_halfmaps import XYZ, EULER, ORIGIN, SUBSET, TOMO, require, sha, verify


def members(population, section, kind):
    result = {}
    for link in ET.parse(population).findall(f'{section}/{kind}'):
        path = (population.parent / link.attrib['Path']).resolve()
        props = {p.attrib['Name']: p.attrib['Value'] for p in ET.parse(path).findall('Param')}
        guid = link.attrib['GUID']
        require(guid and props['GUID'] == guid and guid not in result, f'Invalid {kind} GUID for {path}')
        result[guid] = path, props
    return result


def source_hashes(source, names):
    files = {}
    for entry in ET.parse(source).findall('Files/File'):
        name, digest = entry.attrib['Name'], entry.attrib['Hash']
        for key in {name, Path(name).stem}:
            if key in names:
                require(digest and key not in files, f'Ambiguous source file {key}')
                files[key] = digest
    require(names == set(files), f'Unregistered tomograms in {source}: {sorted(names-set(files))[:5]}')
    return files


def verify_particles(expected, path, hashes):
    actual = starfile.read(path, parse_as_string=['wrpSourceName', 'wrpSourceHash'])
    require(len(actual) == len(expected) > 0, 'Imported particle count mismatch')
    # CreateSpecies preserves input order after dropping unmatched source rows.
    require(np.array_equal(actual.wrpSourceName, expected[TOMO]), 'Tomogram name or row order mismatch')
    require(np.array_equal(actual.wrpSourceHash, expected[TOMO].map(hashes)), 'Source hash mismatch')
    require(np.array_equal(actual.wrpRandomSubset, expected[SUBSET]), 'Half-set assignment mismatch')
    scale = expected.rlnDetectorPixelSize.to_numpy() * 1e4 / expected.rlnMagnification.to_numpy()
    xyz = (expected[XYZ].to_numpy() - expected[ORIGIN].to_numpy()) * scale[:, None]
    imported = actual[['wrpCoordinate'+x+'1' for x in 'XYZ']].to_numpy()
    error = float(np.linalg.norm(imported - xyz, axis=1).max())
    require(error < .005, f'Position error {error} angstroms')
    angles = actual[['wrpAngle'+x+'1' for x in ('Rot', 'Tilt', 'Psi')]]
    def rotation(df):
        return Rotation.from_euler('zyz', -df.to_numpy(), degrees=True)
    degrees = float(np.degrees((rotation(angles).inv()*rotation(expected[EULER])).magnitude()).max())
    require(degrees < .001, f'Rotation error {degrees} degrees')
    return dict(particles=len(actual), tomograms=len(hashes), max_position_error_A=error,
                max_rotation_error_deg=degrees, half_counts=np.bincount(expected[SUBSET])[1:].tolist())


def check(args):
    pop = args.population.resolve()
    pending = Path(str(pop) + '.import-pending')
    verify(args.bundle)
    checksums = (args.bundle/'inputs.sha256').read_text()
    require(checksums == ''.join(f'{sha(args.bundle/name)}  {name}\n' for name in
                                 ('half1.mrc', 'half2.mrc', 'poses.star', 'halfmap_mask.mrc')),
            'Phase 8d inputs changed during import')
    record = json.loads((args.bundle/'reconstruction.json').read_text())
    if record.get('auto_frame'):
        frame = json.loads((args.bundle/'frame.json').read_text())
        require(args.sym.upper() in ('C1', frame['symmetry']) and
                np.isclose(frame['diameter_pixels']*record['apix'], args.diameter),
                'Fitted symmetry or diameter differs from requested import')
    species = members(pop, 'Species', 'Species')
    sources = members(pop, 'Sources', 'Source')
    matches = [g for g, (p, _) in sources.items() if p.samefile(args.source)]
    require(len(matches) == 1, f'Expected one registered source at {args.source}')
    expected = starfile.read(args.bundle/'poses.star', parse_as_string=[TOMO])
    hashes = source_hashes(args.source, set(expected[TOMO]))
    target = [g for g, (_, p) in species.items() if p['Name'] == args.name]
    require(np.isfinite([args.apix, args.diameter]).all() and min(args.apix, args.diameter) > 0,
            'Expected positive pixel size and diameter')
    request = dict(name=args.name, symmetry=args.sym.upper(), apix=args.apix, diameter=args.diameter,
                   bundle=str(args.bundle.resolve()), inputs_sha256=sha(args.bundle/'inputs.sha256'),
                   source_guid=matches[0], source_sha256=sha(args.source),
                   previous_species=sorted(set(species)-set(target)))
    if args.action == 'begin':
        require(not target, f'Species {args.name} already exists')
        with pending.open('x') as f:
            json.dump(request, f, indent=2)
        return
    require(json.loads(pending.read_text()) == request, 'Pending import or population changed')
    require(len(target) == 1,
            f'Expected exactly one new species named {args.name}')
    path, props = species[target[0]]
    require(props['Symmetry'].upper() == args.sym.upper() and
            abs(float(props['PixelSize'])-args.apix) < .0001 and
            abs(float(props['DiameterAngstrom'])-args.diameter) < .0001, 'Species metadata mismatch')
    stats = verify_particles(expected, path.with_name(path.stem+'_particles.star'), hashes)
    # CreateSpecies.cs pads all three volumes to twice the rounded diameter.
    box = 2 * round(np.float32(args.diameter) / np.float32(args.apix))
    for suffix in ('half1', 'half2', 'mask'):
        with mrcfile.mmap(path.with_name(f'{path.stem}_{suffix}.mrc')) as m:
            require(m.data.shape == (box,)*3 and
                    (m.header.mapc, m.header.mapr, m.header.maps) == (1, 2, 3) and
                    np.allclose(m.voxel_size.tolist(), args.apix, atol=.0001, rtol=0) and
                    np.isfinite(m.data).all() and m.data.min() < m.data.max(),
                    f'Invalid imported {suffix} map or sampling')
    report = dict(**request, **stats, species_guid=target[0], species_path=str(path), box=box)
    output = path.with_name('import_verification.json')
    output.write_text(json.dumps(report, indent=2, allow_nan=False) + '\n')
    pending.unlink()
    print(f'Import verified at {output}: {stats}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('begin', 'verify'))
    for arg in ('bundle', 'source', 'population'):
        parser.add_argument('--'+arg, required=True, type=Path)
    for arg in ('name', 'sym'):
        parser.add_argument('--'+arg, required=True)
    for arg in ('apix', 'diameter'):
        parser.add_argument('--'+arg, required=True, type=float)
    try:
        check(parser.parse_args())
    except (ValueError, TypeError, KeyError, AttributeError, OSError, ET.ParseError) as exc:
        parser.exit(1, f'ERROR: {exc}\n')
