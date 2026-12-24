"""The same worker as `agent.py`, inside a Sentry Cron check-in. The agent code itself is untouched.

`in_progress` is sent and flushed before the first model call, and `ok` after the last step. A process that dies in
between never sends the `ok`, so Sentry can time the check-in out. Started by `python -m lastgasp.cron`.
"""

from sentry_sdk.crons import capture_checkin

from . import agent

SLUG = "lastgasp-run"
MONITOR = {
    # an agent run has no timetable: a schedule that is not due for a year, so only the runtime limit can fail it
    "schedule": {"type": "interval", "value": 1, "unit": "year"},
    "max_runtime": 1,  # minutes, the smallest there is
    "checkin_margin": 1,
}


class CheckedWorker(agent.Worker):
    def run(self) -> None:
        check_in = capture_checkin(monitor_slug=SLUG, status="in_progress", monitor_config=MONITOR)
        self.flush("check-in")
        super().run()
        capture_checkin(monitor_slug=SLUG, check_in_id=check_in, status="ok")


def main() -> None:
    agent.Worker = CheckedWorker
    agent.main()


if __name__ == "__main__":
    main()
