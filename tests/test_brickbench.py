from __future__ import annotations

import ast
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

from legocad import brickbench, generation as generation_mod
from legocad.brief import Brief
from legocad.generation import GenerationConfig, generate_set

IDENTITY = (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0)


def _line(
    part: str = "3001",
    color: int = 4,
    pos: tuple[float, float, float] = (0.0, 0.0, 0.0),
    rot: tuple[float, ...] = IDENTITY,
) -> str:
    values = " ".join(str(value) for value in (*pos, *rot))
    return f"1 {color} {values} {part}.dat"


def _placement() -> brickbench.Placement:
    return brickbench.Placement("3001", 4, (0.0, -24.0, 0.0), IDENTITY)


def _fake_brickagent(
    monkeypatch: pytest.MonkeyPatch,
    aliases: dict[str, str] | None = None,
    *,
    alter_write: bool = False,
) -> Any:
    aliases = aliases or {}
    instances = []

    class FakePose:
        def __init__(self, *, rot, t):
            self.rot = rot
            self.t = t

    class FakeAssembly:
        def __init__(self, name):
            self.name = name
            self.children = []
            instances.append(self)

        def add(self, part_id, *, pose, color):
            self.children.append(SimpleNamespace(part_id=part_id, pose=pose, color=color))

        def write(self, path):
            lines = ["0 FILE main.ldr", f"0 {self.name}", "0 Name: main.ldr"]
            for child in self.children:
                pos = child.pose.t
                if alter_write:
                    pos = (pos[0] + 1.0, pos[1], pos[2])
                values = " ".join(str(value) for value in (*pos, *child.pose.rot))
                lines.append(f"1 {child.color} {values} {child.part_id}.dat")
            Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8")

    def resolve(part_id):
        if part_id == "missing":
            raise KeyError("pièce inconnue")
        return aliases.get(part_id, part_id)

    fake = SimpleNamespace(
        Assembly=FakeAssembly,
        Pose=FakePose,
        resolve=resolve,
        parts=lambda model: tuple(model.children),
        __version__="test",
        instances=instances,
    )
    monkeypatch.setattr(brickbench, "_brickagent_module", lambda: fake)
    return fake


def _fake_alias_metadata(monkeypatch: pytest.MonkeyPatch, matrix: Any) -> None:
    data = ModuleType("bricknet.data")
    data.load_aliases = lambda: {"3023": ("3023b", matrix)}  # type: ignore[attr-defined]
    package = ModuleType("bricknet")
    package.data = data  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "bricknet", package)
    monkeypatch.setitem(sys.modules, "bricknet.data", data)


def _fake_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "BrickAgent"
    (repo / "scripts").mkdir(parents=True)
    (repo / "benchmark" / "model").mkdir(parents=True)
    (repo / "scripts" / "verify.py").write_text("# oracle factice\n", encoding="utf-8")
    rows = [
        {"id": "model-001", "prompt": "une brique", "questions": [{"key": "q1"}]},
        {"id": "model-002", "prompt": "un robot", "questions": []},
    ]
    (repo / "benchmark" / "model" / "tasks.json").write_text(
        json.dumps(rows), encoding="utf-8"
    )
    return repo


def _verify_workspace(tmp_path: Path) -> tuple[Path, brickbench.BenchmarkConfig]:
    repo = _fake_repo(tmp_path)
    workspace = tmp_path / "verify-workspace"
    workspace.mkdir()
    build_bytes = brickbench.build_python([_placement()], "model-001").encode()
    mpd_bytes = b"0 FILE main.ldr\n0 model-001\n0 Name: main.ldr\n"
    (workspace / "build.py").write_bytes(build_bytes)
    (workspace / "model.mpd").write_bytes(mpd_bytes)
    conversion = {
        "status": "ok",
        "parts": 1,
        "mpd_placements_verified": True,
        "build_sha256": hashlib.sha256(build_bytes).hexdigest(),
        "mpd_sha256": hashlib.sha256(mpd_bytes).hexdigest(),
    }
    (workspace / "conversion.json").write_text(json.dumps(conversion), encoding="utf-8")
    config = brickbench.BenchmarkConfig(
        repo=repo,
        output=tmp_path / "unused",
        expected_commit=None,
        expected_tasks_sha256=None,
    )
    return workspace, config


def _valid_report(workspace: Path, **updates: Any) -> dict[str, Any]:
    conversion = json.loads((workspace / "conversion.json").read_text())
    report = {
        "split": "model",
        "collision": {"tau_ldu": 1.0},
        "build_sha256": conversion["build_sha256"],
        "mpd_sha256": conversion["mpd_sha256"],
        "valid": True,
        "parts": 1,
        "distinct_parts": 1,
        "connected_components": 1,
        "mpd_geometry_reproduced": True,
        "mpd_reproduced_byte_for_byte": True,
        "full_default_check": "passed",
        "errors": [],
        "seconds": 0.01,
    }
    report.update(updates)
    return report


def test_read_ldraw_preserves_native_poses_and_signed_values(tmp_path):
    rotation = (0.0, 0.0, 1.0, 0.0, 1.0, 0.0, -1.0, 0.0, 0.0)
    source = tmp_path / "model.ldr"
    source.write_text(
        "0 Name: test.ldr\n0 STEP\n" + _line(pos=(30.0, -36.0, 10.0), rot=rotation) + "\n",
        encoding="utf-8",
    )

    placements = brickbench.read_ldraw(source)

    assert placements == [
        brickbench.Placement("3001", 4, (30.0, -36.0, 10.0), rotation)
    ]


