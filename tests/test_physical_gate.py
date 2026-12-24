from __future__ import annotations

from types import SimpleNamespace

import pytest

from legocad import brickbench, physical_gate


def _line(part: str = "3005", pos: tuple[float, float, float] = (10, -24, 10)) -> str:
    values = " ".join(f"{value:g}" for value in pos)
    return f"1 4 {values} 1 0 0 0 1 0 0 0 1 {part}.dat"


def _fake_brickagent(*, collisions: int = 0, components: int = 1, check_error: str | None = None):
    instances = []

    class Pose:
        def __init__(self, *, rot, t):
            self.rot = rot
            self.t = t

    class Assembly:
        def __init__(self, name):
            self.name = name
            self.items = []
            instances.append(self)

        def add(self, part_id, *, pose, color):
            self.items.append(SimpleNamespace(part_id=part_id, pose=pose, color=color))

    def check(model):
        if check_error is not None:
            raise ValueError(check_error)
        return tuple(model.items)

    fake = SimpleNamespace(
        Assembly=Assembly,
        Pose=Pose,
        resolve=lambda part_id: part_id,
        parts=lambda model: tuple(model.items),
        clashes=lambda model: tuple(range(collisions)),
        connections=lambda model: SimpleNamespace(components=tuple(range(components))),
        check=check,
        instances=instances,
    )
    return fake


def test_budget_counts_final_type1_lines_without_physical_oracle(tmp_path, monkeypatch):
    path = tmp_path / "final.ldr"
    path.write_text("0 Name: final.ldr\n" + _line() + "\n" + _line("3024") + "\n")
    monkeypatch.setattr(
        physical_gate, "_dependencies",
        lambda: (_ for _ in ()).throw(AssertionError("oracle physique non demandé")),
    )

    valid = physical_gate.assess_ldr(path, max_pieces=2)
    assert valid["status"] == "valid" and valid["ok"] is True
    assert valid["measured"] is True and valid["physical_measured"] is False
    assert valid["parts"] == 2 and valid["collisions"] is None

    invalid = physical_gate.assess_ldr(path, max_pieces=1)
    assert invalid["status"] == "invalid" and invalid["ok"] is False
    assert invalid["measured"] is True and invalid["parts"] == 2


def test_no_requested_measurement_is_explicit(tmp_path):
    path = tmp_path / "final.ldr"
    path.write_text(_line() + "\n")
    report = physical_gate.assess_ldr(path)
    assert report["status"] == "not_measured"
    assert report["measured"] is False and report["ok"] is False
    assert report["parts"] == 1 and report["connected_components"] is None


def test_physical_gate_reads_the_actual_final_file(tmp_path, monkeypatch):
    path = tmp_path / "final.ldr"
    path.write_text(_line(pos=(10, -24, 10)) + "\n" + _line("3024", (30, -32, 50)) + "\n")
    fake = _fake_brickagent()
    monkeypatch.setattr(physical_gate, "_dependencies", lambda: (brickbench, fake))

    report = physical_gate.assess_ldr(path, max_pieces=2, physical=True)

    assert report["status"] == "valid" and report["measured"] is True
    assert report["physical_measured"] is True
    assert report["collisions"] == 0 and report["connected_components"] == 1
    assert fake.instances[0].items[1].pose.t == (30.0, -32.0, 50.0)


def test_physical_failure_keeps_real_measurements(tmp_path, monkeypatch):
    path = tmp_path / "final.ldr"
    path.write_text(_line() + "\n")
    fake = _fake_brickagent(collisions=1, components=2, check_error="collision")
    monkeypatch.setattr(physical_gate, "_dependencies", lambda: (brickbench, fake))

    report = physical_gate.assess_ldr(path, physical=True, max_components=1)

    assert report["status"] == "invalid" and report["measured"] is True
    assert report["collisions"] == 1 and report["connected_components"] == 2
    assert any("collision" in error for error in report["errors"])


def test_multiple_components_can_be_an_explicit_scene(tmp_path, monkeypatch):
    path = tmp_path / "scene.ldr"
    path.write_text(_line() + "\n" + _line(pos=(100, -24, 100)) + "\n")
    fake = _fake_brickagent(components=2)
    monkeypatch.setattr(physical_gate, "_dependencies", lambda: (brickbench, fake))
    report = physical_gate.assess_ldr(path, physical=True, max_components=2)
    assert report["status"] == "valid" and report["connected_components"] == 2


def test_dependency_failure_is_error_not_a_false_zero(tmp_path, monkeypatch):
    path = tmp_path / "final.ldr"
    path.write_text(_line() + "\n")

    def missing():
        raise ImportError("BrickAgent absent")

    monkeypatch.setattr(physical_gate, "_dependencies", missing)
    report = physical_gate.assess_ldr(path, physical=True)
    assert report["status"] == "error" and report["ok"] is False
    assert report["measured"] is False and report["physical_measured"] is False
    assert report["parts"] == 1
    assert report["collisions"] is None and report["connected_components"] is None


def test_over_adapter_limit_never_invents_physical_measurements(tmp_path, monkeypatch):
    path = tmp_path / "large.ldr"
    path.write_text("".join(_line() + "\n" for _ in range(1001)))
    monkeypatch.setattr(
        physical_gate, "_dependencies",
        lambda: (_ for _ in ()).throw(AssertionError("oracle ne doit pas être appelé")),
    )
    report = physical_gate.assess_ldr(path, max_pieces=400, physical=True)
    assert report["status"] == "invalid" and report["parts"] == 1001
    assert report["measured"] is False and report["physical_measured"] is False
    assert report["collisions"] is None and report["connected_components"] is None


def test_unreadable_file_has_no_part_count(tmp_path):
    report = physical_gate.assess_ldr(tmp_path / "missing.ldr", max_pieces=400)
    assert report["status"] == "error"
    assert report["parts"] is None and report["parts_measured"] is False
    assert report["measured"] is False


@pytest.mark.parametrize("value", [0, True, 1.5, -2])
def test_invalid_budget_is_rejected(tmp_path, value):
    with pytest.raises(ValueError, match="max_pieces"):
        physical_gate.assess_ldr(tmp_path / "unused.ldr", max_pieces=value)
