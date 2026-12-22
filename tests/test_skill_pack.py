"""Pack-level checks on the five SKILL.md files.

These guard the shape of the skills, not their content. A description that
summarises the workflow becomes a shortcut agents follow instead of reading
the body; a session log inside a reference doc explains nothing to the next
user; and a hub that does not know one of its own skills exists makes the
README lie.
"""
import re
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SKILLS = ["opus-et-conductor", "opus-et-warp", "opus-et-analysis",
          "opus-et-visualize", "opus-et-status"]


def _frontmatter(skill):
    text = (ROOT / skill / "SKILL.md").read_text()
    m = re.match(r"---\n(.*?)\n---\n", text, re.S)
    assert m, f"{skill}: no YAML frontmatter"
    return m.group(1), text[m.end():]


def _description(skill):
    fm, _ = _frontmatter(skill)
    m = re.search(r"^description:\s*(.*)$", fm, re.M)
    assert m, f"{skill}: no description"
    return m.group(1).strip().strip('"')


@pytest.mark.parametrize("skill", SKILLS)
def test_description_states_when_to_use_not_what_it_does(skill):
    """'Use when ...' puts the triggering conditions first. A description that
    opens by narrating the workflow is one an agent will follow instead of
    the body."""
    assert _description(skill).startswith("Use when"), _description(skill)[:80]


@pytest.mark.parametrize("skill", SKILLS)
def test_description_is_trigger_sized(skill):
    d = _description(skill)
    assert len(d) <= 500, f"{skill}: {len(d)} chars"
    fm, _ = _frontmatter(skill)
    assert len(fm) <= 1024


@pytest.mark.parametrize('skill', SKILLS)
def test_description_is_a_valid_quoted_yaml_scalar(skill):
    # JSON string syntax is also valid YAML. Require this portable subset so
    # descriptions containing ': ' cannot become invalid YAML mappings.
    fm, _ = _frontmatter(skill)
    scalar = re.search(r'^description: (.+)$', fm, re.M).group(1)
    assert isinstance(json.loads(scalar), str)


# One realistic ask per skill and the words an agent would search for. The
# intended skill's description must carry every term -- that is what makes it
# findable without reading all five bodies.
DISCOVERY = [
    ("opus-et-conductor", "where did my run stop, what gate is waiting on me",
     ["run", "gate"]),
    ("opus-et-conductor", "process this dataset end to end on the cluster",
     ["end-to-end", "resume"]),
    ("opus-et-warp", "template matching with PyTOM on my tomostar files",
     ["template matching", "tomostar"]),
    ("opus-et-warp", "export subtomograms with ts_export_particles",
     ["subtomogram", "ts_export_particles"]),
    ("opus-et-analysis", "k-means on the latent codes from epoch 39, volumes per cluster",
     ["k-means", "latent", "volume"]),
    ("opus-et-analysis", "tune template matching", ["template matching", "tm_auto_tune.py"]),
    ("opus-et-analysis", "gold-standard FSC between the two half maps",
     ["FSC"]),
    ("opus-et-visualize", "place the refined map at every pose inside the tomogram in ChimeraX",
     ["pose", "ChimeraX"]),
    ("opus-et-visualize", "show that the picks land on real density in the raw tomogram",
     ["picks", "raw"]),
    ("opus-et-status", "is my SLURM job still running or did it fail",
     ["SLURM", "fail"]),
    ("opus-et-status", "which tilt series has the worst CTF fit",
     ["tilt series", "CTF"]),
]


@pytest.mark.parametrize("skill,ask,terms", DISCOVERY,
                         ids=[a[:40] for _, a, _ in DISCOVERY])
def test_a_realistic_ask_finds_its_skill(skill, ask, terms):
    d = _description(skill).lower()
    missing = [t for t in terms if t.lower() not in d]
    assert not missing, f"{skill} description lacks {missing} for: {ask!r}"