@pytest.mark.parametrize("content", [
    "",
    "0 Name: vide.ldr\n",
    "0 FILE modèle.ldr\n" + _line(),
    "2 4 0 0 0 1 0 0 0 1 0 0 0 1 3001.dat",
    "1 4 0 0 0",
    _line(color=-1),
    _line(color=0x1000000),
    _line(pos=(float("nan"), 0.0, 0.0)),
    _line(pos=(float("inf"), 0.0, 0.0)),
    _line(rot=(2.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0)),
    _line(rot=(-1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0)),
    _line(part="../3001"),
    _line().replace("3001.dat", "3001.ldr"),
    _line().replace(" 0.0 ", " abc ", 1),
])
def test_read_ldraw_rejects_lossy_or_invalid_input(tmp_path, content):
    source = tmp_path / "invalid.ldr"
    source.write_text(content, encoding="utf-8")
    with pytest.raises(brickbench.ConversionError):
        brickbench.read_ldraw(source)


def test_read_ldraw_enforces_input_limits(tmp_path, monkeypatch):
    source = tmp_path / "model.ldr"
    source.write_text(_line() + "\n" + _line() + "\n", encoding="utf-8")
    monkeypatch.setattr(brickbench, "MAX_INPUT_PARTS", 1)
    with pytest.raises(brickbench.ConversionError, match="trop de pièces"):
        brickbench.read_ldraw(source)
    monkeypatch.setattr(brickbench, "MAX_INPUT_BYTES", 10)
    with pytest.raises(brickbench.ConversionError, match="trop volumineux"):
        brickbench.read_ldraw(source)


def test_build_python_round_trips_signed_literals_and_validates():
    placement = _placement()
    source = brickbench.build_python([placement], "demo")

    brickbench.validate_build_python(source)

    tree = ast.parse(source)
    assignment = next(node for node in tree.body if isinstance(node, ast.Assign))
    assert ast.literal_eval(assignment.value) == (placement.literal(),)
    assert "from brickagent import Assembly, Pose" in source
    assert "model.add(part_id, pose=Pose(rot=rot, t=pos), color=color)" in source


def test_build_python_gate_rejects_added_code_and_bad_literals():
    source = brickbench.build_python([_placement()], "demo")
    mutants = {
        "import": source.replace(
            "from brickagent import Assembly, Pose", "import os"
        ),
        "import relatif": source.replace(
            "from brickagent import Assembly, Pose",
            "from .brickagent import Assembly, Pose",
        ),
        "nom interdit": source.replace("return model", "return __import__('os')"),
        "méthode interdite": source.replace("model.add(", "model.write("),
        "instruction top-level": source + "\nAssembly('extra')\n",
        "instruction dans build": source.replace(
            "return model", "Pose(rot=rot, t=pos)\n    return model"
        ),
        "double signe": source.replace("(0.0, -24.0, 0.0)", "(0.0, --24.0, 0.0)"),
        "booléen": source.replace("('3001', 4,", "('3001', True,"),
        "entier géant": source.replace(
            "('3001', 4, (0.0,", f"('3001', 4, ({'9' * 1000},", 1
        ),
        "réflexion": source.replace(
            "(1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0)",
            "(-1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0)",
        ),
    }
    for name, mutant in mutants.items():
        with pytest.raises(brickbench.ConversionError) as caught:
            brickbench.validate_build_python(mutant)
        assert str(caught.value), name


def test_export_workspace_preserves_every_part_and_pose(tmp_path, monkeypatch):
    fake = _fake_brickagent(monkeypatch)
    source = tmp_path / "input.ldr"
    source.write_text(_line() + "\n" + _line(pos=(0.0, -24.0, 0.0)) + "\n", encoding="utf-8")
    workspace = tmp_path / "workspace"

    report = brickbench.export_workspace(source, workspace, "demo")

    assert report["status"] == "ok"
    assert report["parts"] == 2
    assert report["skipped"] == 0
    assert report["aliases"] == []
    assert report["input_sha256"] == hashlib.sha256(source.read_bytes()).hexdigest()
    assert report["mpd_placements_verified"] is True
    assert report["mpd_sha256"] == hashlib.sha256(
        (workspace / "model.mpd").read_bytes()
    ).hexdigest()
    assert len(fake.instances[0].children) == 2
    assert fake.instances[0].children[1].pose.t == (0.0, -24.0, 0.0)
    assert fake.instances[0].children[1].pose.rot == IDENTITY
    brickbench.validate_build_python((workspace / "build.py").read_text(encoding="utf-8"))
    assert (workspace / "model.mpd").is_file()
    assert json.loads((workspace / "conversion.json").read_text())["parts"] == 2
    with pytest.raises(brickbench.ConversionError, match="workspace non vide"):
        brickbench.export_workspace(source, workspace, "demo")


def test_export_rejects_mpd_that_altered_a_pose(tmp_path, monkeypatch):
    _fake_brickagent(monkeypatch, alter_write=True)
    source = tmp_path / "input.ldr"
    source.write_text(_line(), encoding="utf-8")
    workspace = tmp_path / "workspace"

    with pytest.raises(brickbench.ConversionError, match="model.mpd: pièce 0 modifiée"):
        brickbench.export_workspace(source, workspace, "demo")

    assert (workspace / "model.mpd").is_file()
    assert not (workspace / "build.py").exists()
    assert not (workspace / "conversion.json").exists()


