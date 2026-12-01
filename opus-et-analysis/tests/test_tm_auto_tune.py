import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import tm_auto_tune as tune


def particles(path, series, pos):
    path.write_text("data_particles\nloop_\n_rlnMicrographName\n_rlnCoordinateX\n_rlnCoordinateY\n"
                    "_rlnCoordinateZ\n_rlnPixelSize\n_rlnScore\n" +
                    "".join(f"{ts} {pos} 0 0 1 0.8\n" for ts in series))


def test_sweep_compares_fixed_budget_and_independent_holdout(tmp_path, monkeypatch):
    ref = tmp_path / "reference.star"
    particles(ref, ["tomo6", "tomo22"], 10)
    conf = tmp_path / "conf"
    conf.touch()
    variants = [dict(invert=i, lowpass_A=20 + i, angles=str(conf)) for i in (0, 1)]
    spec = dict(reference=str(ref), tomo="tomo6", holdout="tomo22", radius_A=1, species_conf=str(conf),
                variants=variants, budget=1)
    def simulate(cmd, *, env, **kwargs):
        if cmd[1].name == "tm_pilot.slurm":
            result = Path(env["OPUS_PILOT_RESULT"])
            hit = "TEMPLATE_INVERT=1" in Path(env["SPECIES_CONF"]).read_text()
            star = result.parent / "scored.star"
            particles(star, [cmd[2]], 10 if hit else 20)
            result.write_text(str(star))
    monkeypatch.setattr(tune.subprocess, "run", simulate)
    report = tune.run(spec, tmp_path, tmp_path / "output")
    assert report["recommended"] == variants[1]
    assert [t["recall"] for t in report["holdout"]] == [0, 1]
    assert json.loads((tmp_path / "output/report.json").read_text()) == report


def test_no_reference_uses_score_volume_background(tmp_path):
    star = tmp_path / "scored.star"
    particles(star, ["TS"], 10)
    (tmp_path / "background.json").write_text('{"mean":0.2,"std":0.2}')
    assert abs(tune.score({"budget":1}, "TS", star)["rank_score"] - 3) < 1e-6
