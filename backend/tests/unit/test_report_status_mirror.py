"""The report summary follows its latest job from claim to terminal state."""
from __future__ import annotations

import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from backend.app.generation import GenerationService
from backend.app.orchestration import FixedWriter
from backend.tests.unit.orchestration_helpers import (
    build_stack,
    fixture_request,
    run_until_terminal,
)


class ObservingWriter:
    """FixedWriter that records what a probe returns while each chapter is written."""

    def __init__(self, probe) -> None:
        self.base = FixedWriter()
        self.probe = probe
        self.seen: list[str] = []

    def complete(self, instructions: str, context: str) -> str:
        self.seen.append(self.probe())
        return self.base.complete(instructions, context)


class ReportStatusMirrorTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.stack = build_stack(Path(tmp.name))
        self.orchestration = self.stack.orchestration
        self.store = self.stack.store

    def status(self, report_id: str) -> str:
        return self.orchestration.report_summary(self.store.get_report(report_id)).status

    def test_report_status_follows_its_latest_job(self):
        cancelled = self.orchestration.schedule_report(fixture_request("R01"), "key-1")
        self.assertEqual(self.status(cancelled.report_id), "QUEUED")
        self.orchestration.cancel_job(cancelled.job_id)
        self.assertEqual(self.status(cancelled.report_id), "CANCELLED")

        # While a worker is writing a chapter, the summary says so.
        running = self.orchestration.schedule_report(fixture_request("R01"), "key-2")
        writer = ObservingWriter(lambda: self.status(running.report_id))
        self.orchestration.generation = GenerationService(writer)
        final = run_until_terminal(self.orchestration, running.job_id)
        self.assertEqual(
            (final.status, set(writer.seen), self.status(running.report_id)),
            ("COMPLETED", {"RUNNING"}, "COMPLETED"),
        )

        # A dead worker: the heartbeat is far in the past when the next cycle runs.
        lost = self.orchestration.schedule_report(fixture_request("R01"), "key-3")
        self.store.claim_next_queued(self.stack.clock.now())
        self.store.heartbeat_job(
            lost.job_id, self.stack.clock.value - timedelta(seconds=200),
        )
        self.orchestration.run_cycle()
        self.assertEqual(self.status(lost.report_id), "FAILED")
        retry = self.orchestration.retry_job(lost.job_id, "retry-1")
        self.assertEqual(self.status(lost.report_id), "QUEUED")
        final = run_until_terminal(self.orchestration, retry.job_id)
        self.assertEqual((final.status, self.status(lost.report_id)),
                         ("COMPLETED", "COMPLETED"))


if __name__ == "__main__":
    unittest.main()
