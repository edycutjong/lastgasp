import pytest

from lastgasp import compare, config
from lastgasp.check import check_clean, check_killed, report
from lastgasp.recorder import Recorder
from lastgasp.run import one_run


def saved(run_id):
    return compare.load(config.EVIDENCE / "runs" / "test" / run_id)


def test_clean_run_sends_every_span(scripted, options):
    with Recorder() as recorder:
        one_run(recorder, "r1", options())
    assert check_clean(saved("r1")) == []


@pytest.mark.parametrize("signal", ["SIGKILL", "SIGTERM"])
@pytest.mark.parametrize("point", ["K1", "K2", "K3", "K4", "K5"])
def test_kill_lands_where_it_says(scripted, options, point, signal):
    with Recorder() as recorder:
        one_run(recorder, "r1", options(kill=point, signal=signal))
    assert check_killed(saved("r1")) == []


def test_default_run_that_dies_young_leaves_nothing(scripted, options):
    with Recorder() as recorder:
        one_run(recorder, "r1", options(kill="K2"))
    row = compare.row(saved("r1"))
    assert (row["money_moved"], row["spans_arrived"], row["trace_refund"]) == (True, 0, "neither")
    assert row["ledger_rows"] == 2  # the scripted model always pays again


def test_flush_after_every_step_still_hides_the_step_it_died_in(scripted, options):
    with Recorder() as recorder:
        one_run(recorder, "r1", options(kill="K2", arm="B"))
    row = compare.row(saved("r1"))
    assert row["steps_arrived"] == "chat > lookup_order > chat"
    assert row["trace_refund"] == "neither"


def test_provider_error_is_flagged_and_not_delivered_again(scripted, options):
    scripted.fail_at = 1
    with Recorder() as recorder:
        truth = one_run(recorder, "r1", options(kill="K2"))
    assert len(truth["attempts"]) == 1
    row = compare.row(saved("r1"))
    assert row["outcome"] == "provider error" and not row["kill_reached"]


def test_kill_point_the_model_never_reaches(scripted, options):
    scripted.script = scripted.script[:2]  # no receipt
    with Recorder() as recorder:
        truth = one_run(recorder, "r1", options(kill="K4"))
    assert [a["exit"] for a in truth["attempts"]] == [0]
    assert compare.row(saved("r1"))["outcome"] == "unreached"


def test_check_fails_when_the_recorder_was_deaf(scripted, options):
    with Recorder() as recorder:
        one_run(recorder, "r1", options(kill="K2"))
    run = saved("r1")
    assert check_killed({**run, "arrived": []}) != []
    assert check_killed({**run, "foreign": 1}) != []


def test_a_kept_run_is_never_overwritten(scripted, options):
    with Recorder() as recorder:
        one_run(recorder, "r1", options())
        with pytest.raises(SystemExit):
            one_run(recorder, "r1", options())


def test_a_run_that_breaks_is_not_called_a_miss(scripted, options, monkeypatch, capsys):
    monkeypatch.delenv(config.MODELS[config.MAIN_MODEL].key_env)
    monkeypatch.setenv("HOME", str(config.DATA))  # no key file either: the worker dies before it starts
    with Recorder() as recorder:
        one_run(recorder, "r1", options(kill="K2"))
    assert report("test", check_killed) == ([], 1)
    assert "crashed, exit codes [1]" in capsys.readouterr().out
    truth = saved("r1")["truth"]
    truth["attempts"][0]["exit"] = "timeout"
    assert compare.outcome(truth) == "timeout"