def test_export_rejects_any_preexisting_workspace_content(tmp_path, monkeypatch):
    def forbidden_import():
        raise AssertionError("BrickAgent ne doit pas être importé avant le refus")

    monkeypatch.setattr(brickbench, "_brickagent_module", forbidden_import)
    source = tmp_path / "input.ldr"
    source.write_text(_line(), encoding="utf-8")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "brickagent.py").write_text("raise AssertionError('shadow import')\n")

    with pytest.raises(brickbench.ConversionError, match="workspace non vide"):
        brickbench.export_workspace(source, workspace, "demo")

    assert (workspace / "brickagent.py").is_file()
    assert not (workspace / "build.py").exists()
    assert not (workspace / "model.mpd").exists()

    workspace_file = tmp_path / "workspace-file"
    workspace_file.write_text("conserver", encoding="utf-8")
    with pytest.raises(brickbench.ConversionError, match="workspace non vide"):
        brickbench.export_workspace(source, workspace_file, "demo")
    assert workspace_file.read_text(encoding="utf-8") == "conserver"


def test_export_rejects_unknown_part_without_skipping(tmp_path, monkeypatch):
    _fake_brickagent(monkeypatch)
    source = tmp_path / "input.ldr"
    source.write_text(_line() + "\n" + _line(part="missing") + "\n", encoding="utf-8")
    with pytest.raises(brickbench.ConversionError, match="missing"):
        brickbench.export_workspace(source, tmp_path / "workspace", "demo")
    assert not (tmp_path / "workspace" / "model.mpd").exists()


def test_approved_alias_is_explicit_and_identity_only(tmp_path, monkeypatch):
    identity4 = tuple(
        tuple(1.0 if row == column else 0.0 for column in range(4))
        for row in range(4)
    )
    _fake_alias_metadata(monkeypatch, identity4)
    fake = _fake_brickagent(monkeypatch, {"3023": "3023b"})
    source = tmp_path / "input.ldr"
    source.write_text(_line(part="3023", pos=(1.0, 2.0, 3.0)), encoding="utf-8")

    with pytest.raises(brickbench.ConversionError, match="sans allow_aliases"):
        brickbench.export_workspace(source, tmp_path / "strict", "demo")
    report = brickbench.export_workspace(
        source, tmp_path / "approved", "demo", allow_aliases=True
    )

    assert report["aliases"] == [
        {"source": "3023", "resolved": "3023b", "transform": "identity"}
    ]
    child = fake.instances[-1].children[0]
    assert child.part_id == "3023b"
    assert child.pose.t == (1.0, 2.0, 3.0)
    assert child.pose.rot == IDENTITY


def test_alias_outside_catalog_or_with_transform_is_rejected(tmp_path, monkeypatch):
    _fake_brickagent(monkeypatch, {"3023": "3023b", "4073": "6141"})
    source = tmp_path / "input.ldr"
    source.write_text(_line(part="4073"), encoding="utf-8")
    with pytest.raises(brickbench.ConversionError, match="non approuvé"):
        brickbench.export_workspace(
            source, tmp_path / "unapproved", "demo", allow_aliases=True
        )

    transformed = [[1.0, 0.0, 0.0, 1.0], [0.0, 1.0, 0.0, 0.0],
                   [0.0, 0.0, 1.0, 0.0], [0.0, 0.0, 0.0, 1.0]]
    _fake_alias_metadata(monkeypatch, transformed)
    source.write_text(_line(part="3023"), encoding="utf-8")
    with pytest.raises(brickbench.ConversionError, match="transformation non identité"):
        brickbench.export_workspace(
            source, tmp_path / "transformed", "demo", allow_aliases=True
        )


def test_approved_aliases_match_the_curated_legoCAD_catalog():
    catalog_path = Path(brickbench.__file__).parent / "data" / "pieces_catalog.json"
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))["parts"]
    moved = {}
    for part_id, row in catalog.items():
        match = re.fullmatch(r"~Moved to ([a-z0-9]+)", str(row.get("desc", "")))
        if match:
            moved[part_id] = match.group(1)
    assert brickbench.APPROVED_PART_ALIASES == moved


def test_load_tasks_validates_ids_prompts_and_question_keys(tmp_path):
    path = tmp_path / "tasks.json"
    path.write_text(json.dumps([
        {"id": "model-001", "prompt": "une brique", "questions": [{"key": "q"}]},
        {"id": "model-002", "prompt": "un arbre", "questions": []},
    ]), encoding="utf-8")
    tasks = brickbench.load_tasks(path)
    assert [(task.identifier, task.question_count) for task in tasks] == [
        ("model-001", 1), ("model-002", 0)
    ]

    invalid_rows = [
        {},
        [],
        [{"id": "bad", "prompt": "x", "questions": []}],
        [{"id": "model-001", "prompt": "", "questions": []}],
        [{"id": "model-001", "prompt": "x", "questions": {}}],
        [{"id": "model-001", "prompt": "x", "questions": [{}]}],
        [{"id": "model-001", "prompt": "x", "questions": [{"key": "q"}, {"key": "q"}]}],
        [
            {"id": "model-001", "prompt": "x", "questions": []},
            {"id": "model-001", "prompt": "y", "questions": []},
        ],
    ]
    for rows in invalid_rows:
        path.write_text(json.dumps(rows), encoding="utf-8")
        with pytest.raises(ValueError):
            brickbench.load_tasks(path)


