"""Read-only checks for Warp M population membership, isolation and particle overlap."""
import argparse
import itertools
import json
from pathlib import Path
import xml.etree.ElementTree as ET


def members(population, section, kind):
    result = {}
    for link in ET.parse(population).findall(f'{section}/{kind}'):
        path = (population.parent / link.attrib['Path']).resolve(strict=True)
        props = {p.attrib['Name']: p.attrib['Value'] for p in ET.parse(path).findall('Param')}
        guid = link.attrib['GUID']
        if not guid or props['GUID'] != guid or guid in result:
            raise ValueError(f'Invalid {kind} GUID for {path}')
        result[guid] = path, props
    return result


def registered(pop):
    if Path(str(pop) + '.import-pending').exists():
        raise ValueError(f'Unverified species import for {pop}')
    species = members(pop, 'Species', 'Species')
    sources = members(pop, 'Sources', 'Source')
    if not species or not sources:
        raise ValueError(f'Incomplete population {pop}')
    return species, sources


def member(pop, name):
    species, _ = registered(pop)
    matches = [path for path, props in species.values()
               if name in (path.parent.name, props['Name'])]
    if len(matches) != 1:
        raise ValueError(f'Expected one registered species for {name!r}, found {len(matches)}')
    return matches[0]


def audit(populations):
    """Compare active writable roots and files, excluding immutable version archives."""
    seen, roots, result = {}, {}, []
    for arg in populations:
        pop = arg.resolve(strict=True)
        species, sources = registered(pop)
        dirs = {pop.parent, (pop.parent/'refinement_temp').resolve()}
        files = {pop}
        record = dict(population=str(pop), species=[], sources=[])
        for kind, group in [('species', species), ('sources', sources)]:
            for guid, (path, props) in group.items():
                dirs.add(path.parent)
                files.add(path)
                record[kind].append(dict(guid=guid, path=str(path), name=props.get('Name'),
                                         version=props.get('Version'), symmetry=props.get('Symmetry')))
                if kind == 'species':
                    for suffix in ('_particles.star', '_half1.mrc', '_half2.mrc', '_mask.mrc'):
                        if not path.with_name(path.stem + suffix).is_file():
                            raise ValueError(f'Missing {suffix} for {path}')
                else:
                    entries = ET.parse(path).findall('Files/File')
                    if not entries:
                        raise ValueError(f'Empty source {path}')
                    for entry in entries:
                        xml = path.parent / (Path(entry.attrib['Name']).stem + '.xml')
                        if not xml.is_file():
                            raise ValueError(f'Missing tilt metadata {xml}')
                files.update(p for p in path.parent.iterdir()
                             if p.suffix in ('.xml', '.mrc', '.star', '.pt', '.species', '.source')
                             and p.is_file())
        for previous, paths in roots.items():
            for a, b in itertools.product(paths, dirs):
                if a == b or a in b.parents or b in a.parents:
                    raise ValueError(f'Overlapping workspaces for {previous} and {pop} at {a}, {b}')
        roots[pop] = dirs
        for path in sorted(files):
            stat = path.stat()
            key = stat.st_dev, stat.st_ino
            if key in seen and seen[key][0] != pop:
                raise ValueError(f'Shared writable file {seen[key][1]} and {path}')
            seen[key] = pop, path
        result.append(record)
    return result


def picks(path):
    import numpy as np
    import starfile

    tomo = 'rlnMicrographName'
    df = starfile.read(path, parse_as_string=[tomo])
    if isinstance(df, dict) or not len(df) or df[tomo].isna().any() or df[tomo].str.strip().eq('').any():
        raise ValueError(f'Expected one nonempty particle table with tomogram names in {path}')
    scale = df[['rlnDetectorPixelSize', 'rlnMagnification']].to_numpy(float)
    xyz = df[['rlnCoordinate' + ax for ax in 'XYZ']].to_numpy(float)
    if not np.isfinite(scale).all() or (scale <= 0).any() or not np.isfinite(xyz).all():
        raise ValueError(f'Invalid coordinates or pixel scale in {path}')
    # Match original picks. Origins change with pose refinement and frame centering.
    xyz *= (scale[:, 0] * 1e4 / scale[:, 1])[:, None]
    halves = df.rlnRandomSubset.to_numpy(float)
    if not np.isin(halves, [1, 2]).all():
        raise ValueError(f'Expected half-set labels 1 or 2 in {path}')
    return xyz, halves.astype(int), df.groupby(tomo).indices


def overlap(left, right, radius):
    import numpy as np
    from scipy.spatial import cKDTree

    if not np.isfinite(radius) or radius <= 0:
        raise ValueError('Specify a positive finite matching radius in angstroms')
    a, ha, ga = picks(left)
    b, hb, gb = picks(right)
    common = ga.keys() & gb.keys()
    if not common:
        raise ValueError('No common tomogram names. Check source identity and naming.')
    counts = np.zeros((2, 2), dtype=int)
    da, db = np.zeros(len(a), int), np.zeros(len(b), int)
    matched = 0
    for name in sorted(common):
        ia, ib = ga[name], gb[name]
        pairs = cKDTree(a[ia]).sparse_distance_matrix(cKDTree(b[ib]), radius, output_type='coo_matrix')
        i, j = ia[pairs.row], ib[pairs.col]
        np.add.at(da, i, 1)
        np.add.at(db, j, 1)
        unique = (da[i] == 1) & (db[j] == 1)
        np.add.at(counts, (ha[i[unique]] - 1, hb[j[unique]] - 1), 1)
        matched += int(unique.sum())

    def stats(path, xyz, groups, degree):
        duplicates = sum(len(idx) - len(np.unique(xyz[idx], axis=0)) for idx in groups.values())
        return dict(path=str(path), particles=len(xyz), tomograms=len(groups),
                    duplicate_rows=duplicates, ambiguous_rows=int((degree > 0).sum()) - matched,
                    matched_fraction=matched / len(xyz))

    return dict(left=stats(left, a, ga, da), right=stats(right, b, gb, db),
                radius_angstrom=radius, common_tomograms=len(common), unique_pairs=matched,
                half_counts=counts.tolist(), opposite_half=int(counts.sum()-counts.trace()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='action', required=True)
    check = commands.add_parser('audit', help='Inspect registered members and compare writable paths')
    check.add_argument('populations', type=Path, nargs='+')
    select = commands.add_parser('member', help='Resolve a registered species by name or hashed folder')
    select.add_argument('population', type=Path)
    select.add_argument('name')
    compare = commands.add_parser('overlap', help='Compare two original RELION M import STAR files')
    compare.add_argument('left', type=Path)
    compare.add_argument('right', type=Path)
    compare.add_argument('--radius-angstrom', required=True, type=float)
    args = parser.parse_args()
    try:
        if args.action == 'member':
            print(member(args.population.resolve(strict=True), args.name))
        elif args.action == 'audit':
            print(json.dumps(audit(args.populations), indent=2))
        else:
            print(json.dumps(overlap(args.left, args.right, args.radius_angstrom), indent=2))
    except (OSError, ValueError, KeyError, AttributeError, ET.ParseError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    main()
