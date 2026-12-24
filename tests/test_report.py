import argparse

import pytest

from lastgasp import check, config, grid, report
from lastgasp.recorder import Recorder
from lastgasp.run import one_run


def rows(*lists):
    base = {"outcome": "ok", "arm": "A", "kill": "K2", "signal": "SIGKILL"}
    return [{**base, "steps_arrived": steps} for steps in lists]


@pytest.mark.parametrize(
    ("lists", "sentence"),
    [
        (["none", "none", "chat"], "none"),
        (["chat > lookup_order > chat"] * 2 + ["none"], "one step"),
        (["chat > lookup_order"] * 3, "other"),
        (["none", "chat > lookup_order > chat"], "other"),  # a tie
    ],
)
def test_headline_follows_the_rule_in_the_counts(lists, sentence):
    assert report.headline(rows(*lists))[0] == report.HEADLINES[sentence]


def test_report_is_rebuilt_from_saved_runs(scripted, monkeypatch, capsys):
    with Recorder() as recorder:
        for arm in "ABC":
            cell = {"arm": arm, "kill": "K2", "signal": "SIGKILL", "model": config.MAIN_MODEL}
            one_run(recorder, f"pilot-{arm}-K2-SIGKILL-1", argparse.Namespace(batch="pilot", **cell))
    assert grid.outcomes("pilot", "C", "K2", "SIGKILL") == ["ok"]
    monkeypatch.setattr("sys.argv", ["report"])
    assert report.main() == 0
    text = (config.EVIDENCE / "RESULTS.md").read_text()
    k2 = next(line for line in text.splitlines() if line.startswith("| K2: inside"))
    assert k2.endswith("| 0 of 1 | 0 of 1 | 1 of 1 |")  # the first table: is the refund in the trace
    report.main()
    assert (config.EVIDENCE / "RESULTS.md").read_text() == text
    assert len((config.EVIDENCE / "runs.csv").read_text().splitlines()) == 4
    monkeypatch.setattr("sys.argv", ["report", "--check"])
    assert report.main() == 1
    assert "A-K1-SIGKILL: 0 landed kills" in capsys.readouterr().out
    assert check.fix() == 1  # no probes and no clean runs yet