def test_summarize_separates_generation_conversion_and_validity():
    rows = [
        {"generated": False, "generation_status": "failed", "conversion_status": "skipped",
         "verification_status": "not_run"},
        {"generated": True, "generation_status": "degraded", "conversion_status": "error",
         "verification_status": "not_run"},
        {"generated": True, "generation_status": "ok", "conversion_status": "ok",
         "verification_status": "invalid", "parts": 450},
        {"generated": True, "generation_status": "ok", "conversion_status": "ok",
         "verification_status": "valid", "parts": 100},
        {"generated": True, "generation_status": "ok", "conversion_status": "ok",
         "verification_status": "error", "conversion_parts": 250},
    ]
    summary = brickbench.summarize(rows)
    assert summary["total"] == 5
    assert summary["generated"] == 4
    assert summary["converted"] == 3
    assert summary["conversion_failed"] == 1
    assert summary["verified"] == 2
    assert summary["valid"] == 1
    assert summary["invalid"] == 1
    assert summary["not_evaluated"] == 3
    assert summary["valid_rate"] == 0.2
    assert summary["valid_rate_evaluated"] == 0.5
    assert summary["mean_parts_all_failures_zero"] == 160.0
    assert summary["mean_parts_evaluated"] == 275.0
    assert summary["mean_parts_valid"] == 100.0
    assert summary["vqa"] is None and summary["elo"] is None

    disabled = brickbench.summarize([
        {"generated": True, "conversion_status": "ok", "verification_status": "disabled",
         "conversion_parts": 42}
    ])
    assert disabled["valid_rate"] is None
    assert disabled["not_evaluated"] == 1
    assert disabled["mean_parts_all_failures_zero"] == 42.0
    assert disabled["mean_parts_evaluated"] is None


@pytest.mark.parametrize("kwargs", [
    {"candidates": 0}, {"candidates": 5}, {"candidates": True},
    {"seed": -1}, {"seed": brickbench.MAX_SEED, "candidates": 2},
    {"limit": 0}, {"limit": 101}, {"limit": True},
    {"timeout": 0}, {"timeout": float("nan")}, {"timeout": float("inf")},
    {"allow_aliases": 1}, {"verify": 1}, {"expected_tasks_sha256": "xyz"},
])
def test_benchmark_config_rejects_invalid_values(tmp_path, kwargs):
    with pytest.raises(ValueError):
        brickbench.BenchmarkConfig(repo=tmp_path / "repo", output=tmp_path / "out", **kwargs)


def test_cli_rejects_strict_without_verification(tmp_path):
    with pytest.raises(SystemExit, match="incompatible"):
        brickbench.main([
            "--repo", str(tmp_path / "repo"),
            "--out", str(tmp_path / "out"),
            "--strict", "--no-verify",
        ])


def test_generate_task_uses_real_cli_and_preserves_degraded_status(tmp_path, monkeypatch):
    home = tmp_path / "home"
    workspace = tmp_path / "workspace"
    home.mkdir()
    workspace.mkdir()
    ldr = home / "models" / "model-001.ldr"
    ldr.parent.mkdir()
    ldr.write_text(_line(), encoding="utf-8")
    payload = {
        "ok": True,
        "status": "degraded",
        "source": {"status": "degraded"},
        "score": {"validity": {"valid": True}},
        "ldr": str(ldr),
    }
    captured = {}

    def fake_run(command, **kwargs):
        captured["command"] = command
        captured.update(kwargs)
        return SimpleNamespace(stdout=json.dumps(payload), stderr="avertissement", returncode=3)

    monkeypatch.setattr(brickbench.subprocess, "run", fake_run)
    monkeypatch.setenv("OPENAI_API_KEY", "secret")
    config = brickbench.BenchmarkConfig(repo=tmp_path / "repo", output=tmp_path / "out")
    task = brickbench.Task("model-001", "une brique", 0)
    row = brickbench._generate_task(task, workspace, home, config)

    assert row["generated"] is True
    assert row["generation_status"] == "degraded"
    assert row["generation_returncode"] == 3
    assert row["generation_error"] is None
    command = captured["command"]
    assert "--no-llm" in command
    assert command[command.index("--max-pieces") + 1] == "400"
    assert "--gate-max-pieces" in command
    assert "--physical-gate" in command
    assert "--physical-gate-allow-aliases" not in command
    assert captured["env"]["LEGOCAD_HOME"] == str(home)
    assert "OPENAI_API_KEY" not in captured["env"]
    assert (workspace / "legocad.ldr").read_text() == _line()
    assert (workspace / "generation.stderr.log").read_text() == "avertissement"


