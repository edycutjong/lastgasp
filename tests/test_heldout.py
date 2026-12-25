import pytest

from lastgasp import compare, config, heldout
from lastgasp.recorder import Recorder
from lastgasp.run import FROM_OUTSIDE, one_run


def kill_at(options, at_s, **changes):
    with Recorder() as recorder:
        one_run(recorder, "h1", options(kill=FROM_OUTSIDE, at_s=at_s, **changes))
    run = compare.load(config.EVIDENCE / "runs" / "test" / "h1")
    return run["truth"], compare.row(run)


@pytest.fixture
def slow_model(scripted):
    scripted.delay_s = 2.0  # long calls: a busy machine still kills in the second
    return scripted


@pytest.mark.parametrize(("arm", "code"), [("A", -15), ("C", 143)])
def test_kill_from_outside_lands_in_the_model_call_it_was_timed_for(slow_model, options, arm, code):
    truth, row = kill_at(options, 3.0, arm=arm, signal="SIGTERM")
    assert truth["attempts"][0]["exit"] == code
    assert compare.outcome(truth) == "ok"
    assert compare.step_hit(truth) == "model call 2"
    assert not row["money_moved"]


def test_a_run_that_ends_first_is_not_a_kill(scripted, options):
    truth, _ = kill_at(options, 30)
    assert compare.outcome(truth) == "unreached"
    assert len(truth["attempts"]) == 1


def test_the_plan_is_fixed_and_uses_both_signals():
    assert heldout.plan() == heldout.plan()
    assert [signal for _, _, signal in heldout.plan()].count("SIGTERM") == 3
    assert all(0 < fraction < 1 for _, fraction, _ in heldout.plan())


def test_a_moment_the_provider_failed_is_tried_again_under_a_new_name(scripted, options):
    assert heldout.next_try("test", "h1") == "h1"
    scripted.fail_at = 0
    with Recorder() as recorder:
        one_run(recorder, "h1", options(kill=FROM_OUTSIDE, at_s=30))
        assert heldout.next_try("test", "h1") == "h1-retry-1"
        scripted.fail_at = None
        one_run(recorder, "h1-retry-1", options(kill=FROM_OUTSIDE, at_s=30))
    assert heldout.next_try("test", "h1") is None


def test_stopping_early_runs_the_first_moments_of_both_arms(monkeypatch):
    ran = []
    monkeypatch.setattr(heldout, "median_length", lambda _arm: 2.0)
    monkeypatch.setattr(heldout, "next_try", lambda _batch, run_id: None if run_id in ran else run_id)
    monkeypatch.setattr(heldout, "one_run", lambda _recorder, name, _options: ran.append(name) or {})
    monkeypatch.setattr(heldout.compare, "outcome", lambda _truth: "ok")
    monkeypatch.setattr(heldout, "summary", lambda _truth: "")
    monkeypatch.setattr(heldout.time, "sleep", lambda _s: None)
    monkeypatch.setattr("sys.argv", ["heldout", "--moments", "2"])
    assert heldout.main() == 0
    assert ran == ["held-out-A-1", "held-out-C-1", "held-out-A-2", "held-out-C-2"]