def test_conductor_knows_the_dashboard_exists():
    """The README says the conductor can launch the dashboard alongside a run.
    The conductor's own instructions must actually say so."""
    _, body = _frontmatter("opus-et-conductor")
    assert "opus-et-status" in body


@pytest.mark.parametrize("skill", SKILLS)
def test_no_session_narrative_in_skill_body(skill):
    """A skill is a reference for the next user, not a log of how it was
    built. Changelogs and 'this session' notes belong in git history."""
    _, body = _frontmatter(skill)
    assert not re.search(r"^## Status\s*$", body, re.M), f"{skill}: '## Status' section"
    assert "this session" not in body.lower(), f"{skill}: 'this session'"


def test_status_skill_does_not_argue_from_one_dataset():
    """Numbers from the run it was developed against ('all fourteen running
    jobs', 'this run used 600, 800, 5000') were true that day and explain
    nothing to the next user. The reasoning must stand without them."""
    _, body = _frontmatter("opus-et-status")
    for marker in ("fourteen", "58 finished", "600, 800, 5000", "9305",
                   "120 of them", "built against", "in this run"):
        assert marker not in body, f"opus-et-status: {marker!r}"


# 500 words is the rubric's target for a general skill; these are
# technology-specific and reference-heavy, so the pack's ceiling is 1200 --
# an overview plus a quick reference, with anything heavier in references/.
SKILL_BODY_CEILING = 1200


@pytest.mark.parametrize("skill", SKILLS)
def test_skill_body_fits_the_ceiling(skill):
    _, body = _frontmatter(skill)
    words = len(body.split())
    assert words <= SKILL_BODY_CEILING, f"{skill}: {words} words"


@pytest.mark.parametrize("skill", SKILLS)
def test_references_named_by_the_skill_exist(skill):
    _, body = _frontmatter(skill)
    # A bare `references/x.md` belongs to this skill; `opus-et-warp/references/x.md`
    # names another skill's file and is checked there. Cross-skill pointers are
    # the ones that rot, so they are validated rather than skipped.
    for owner, ref in set(re.findall(
            r"(opus-et-[a-z]+/)?(references/[A-Za-z0-9_.-]+\.md)", body)):
        root = ROOT / owner.rstrip("/") if owner else ROOT / skill
        assert (root / ref).exists(), f"{skill}: {owner}{ref} does not exist"


# pipeline.conf / species.conf is a convention four skills depend on. It gets
# one home; everything that restates it points there, so the restatements
# cannot drift from the definition.
CONF_HOME = "opus-et-warp/references/configuration.md"
CONF_RESTATERS = {
    "opus-et-warp/SKILL.md": "references/configuration.md",
    "opus-et-warp/references/scripts.md": "references/configuration.md",
    "opus-et-status/SKILL.md": CONF_HOME,
    "opus-et-conductor/references/gate_protocols.md": CONF_HOME,
}


def test_conf_convention_has_one_home():
    home = ROOT / CONF_HOME
    assert home.exists(), f"{CONF_HOME} missing"
    text = home.read_text()
    # the facts a reader needs, all in the one file
    for fact in ('SKILL_DIR="$(pwd)"', "SPECIES_CONF=", 'SCRIPT_DIR="${SKILL_DIR:-',
                 "pipeline.example.conf", "species.example.conf"):
        assert fact in text, f"{CONF_HOME} lacks {fact!r}"


@pytest.mark.parametrize("path,pointer", CONF_RESTATERS.items(),
                         ids=list(CONF_RESTATERS))
def test_every_restatement_points_at_the_home(path, pointer):
    text = (ROOT / path).read_text()
    assert "pipeline.conf" in text and "species.conf" in text, "probe is stale"
    assert pointer in text, f"{path} restates the conf split without citing {pointer}"