def test_generate_task_no_verify_does_not_enable_physical_gate(tmp_path, monkeypatch):
    home = tmp_path / "home"
    workspace = tmp_path / "workspace"
    home.mkdir()
    workspace.mkdir()
    ldr = home / "models" / "model-001.ldr"
    ldr.parent.mkdir()
    ldr.write_text(_line(), encoding="utf-8")
    payload = {"ok": True, "source": {"status": "ok"}, "ldr": str(ldr)}
    captured = {}

    def fake_run(command, **kwargs):
        captured["command"] = command
        return SimpleNamespace(stdout=json.dumps(payload), stderr="", returncode=0)

    monkeypatch.setattr(brickbench.subprocess, "run", fake_run)
    config = brickbench.BenchmarkConfig(
        repo=tmp_path / "repo", output=tmp_path / "out",
        verify=False, allow_aliases=True,
    )
    row = brickbench._generate_task(
        brickbench.Task("model-001", "une brique", 0), workspace, home, config
    )
    assert row["generated"] is True
    assert "--gate-max-pieces" in captured["command"]
    assert "--physical-gate" not in captured["command"]
    assert "--physical-gate-allow-aliases" not in captured["command"]


def test_generate_task_preserve_la_taxonomie_en_echec(tmp_path, monkeypatch):
    home = tmp_path / "home"
    workspace = tmp_path / "workspace"
    home.mkdir()
    workspace.mkdir()
    prompt = "un robot rouge"
    taxonomy = {
        "taxonomy_schema": 1,
        "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(),
        "brief_category": "robot",
        "design_category": None,
        "design_categories": [],
        "best_id": None,
        "failure_category": "no_template",
        "failure_detail": "aucun gabarit ne correspond à robot",
        "budget_status": "not_measured",
        "pieces_total": None,
        "candidates_truncated": 0,
        "candidates": [{
            "id": "template-0",
            "kind": "template",
            "status": "error",
            "error_category": "no_template",
        }],
    }
    payload = {
        "ok": False,
        "status": "failed",
        "error": "aucun candidat valide",
        "taxonomy": taxonomy,
    }
    monkeypatch.setattr(
        brickbench.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(
            stdout=json.dumps(payload), stderr="", returncode=4
        ),
    )
    config = brickbench.BenchmarkConfig(repo=tmp_path / "repo", output=tmp_path / "out")

    row = brickbench._generate_task(
        brickbench.Task("model-001", prompt, 0), workspace, home, config
    )

    assert row["generated"] is False
    assert row["generation_status"] == "failed"
    assert row["failure_category"] == "no_template"
    assert row["brief_category"] == "robot"
    assert row["prompt_sha256"] == taxonomy["prompt_sha256"]
    assert row["candidate_diagnostics"] == taxonomy["candidates"]
    assert json.loads((workspace / "generation.json").read_text())["taxonomy"] == taxonomy
    summary = brickbench.summarize([{
        **row,
        "conversion_status": "skipped",
        "verification_status": "not_run",
    }])
    assert summary["failure_categories"] == {"no_template": 1}
    assert summary["categories"]["robot"]["failures"] == {"no_template": 1}

    taxonomy["prompt_sha256"] = "0" * 64
    mismatched = brickbench._generate_task(
        brickbench.Task("model-001", prompt, 0), workspace, home, config
    )
    assert mismatched["generated"] is False
    assert mismatched["failure_category"] == "taxonomy_error"
    assert mismatched["prompt_sha256"] == hashlib.sha256(prompt.encode()).hexdigest()
    assert "incohérent" in mismatched["generation_error"]


def test_generate_task_rejects_ldr_outside_isolated_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    workspace = tmp_path / "workspace"
    home.mkdir()
    workspace.mkdir()
    outside = tmp_path / "outside.ldr"
    outside.write_text(_line(), encoding="utf-8")
    payload = {"ok": True, "source": {"status": "ok"}, "ldr": str(outside)}
    monkeypatch.setattr(
        brickbench.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(
            stdout=json.dumps(payload), stderr="", returncode=0
        ),
    )
    config = brickbench.BenchmarkConfig(repo=tmp_path / "repo", output=tmp_path / "out")
    row = brickbench._generate_task(
        brickbench.Task("model-001", "une brique", 0), workspace, home, config
    )
    assert row["generated"] is False
    assert "hors du répertoire" in row["generation_error"]


def test_verify_task_timeout_is_an_error_status(tmp_path, monkeypatch):
    workspace, config = _verify_workspace(tmp_path)

    def fake_timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired("verify.py", 120)

    monkeypatch.setattr(brickbench.subprocess, "run", fake_timeout)
    row = brickbench._verify_task(workspace, config)
    assert row["verification_status"] == "timeout"
    assert row["verification_returncode"] is None
    assert "120" in row["verification_error"]


def test_verify_task_requires_a_readable_coherent_report(tmp_path, monkeypatch):
    workspace, config = _verify_workspace(tmp_path)
    monkeypatch.setattr(
        brickbench.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(stdout="out", stderr="err", returncode=1),
    )
    missing = brickbench._verify_task(workspace, config)
    assert missing["verification_status"] == "error"
    assert "verification.json absent" in missing["verification_error"]

    report = workspace / "verification.json"
    report.write_text("{invalide", encoding="utf-8")
    with pytest.raises(brickbench.ConversionError, match="verification.json invalide"):
        brickbench._verify_task(workspace, config)

    report.write_text(json.dumps(_valid_report(workspace)), encoding="utf-8")
    incoherent = brickbench._verify_task(workspace, config)
    assert incoherent["verification_status"] == "error"
    assert incoherent["brickbench_valid"] is None
    assert "code de sortie incohérent" in incoherent["verification_error"]
    assert (workspace / "verify.stdout.log").read_text() == "out"
    assert (workspace / "verify.stderr.log").read_text() == "err"


