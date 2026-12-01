#!/usr/bin/env python3
"""Isolate WARP's fixed subtomo/ export tree into a species-specific DATADIR.

WarpTools ts_export_particles always writes subtomograms under
``<processing_dir>/subtomo/``. When ``DATADIR`` points elsewhere (e.g.
``<processing_dir>/subtomo_fas``), this helper moves ``subtomo/`` into
``DATADIR`` and rewrites the matching ``subtomo/`` path prefix in the
exported STAR file atomically, leaving ``<processing_dir>/subtomo/`` free
for subsequent species exports.

When ``DATADIR`` is blank or resolves to ``<processing_dir>/subtomo``, this
script is a safe no-op.
"""
from __future__ import annotations

import argparse
import os
import hashlib
import json
import shlex
import tempfile
import uuid
import sys
from pathlib import Path


def _prepare(star, src, dst, *, contents=None):
    """Validate each particle reference before constructing the replacement STAR."""
    original = star.read_bytes() if contents is None else contents
    lines = []
    columns = []
    rows = 0
    for line in original.decode().splitlines(keepends=True):
        text = line.strip()
        if text == "loop_" or text.startswith("data_"):
            columns = []
        elif text.startswith("_"):
            columns.append(text.split()[0])
        elif text and not text.startswith("#") and "_rlnImageName" in columns:
            fields = shlex.split(text, comments=True)
            if len(fields) != len(columns):
                raise ValueError(f"Malformed particle row in {star}")
            for col in ("_rlnImageName", "_rlnCtfImage"):
                if col not in columns:
                    continue
                i = columns.index(col)
                index, sep, name = fields[i].rpartition("@")
                path = Path(name)
                resolved = (star.parent / path).resolve()
                if not resolved.is_relative_to(src) and path.parts[:1] == ("subtomo",):
                    resolved = (src.parent / path).resolve()
                if not resolved.is_relative_to(src) or not resolved.is_file():
                    raise ValueError(f"Missing or foreign {col}: {name}")
                target = dst / resolved.relative_to(src)
                replacement = str(target) if path.is_absolute() else os.path.relpath(target, star.parent)
                if name.startswith("./") and not replacement.startswith("."):
                    replacement = "./" + replacement
                fields[i] = index + sep + replacement
            line = " ".join(shlex.quote(f) for f in fields) + "\n"
            rows += 1
        lines.append(line)
    if not rows:
        raise ValueError(f"No particle rows in {star}")
    return {"before": hashlib.sha256(original).hexdigest(), "text": "".join(lines), "rows": rows}


def _atomic_write(path, text):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as f:
        f.write(text)
    os.replace(f.name, path)


def isolate_export(processing_dir, datadir, export_star, *, abort_on_existing=True):
    proc = Path(processing_dir).resolve()
    src = proc / "subtomo"
    dst = Path(datadir).resolve() if datadir else src
    star = Path(export_star).resolve()
    if dst == src and not (proc / ".subtomo-relocation.json").exists():
        return {"isolated": False, "reason": "same_directory"}
    if src.is_symlink() or dst in src.parents or src in dst.parents or dst in star.parents or src in star.parents:
        raise ValueError(f"Overlapping export paths: {dst}")
    journal = proc / ".subtomo-relocation.json"
    if journal.exists():
        pending = json.loads(journal.read_text())
        if (pending["dst"], pending["star"]) != (str(dst), str(star)):
            raise ValueError(f"Finish pending export in {journal} first")
    else:
        if not src.is_dir():
            raise FileNotFoundError(src)
        if dst.exists() and (not dst.is_dir() or (any(dst.iterdir()) and abort_on_existing)):
            raise FileExistsError(dst)
        pending = _prepare(star, src, dst)
        pending.update(dst=str(dst), star=str(star))
        _atomic_write(journal, json.dumps(pending))
    current = star.read_bytes()
    if current != pending["text"].encode() and hashlib.sha256(current).hexdigest() != pending["before"]:
        raise ValueError(f"Export STAR changed during relocation: {star}")
    if src.exists():
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src.stat().st_dev != dst.parent.stat().st_dev:
            raise ValueError("Export relocation requires the same filesystem")
        if dst.exists():
            if any(dst.iterdir()):
                if abort_on_existing or dst.parent != proc or not dst.name.startswith("subtomo_"):
                    raise FileExistsError(dst)
                dst.rename(dst.with_name(dst.name + ".backup-" + uuid.uuid4().hex))
            else:
                dst.rmdir()
        src.rename(dst)
    if not dst.is_dir():
        raise FileNotFoundError(dst)
    # Check the paths as readers will see them, including when recovering a move.
    _prepare(star, dst, dst, contents=pending["text"].encode())
    _atomic_write(star, pending["text"])
    journal.unlink()
    return {"isolated": True, "from": str(src), "to": str(dst), "export_star": str(star),
            "rewritten_rows": pending["rows"]}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--processing-dir", required=True)
    ap.add_argument("--datadir", default="")
    ap.add_argument("--export-star", required=True)
    ap.add_argument("--abort-on-existing", type=int, default=1)
    args = ap.parse_args(argv)
    try:
        res = isolate_export(
            args.processing_dir,
            args.datadir,
            args.export_star,
            abort_on_existing=bool(args.abort_on_existing),
        )
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    if res["isolated"]:
        print(
            f"Isolated exported subtomograms: {res['from']} -> {res['to']} "
            f"(rewrote {res['rewritten_rows']} STAR rows in {res['export_star']})"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
