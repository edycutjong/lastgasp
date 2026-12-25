import argparse

import pytest

from lastgasp import check, config, grid, report
from lastgasp.recorder import Recorder
from lastgasp.run import one_run


def rows(*lists):
    base = {"outcome": "ok", "arm": "A", "kill": "K2", "signal": "SIGKILL"}
    return [{**base, "steps_arrived": steps, "spans_arrived": 0 if steps == "none" else 2} for steps in lists]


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


def test_headline_does_not_say_no_span_when_spans_without_a_step_arrived():
    found = rows("none", "none", "chat")
    found[0]["spans_arrived"] = 8  # the client's own platform check: spans, and no agent step
    assert report.headline(found)[0] == report.HEADLINES["other"]
    assert "1 of those 2 runs did send spans (8)" in report.headline_note(found)[0]
    assert report.headline_note(rows("none", "none", "chat")) == []


def test_report_is_rebuilt_from_saved_runs(scripted, monkeypatch, capsys):
    with Recorder() as recorder:
        for arm in "ABC":
            cell = {"arm": arm, "kill": "K2", "signal": "SIGKILL", "model": config.MAIN_MODEL}
            one_run(recorder, f"pilot-{arm}-K2-SIGKILL-1", argparse.Namespace(batch="pilot", **cell))
    assert grid.outcomes("pilot", "C", "K2", "SIGKILL") == ["ok"]
    monkeypatch.setattr("sys.argv", ["report"])
    assert report.main() == 0
    text = (config.EVIDENCE / "RESULTS.md").read_text()
    assert "| **No refund step or note** | **1 of 1** | **1 of 1** | **0 of 1** |" in text
    assert "| ... and not even the model's request for one | 1 of 1 | 0 of 1 | 0 of 1 |" in text
    assert "None of these runs was sent to Sentry" in text and "The Sentry trace" not in text
    assert "from the 3 restarted processes of batch `pilot`" in text
    report.main()
    assert (config.EVIDENCE / "RESULTS.md").read_text() == text
    assert len((config.EVIDENCE / "runs.csv").read_text().splitlines()) == 4
    monkeypatch.setattr("sys.argv", ["report", "--check"])
    assert report.main() == 1
    assert "A-K1-SIGKILL: 0 landed kills" in capsys.readouterr().out
    assert check.fix() == 1  # no probes and no clean runs yet