def test_verify_task_detects_conversion_modified_by_oracle(tmp_path, monkeypatch):
    workspace, config = _verify_workspace(tmp_path)

    def alter_conversion(*args, **kwargs):
        path = workspace / "conversion.json"
        data = json.loads(path.read_text())
        data["parts"] = 2
        path.write_text(json.dumps(data))
        return SimpleNamespace(stdout="", stderr="", returncode=0)

    monkeypatch.setattr(brickbench.subprocess, "run", alter_conversion)
    with pytest.raises(brickbench.ConversionError, match="conversion.json modifié"):
        brickbench._verify_task(workspace, config)


@pytest.mark.parametrize("updates", [
    {"parts": "abc"},
    {"parts": 2},
    {"distinct_parts": 0},
    {"connected_components": 0},
    {"connected_components": 2},
    {"valid": "yes"},
    {"build_sha256": "0" * 64},
    {"mpd_geometry_reproduced": False},
    {"mpd_reproduced_byte_for_byte": False},
    {"collision": {"tau_ldu": True}},
    {"errors": ["erreur"]},
])
def test_verify_task_rejects_invalid_report_schema(tmp_path, monkeypatch, updates):
    workspace, config = _verify_workspace(tmp_path)
    (workspace / "verification.json").write_text(
        json.dumps(_valid_report(workspace, **updates)), encoding="utf-8"
    )
    monkeypatch.setattr(
        brickbench.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(stdout="", stderr="", returncode=0),
    )
    with pytest.raises(brickbench.ConversionError, match="verification.json"):
        brickbench._verify_task(workspace, config)


def test_verification_rejects_valid_over_budget_but_preserves_invalid_over_budget(tmp_path):
    workspace, _config = _verify_workspace(tmp_path)
    conversion = json.loads((workspace / "conversion.json").read_text())
    hashes = (conversion["build_sha256"], conversion["mpd_sha256"])
    valid_over = _valid_report(workspace, parts=401)
    with pytest.raises(brickbench.ConversionError, match="au-delà"):
        brickbench._validate_verification_report(valid_over, 401, *hashes)

    invalid_over = _valid_report(
        workspace,
        valid=False,
        parts=428,
        errors=["428 parts outside model limits"],
    )
    valid, row = brickbench._validate_verification_report(invalid_over, 428, *hashes)
    assert valid is False and row["parts"] == 428


@pytest.mark.parametrize("value", [-1, float("nan"), float("inf"), 1.5, True, "2"])
def test_summarize_rejects_impossible_part_counters(value):
    with pytest.raises(ValueError):
        brickbench.summarize([{
            "generated": True,
            "conversion_status": "ok",
            "verification_status": "disabled",
            "conversion_parts": value,
        }])


def test_summarize_rejects_missing_or_valid_over_budget_counters():
    with pytest.raises(ValueError, match="absent"):
        brickbench.summarize([{
            "generated": True,
            "conversion_status": "ok",
            "verification_status": "disabled",
        }])
    with pytest.raises(ValueError, match="MODEL_MAX_PIECES"):
        brickbench.summarize([{
            "generated": True,
            "conversion_status": "ok",
            "verification_status": "valid",
            "parts": 401,
        }])


@pytest.mark.parametrize(("os_name", "has_preexec"), [("posix", True), ("nt", False)])
def test_verify_task_limits_preexec_to_posix(tmp_path, monkeypatch, os_name, has_preexec):
    workspace, config = _verify_workspace(tmp_path)
    captured = {}

    def fake_run(command, **kwargs):
        captured.update(kwargs)
        (workspace / "verification.json").write_text(
            json.dumps(_valid_report(workspace)), encoding="utf-8"
        )
        return SimpleNamespace(stdout="", stderr="", returncode=0)

    monkeypatch.setattr(brickbench, "os", SimpleNamespace(name=os_name))
    monkeypatch.setattr(brickbench.subprocess, "run", fake_run)
    row = brickbench._verify_task(workspace, config)
    assert row["verification_status"] == "valid"
    assert ("preexec_fn" in captured) is has_preexec