@pytest.mark.parametrize("skill", SKILLS)
def test_frontmatter_name_matches_directory(skill):
    fm, _ = _frontmatter(skill)
    m = re.search(r"^name:\s*(\S+)\s*$", fm, re.M)
    assert m, f"{skill}: no name in frontmatter"
    assert m.group(1) == skill, f"{skill}: frontmatter name {m.group(1)!r} != {skill!r}"


@pytest.mark.parametrize("skill", SKILLS)
def test_no_duplicated_generic_agent_rules_in_skill_body(skill):
    _, body = _frontmatter(skill)
    assert "## Agent Rules" not in body, (
        f"{skill}: generic Agent Rules belong in root AGENTS.md, not duplicated in SKILL.md"
    )


def test_antigravity_discovery_and_rules_wired():
    agents_md = ROOT / "AGENTS.md"
    assert agents_md.is_file(), "root AGENTS.md missing"
    rules_text = agents_md.read_text()
    assert not rules_text.startswith("---\n"), "standalone AGENTS.md must not have YAML frontmatter"
    assert "Verify before asserting" in rules_text

    # Single unified Antigravity plugin bundle (no duplicate root skills.json / hooks.json)
    assert not (ROOT / ".agents" / "skills.json").exists(), "duplicate .agents/skills.json"
    assert not (ROOT / ".agents" / "hooks.json").exists(), "duplicate .agents/hooks.json"

    plugin_dir = ROOT / ".agents" / "plugins" / "opus-et"
    manifest = json.loads((plugin_dir / "plugin.json").read_text())
    assert manifest.get("name") == "opus-et"
    assert manifest.get("description")

    plugin_rules = plugin_dir / "rules" / "AGENTS.md"
    assert plugin_rules.is_file()
    assert plugin_rules.resolve() == agents_md.resolve()

    for skill in SKILLS:
        linked = plugin_dir / "skills" / skill
        assert (linked / "SKILL.md").is_file(), f"plugin missing skill {skill}"
        assert linked.resolve() == (ROOT / skill).resolve()

    hooks_cfg = json.loads((plugin_dir / "hooks.json").read_text())
    assert "opus-et-sbatch-guard" in hooks_cfg
    pre_tool = hooks_cfg["opus-et-sbatch-guard"]["PreToolUse"]
    assert any(g.get("matcher") == "run_command" for g in pre_tool)
    assert (plugin_dir / "scripts" / "guard_sbatch.py").is_file()

    mcp_cfg = json.loads((plugin_dir / "mcp_config.json").read_text())
    assert "opus-et" in mcp_cfg.get("mcpServers", {})
    assert "${PLUGIN_ROOT}/scripts/mcp_server.py" in mcp_cfg["mcpServers"]["opus-et"]["args"]
    assert (plugin_dir / "scripts" / "mcp_server.py").is_file()


@pytest.mark.parametrize("skill,document,pattern", [
    ("opus-et-visualize", "SKILL.md", "*.py"),
    ("opus-et-analysis", "SKILL.md", "*.py"),
    ("opus-et-warp", "references/scripts.md", "*.slurm"),
    ("opus-et-warp", "SKILL.md", "*.slurm"),
])
def test_script_discovery(skill, document, pattern):
    directory = ROOT / skill
    text = (directory / document).read_text()
    missing = sorted(p.name for p in (directory / "scripts").glob(pattern) if p.name not in text)
    assert not missing, f"{skill}/{document} does not list scripts: {missing}"


def test_shared_rules_ship_with_copied_skills(tmp_path):
    import shutil

    for skill in SKILLS:
        shutil.copytree(ROOT / skill, tmp_path / skill)
    for skill in SKILLS:
        body = (tmp_path / skill / "SKILL.md").read_text()
        links = re.findall(r"\[AGENTS\.md\]\(([^)]+)\)", body)
        assert links, f"{skill} must point to the shared rules"
        for link in links:
            assert (tmp_path / skill / link).read_bytes() == (ROOT / "AGENTS.md").read_bytes()
