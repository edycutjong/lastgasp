import sys

import pytest

from lastgasp import compare, grid


def run_grid(monkeypatch, *arguments):
    monkeypatch.setattr(sys, "argv", ["grid", "--batch", "test", *arguments])
    return grid.main()


@pytest.fixture
def one_cell(monkeypatch):
    monkeypatch.setattr(grid, "KILL_POINTS", {"K2": ""})
    monkeypatch.setattr(grid, "SIGNALS", ("SIGKILL",))
    monkeypatch.setattr(grid, "PAUSE_AFTER_ERROR_S", 0)


def test_grid_fills_cells_and_does_not_repeat_saved_runs(scripted, one_cell, monkeypatch):
    assert run_grid(monkeypatch, "--arms", "A", "--runs", "1") == 0
    assert run_grid(monkeypatch, "--arms", "A,B", "--runs", "1", "--at-refund", "2") == 0
    names = [folder.name for folder in compare.runs("test")]
    assert names == [f"test-{arm}-K2-SIGKILL-{n}" for arm in "AB" for n in (1, 2)]


def test_grid_stops_when_the_provider_keeps_failing(scripted, one_cell, monkeypatch):
    scripted.fail_at = 0
    assert run_grid(monkeypatch, "--arms", "A", "--runs", "1") == 3
    assert grid.outcomes("test", "A", "K2", "SIGKILL") == ["provider error"] * grid.ERRORS_IN_A_ROW


def test_both_signals_and_all_points_in_every_round():
    cells = grid.shuffled_cells(["A", "B"], "pilot", 1)
    assert len(set(cells)) == len(cells) == 20
    assert cells != grid.shuffled_cells(["A", "B"], "pilot", 2)