def test_run_benchmark_orchestrates_and_writes_results(tmp_path, monkeypatch):
    repo = _fake_repo(tmp_path)
    output = tmp_path / "results"
    verified = []

    def fake_generate(task, workspace, home, config):
        if task.identifier == "model-002":
            return {"generated": False, "generation_status": "failed",
                    "generation_error": "pas de gabarit"}
        (workspace / "legocad.ldr").write_text(_line(), encoding="utf-8")
        return {"generated": True, "generation_status": "degraded", "generation_returncode": 3}

    def fake_export(source, workspace, name, *, allow_aliases=False):
        assert source.is_file()
        assert workspace.name == "workspace"
        assert workspace.parent == source.parent
        assert not workspace.exists()
        workspace.mkdir()
        return {"parts": 2, "aliases": []}

    def fake_verify(workspace, config):
        assert workspace.name == "workspace"
        verified.append(workspace.parent.name)
        return {"verification_status": "valid", "brickbench_valid": True, "parts": 2}

    monkeypatch.setattr(brickbench, "_generate_task", fake_generate)
    monkeypatch.setattr(brickbench, "export_workspace", fake_export)
    monkeypatch.setattr(brickbench, "_verify_task", fake_verify)
    config = brickbench.BenchmarkConfig(
        repo=repo,
        output=output,
        expected_commit=None,
        expected_tasks_sha256=None,
    )
    result = brickbench.run_benchmark(config)

    assert verified == ["model-001"]
    assert result["manifest"]["complete"] is True
    assert result["manifest"]["schema_version"] == 3
    assert result["manifest"]["metric_schema"] == "brickbench-model-valid-v2"
    assert result["manifest"]["taxonomy_schema"] == 1
    assert result["manifest"]["artifact_layout"] == "tasks/model-NNN/workspace"
    package_root = Path(brickbench.__file__).resolve().parent
    expected_sources = {
        path.relative_to(package_root).as_posix()
        for path in package_root.rglob("*")
        if path.is_file()
        and path.suffix in {".py", ".json"}
        and "__pycache__" not in path.parts
    }
    assert set(brickbench.LEGOCAD_SOURCE_FILES) == expected_sources
    assert set(result["manifest"]["legocad_sources_sha256"]) == expected_sources
    assert {
        "quality.py", "stability.py", "studs.py", "slopes.py",
        "build_order.py", "scene.py", "paths.py", "security.py", "shapes.py",
    } <= expected_sources
    assert result["manifest"]["legocad_sources_sha256"]["brickbench.py"] == hashlib.sha256(
        Path(brickbench.__file__).read_bytes()
    ).hexdigest()
    assert result["manifest"]["legocad_sources_sha256"]["shapes.py"] == hashlib.sha256(
        Path(brickbench.__file__).with_name("shapes.py").read_bytes()
    ).hexdigest()
    assert result["results"][0]["workspace_path"] == "tasks/model-001/workspace"
    assert result["summary"]["total"] == 2
    assert result["summary"]["generated"] == 1
    assert result["summary"]["valid"] == 1
    assert result["summary"]["valid_rate"] == 0.5
    assert result["summary"]["not_evaluated"] == 1
    saved = json.loads((output / "results.json").read_text(encoding="utf-8"))
    assert saved["results"][1]["conversion_status"] == "skipped"
    assert saved["manifest"]["verify_sha256"] == hashlib.sha256(
        (repo / "scripts" / "verify.py").read_bytes()
    ).hexdigest()
    assert (output / "manifest.json").is_file()


def test_run_benchmark_isolates_conversion_and_verification_errors(tmp_path, monkeypatch):
    repo = _fake_repo(tmp_path)

    def fake_generate(task, workspace, home, config):
        (workspace / "legocad.ldr").write_text(_line(), encoding="utf-8")
        return {"generated": True, "generation_status": "ok"}

    def fake_export(source, workspace, name, *, allow_aliases=False):
        if name == "model-001":
            raise brickbench.ConversionError("conversion cassée")
        workspace.mkdir()
        return {"parts": 2, "aliases": []}

    def fake_verify(workspace, config):
        raise brickbench.ConversionError("verification.json invalide")

    monkeypatch.setattr(brickbench, "_generate_task", fake_generate)
    monkeypatch.setattr(brickbench, "export_workspace", fake_export)
    monkeypatch.setattr(brickbench, "_verify_task", fake_verify)
    output = tmp_path / "results"
    result = brickbench.run_benchmark(brickbench.BenchmarkConfig(
        repo=repo,
        output=output,
        expected_commit=None,
        expected_tasks_sha256=None,
    ))

    first, second = result["results"]
    assert first["conversion_status"] == "error"
    assert first["verification_status"] == "not_run"
    assert "conversion cassée" in first["conversion_error"]
    assert second["conversion_status"] == "ok"
    assert second["verification_status"] == "error"
    assert "verification.json invalide" in second["verification_error"]
    assert result["manifest"]["complete"] is True
    assert result["summary"]["generated"] == 2
    assert result["summary"]["converted"] == 1
    assert result["summary"]["conversion_failed"] == 1
    assert result["summary"]["not_evaluated"] == 2
    assert (output / "results.json").is_file()


def test_run_benchmark_rejects_modified_pinned_tasks(tmp_path):
    repo = _fake_repo(tmp_path)
    output = tmp_path / "results"
    config = brickbench.BenchmarkConfig(
        repo=repo,
        output=output,
        expected_commit=None,
        expected_tasks_sha256="0" * 64,
    )
    with pytest.raises(ValueError, match="tasks.json SHA-256"):
        brickbench.run_benchmark(config)
    assert not output.exists()


def test_run_benchmark_rejects_mismatched_observed_bricknet(tmp_path, monkeypatch):
    repo = _fake_repo(tmp_path)
    (tmp_path / "BrickNet").mkdir()
    monkeypatch.setattr(
        brickbench,
        "_git_commit",
        lambda path: "different" if path.name == "BrickNet" else None,
    )
    config = brickbench.BenchmarkConfig(
        repo=repo,
        output=tmp_path / "results",
        expected_commit=None,
        expected_tasks_sha256=None,
    )
    with pytest.raises(ValueError, match="commit BrickNet"):
        brickbench.run_benchmark(config)
    assert not (tmp_path / "results").exists()


def test_generation_piece_bounds_are_validated_and_conjunctive(monkeypatch):
    for kwargs in (
        {"min_pieces": 0}, {"max_pieces": True}, {"min_pieces": 1.5},
        {"min_pieces": 10, "max_pieces": 9}, {"physical_gate": 1},
        {"physical_gate_allow_aliases": 1}, {"gate_max_pieces": 1},
    ):
        with pytest.raises(ValueError):
            GenerationConfig(**kwargs)

    monkeypatch.setattr(
        Brief,
        "from_prompt",
        classmethod(lambda cls, prompt: Brief(
            prompt=prompt, category="brick", min_pieces=20, max_pieces=80
        )),
    )
    result = generate_set(
        "une brique",
        GenerationConfig(use_llm=False, min_pieces=30, max_pieces=60),
    )
    assert result.brief.min_pieces == 30
    assert result.brief.max_pieces == 60
    assert result.status == "degraded"
    assert result.best is not None
    assert result.best.evaluation["eligible"] is False
    checks = {check["code"]: check["ok"] for check in result.best.evaluation["objective_checks"]}
    assert checks["min_pieces"] is False
    assert checks["max_pieces"] is True
    with pytest.raises(ValueError, match="min_pieces"):
        generate_set(
            "une brique",
            GenerationConfig(use_llm=False, min_pieces=100, max_pieces=120),
        )


def test_generation_max_pieces_makes_candidate_ineligible(monkeypatch):
    monkeypatch.setattr(
        Brief,
        "from_prompt",
        classmethod(lambda cls, prompt: Brief(prompt=prompt, category="brick")),
    )
    result = generate_set(
        "une brique", GenerationConfig(use_llm=False, max_pieces=4)
    )
    assert result.status == "degraded"
    assert result.best is not None
    assert result.best.report["pieces"] == 5
    assert result.best.evaluation["eligible"] is False
    checks = {check["code"]: check["ok"] for check in result.best.evaluation["objective_checks"]}
    assert checks["max_pieces"] is False


def test_generation_hard_max_pieces_blocks_candidate_delivery(monkeypatch):
    monkeypatch.setattr(
        Brief,
        "from_prompt",
        classmethod(lambda cls, prompt: Brief(prompt=prompt, category="brick")),
    )
    # Isole le gate de sélection de l'optimiseur, testé séparément : même si
    # aucune variante n'est proposée, un candidat au-delà du budget est bloqué.
    monkeypatch.setattr(
        generation_mod, "_budget_search_candidates", lambda *args: []
    )
    result = generate_set(
        "une brique",
        GenerationConfig(use_llm=False, max_pieces=4, gate_max_pieces=True),
    )
    assert result.status == "failed"
    assert result.best is None
    assert "gate dur max_pieces=4" in result.selection_reason


@pytest.mark.skipif(
    os.environ.get("LEGOCAD_BRICKBENCH_INTEGRATION") != "1",
    reason="intégration BrickAgent optique : définir LEGOCAD_BRICKBENCH_INTEGRATION=1",
)
def test_real_brickagent_roundtrip_and_verify(tmp_path):
    repo = Path(os.environ.get("LEGOCAD_BRICKAGENT_REPO", ""))
    if not repo.is_dir():
        pytest.skip("LEGOCAD_BRICKAGENT_REPO doit désigner le clone BrickAgent")
    pytest.importorskip("brickagent")
    source = tmp_path / "input.ldr"
    source.write_text(
        _line(pos=(30.0, -12.0, 10.0)) + "\n"
        + _line(pos=(30.0, -36.0, 10.0)) + "\n",
        encoding="utf-8",
    )
    workspace = tmp_path / "workspace"
    report = brickbench.export_workspace(source, workspace, "model-001")
    config = brickbench.BenchmarkConfig(
        repo=repo,
        output=tmp_path / "unused",
        expected_commit=None,
        expected_tasks_sha256=None,
    )

    row = brickbench._verify_task(workspace, config)

    assert report["parts"] == 2
    assert row["verification_status"] == "valid", row
    assert row["connected_components"] == 1
    assert row["mpd_geometry_reproduced"] is True


@pytest.mark.skipif(
    os.environ.get("LEGOCAD_BRICKBENCH_INTEGRATION") != "1",
    reason="intégration BrickAgent optique : définir LEGOCAD_BRICKBENCH_INTEGRATION=1",
)
def test_real_brickagent_mixed_height_compiler_roundtrip(tmp_path):
    repo = Path(os.environ.get("LEGOCAD_BRICKAGENT_REPO", ""))
    if not repo.is_dir():
        pytest.skip("LEGOCAD_BRICKAGENT_REPO doit désigner le clone BrickAgent")
    pytest.importorskip("brickagent")
    from legocad.ldraw_model import LDrawModel

    model = LDrawModel("mixed-height")
    model.place("3005", 0, 0, 0)
    model.place("3024", 0, 0, 3)
    model.place("3005", 0, 0, 4)
    source = tmp_path / "mixed.ldr"
    model.save(source)
    workspace = tmp_path / "workspace"
    report = brickbench.export_workspace(source, workspace, "model-001")
    config = brickbench.BenchmarkConfig(
        repo=repo,
        output=tmp_path / "unused",
        expected_commit=None,
        expected_tasks_sha256=None,
    )

    row = brickbench._verify_task(workspace, config)

    assert report["parts"] == 3
    assert row["verification_status"] == "valid", row
    assert row["connected_components"] == 1
    assert row["mpd_geometry_reproduced"] is True
    assert row["mpd_reproduced_byte_for_byte"] is True
    verification = json.loads((workspace / "verification.json").read_text())
    assert verification["build_sha256"] == report["build_sha256"]
