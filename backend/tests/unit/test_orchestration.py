"""End-to-end orchestration tests on MemoryStore with fixture knowledge."""
from __future__ import annotations

import json
from datetime import timedelta
from io import BytesIO
from threading import Barrier, Lock
from unittest.mock import patch
import unittest

from docx import Document

from backend.app.contracts import models as m
from backend.app.contracts.services import ServiceError
from backend.app.orchestration import FixedWriter
from backend.tests.unit.orchestration_helpers import (
    build_stack,
    fixture_request,
    run_until_terminal,
)


class OrchestrationFlowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = __import__("tempfile").TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        from pathlib import Path

        self.root = Path(self.tmp.name)
        self.stack = build_stack(self.root)
        self.orchestration = self.stack.orchestration
        self.store = self.stack.store

    def _create(self, key: str = "key-1", request: dict | None = None):
        return self.orchestration.schedule_report(
            request or fixture_request("R01"), key,
        )

    def _completed(self):
        accepted = self._create()
        detail = run_until_terminal(self.orchestration, accepted.job_id)
        return accepted, detail

    def test_report_completes_with_versions_assets_and_export(self):
        accepted, detail = self._completed()
        self.assertEqual(detail.status, "COMPLETED", detail.error)
        self.assertIsNotNone(detail.result_version_id)
        self.assertTrue(
            all(chapter.status == "SUCCEEDED" for chapter in detail.chapters)
        )
        document = self.store.get_version(accepted.report_id, detail.result_version_id)
        self.assertIsNotNone(document)
        self.assertTrue(document.exportable)
        self.assertEqual(document.quality.issues, [])
        self.assertTrue(document.charts)
        # Chart PNGs are stored under the frozen version for export and preview.
        for chart in document.charts:
            path = self.root / "assets" / document.version_id / f"{chart.asset_id}.png"
            self.assertTrue(path.is_file(), path)
        # Version index is readable through the store.
        total, versions = self.store.list_versions(accepted.report_id, 1, 20)
        self.assertEqual(total, 1)
        self.assertEqual(versions[0].version_id, document.version_id)

        export = self.orchestration.create_export(
            accepted.report_id, document.version_id, "docx", "export-1",
        )
        run_until_terminal(self.orchestration, accepted.job_id)
        record = self.store.get_export(export.export_id)
        self.assertEqual(record.status, "READY")
        self.assertTrue(record.checksum and record.size_bytes)
        path, media, filename = self.orchestration.export_file(export.export_id)
        document_bytes = path.read_bytes()
        self.assertIn("wordprocessingml", media)
        self.assertTrue(filename.endswith(".docx"))
        opened = Document(BytesIO(document_bytes))
        self.assertTrue(opened.paragraphs)

    def test_idempotent_create_replays_and_rejects_conflicting_bodies(self):
        first = self._create("same-key")
        replay = self._create("same-key")
        self.assertEqual(first.job_id, replay.job_id)
        self.assertEqual(first.report_id, replay.report_id)
        conflicting = dict(fixture_request("R01"))
        conflicting["focus"] = ["其他重点"]
        with self.assertRaises(ServiceError) as error:
            self.orchestration.schedule_report(conflicting, "same-key")
        self.assertEqual(error.exception.error.code, "IDEMPOTENCY_CONFLICT")
        fresh = self._create("other-key")
        self.assertNotEqual(fresh.job_id, first.job_id)

    def test_invalid_requests_are_rejected_before_enqueue(self):
        bad = dict(fixture_request("R01"))
        bad["period"] = {"from": "2025", "to": "2024"}
        with self.assertRaises(ServiceError) as error:
            self._create(request=bad)
        self.assertEqual(error.exception.error.code, "VALIDATION_ERROR")
        self.assertTrue(error.exception.error.details["errors"][0]["path"])
        unknown = dict(fixture_request("R01"))
        unknown["template_id"] = "no_such_template_v1"
        with self.assertRaises(ServiceError) as error:
            self.orchestration.schedule_report(unknown, "key-unknown")
        self.assertEqual(error.exception.error.code, "TEMPLATE_NOT_FOUND")

    def test_cancel_before_and_after_completion(self):
        accepted = self._create()
        detail = self.orchestration.cancel_job(accepted.job_id)
        self.assertEqual(detail.status, "CANCELLED")
        # Already cancelled: returns the current state instead of failing.
        again = self.orchestration.cancel_job(accepted.job_id)
        self.assertEqual(again.status, "CANCELLED")
        self.orchestration.run_cycle()
        job = self.store.get_job(accepted.job_id)
        self.assertEqual(job.status, "CANCELLED")
        # Completed jobs can no longer be cancelled.
        finished = self._create("key-2")
        run_until_terminal(self.orchestration, finished.job_id)
        with self.assertRaises(ServiceError) as error:
            self.orchestration.cancel_job(finished.job_id)
        self.assertEqual(error.exception.error.code, "INVALID_JOB_STATE")

    def test_retry_after_required_chapter_failure(self):
        class FlakyWriter:
            """Fails the market chapter once, then behaves normally."""

            def __init__(self):
                self.base = FixedWriter()
                self.failed_once = False

            def complete(self, instructions: str, context: str) -> str:
                task = json.loads(context)["task"]
                if task["chapter_id"] == "market" and not self.failed_once:
                    self.failed_once = True
                    raise ServiceError(m.ErrorInfo(
                        code="MODEL_UNAVAILABLE",
                        message="模拟不可恢复故障。", retryable=False, details={},
                    ))
                return self.base.complete(instructions, context)

        flaky = build_stack(self.root, writer=FlakyWriter())
        accepted = flaky.orchestration.schedule_report(fixture_request("R01"), "key-flaky")
        detail = run_until_terminal(flaky.orchestration, accepted.job_id)
        self.assertEqual(detail.status, "FAILED")
        statuses = {c.chapter_id: c.status for c in detail.chapters}
        self.assertEqual(statuses["overview"], "SUCCEEDED")
        overview = next(c for c in flaky.store.get_job(accepted.job_id).chapters if c.chapter_id == "overview")
        self.assertIsNotNone(overview.content)
        self.assertEqual(statuses["market"], "FAILED")
        self.assertEqual(statuses["trend"], "SKIPPED")
        # Only failed jobs can be retried; a queued job is rejected.
        other = flaky.orchestration.schedule_report(fixture_request("R01"), "key-other")
        with self.assertRaises(ServiceError) as error:
            flaky.orchestration.retry_job(other.job_id, "retry-not-failed")
        self.assertEqual(error.exception.error.code, "INVALID_JOB_STATE")
        retry = flaky.orchestration.retry_job(accepted.job_id, "retry-key")
        self.assertEqual(retry.previous_job_id, accepted.job_id)
        self.assertNotEqual(retry.job_id, accepted.job_id)
        final = run_until_terminal(flaky.orchestration, retry.job_id)
        self.assertEqual(final.status, "COMPLETED", final.error)
        self.assertTrue(all(c.status == "SUCCEEDED" for c in final.chapters))

    def test_worker_lost_recovery_marks_running_jobs_failed(self):
        accepted = self._create()
        claimed = self.store.claim_next_queued(self.stack.clock.now())
        self.assertIsNotNone(claimed)
        # Simulate a dead worker: heartbeat far in the past.
        stale = self.stack.clock.value - timedelta(seconds=200)
        self.store.heartbeat_job(claimed.job_id, stale)
        result = self.orchestration.run_cycle()
        self.assertIn(claimed.job_id, result["lost"])
        job = self.store.get_job(claimed.job_id)
        self.assertEqual(job.status, "FAILED")
        self.assertEqual(job.error.code, "WORKER_LOST")
        retry = self.orchestration.retry_job(accepted.job_id, "lost-retry")
        detail = run_until_terminal(self.orchestration, retry.job_id)
        self.assertEqual(detail.status, "COMPLETED", detail.error)

    def test_budget_limit_stops_model_calls(self):
        from pathlib import Path

        small = build_stack(self.root, budget_cny=__import__("decimal").Decimal("0.15"))
        accepted = small.orchestration.schedule_report(fixture_request("R01"), "key-budget")
        detail = run_until_terminal(small.orchestration, accepted.job_id)
        self.assertEqual(detail.status, "FAILED")
        self.assertEqual(detail.error.code, "BUDGET_LIMIT")

    def test_serial_configuration_never_creates_an_executor(self):
        self.orchestration.max_parallel_chapters = 1
        with patch("backend.app.orchestration.service.ThreadPoolExecutor") as executor:
            _, detail = self._completed()
        self.assertEqual(detail.status, "COMPLETED", detail.error)
        executor.assert_not_called()

    def test_ready_batch_overlaps_and_synthesis_waits_for_success(self):
        accepted = self._create()
        generation = self.orchestration.generation
        generate = generation.generate_chapter
        synthesize = generation.generate_synthesis
        barrier = Barrier(2, timeout=5)
        active = peak = 0
        lock = Lock()
        initial_pair = {"overview", "market"}
        started = []
        synthesis_dependencies = []

        def observe_base(context):
            nonlocal active, peak
            chapter_id = context.task.chapter_id
            with lock:
                started.append(chapter_id)
                active += 1
                peak = max(peak, active)
            try:
                if chapter_id in initial_pair:
                    barrier.wait()
                return generate(context)
            finally:
                with lock:
                    active -= 1

        def observe_synthesis(context):
            job = self.store.get_job(accepted.job_id)
            statuses = {record.chapter_id: record.status for record in job.chapters}
            synthesis_dependencies.append({dep: statuses[dep] for dep in context.task.depends_on})
            return synthesize(context)

        with patch.object(generation, "generate_chapter", observe_base), patch.object(
            generation, "generate_synthesis", observe_synthesis,
        ):
            detail = run_until_terminal(self.orchestration, accepted.job_id)
        self.assertEqual(detail.status, "COMPLETED", detail.error)
        self.assertGreaterEqual(len(set(started)), 3)
        self.assertEqual(set(started[:2]), initial_pair)
        self.assertEqual(peak, 2)
        self.assertTrue(any(initial_pair <= deps.keys() for deps in synthesis_dependencies))
        self.assertTrue(all(set(deps.values()) == {"SUCCEEDED"} for deps in synthesis_dependencies))

    def test_parallel_facts_use_batch_snapshot_and_commit_in_outline_order(self):
        accepted = self._create()
        generate = self.orchestration.generation.generate_chapter
        barrier = Barrier(2, timeout=5)
        pair = ("overview", "market")
        snapshots = {}

        def add_fact(context):
            chapter_id = context.task.chapter_id
            chapter = generate(context)
            if chapter_id in pair:
                snapshots[chapter_id] = (context.facts_version, list(context.facts))
                barrier.wait()
                chapter.fact_candidates = [m.Fact(text=chapter_id, evidence_ids=[context.evidences[0].evidence_id], metric_ids=[])]
            return chapter

        with patch.object(self.orchestration.generation, "generate_chapter", add_fact):
            detail = run_until_terminal(self.orchestration, accepted.job_id)
        self.assertEqual(detail.status, "COMPLETED", detail.error)
        self.assertEqual(snapshots, {key: ("f0", []) for key in pair})
        document = self.store.get_version(accepted.report_id, detail.result_version_id)
        self.assertEqual([fact.text for fact in document.facts], list(pair))
        job = self.store.get_job(accepted.job_id)
        self.assertEqual(job.frozen.facts, document.facts)
        self.assertEqual(job.frozen.facts_version, document.facts_version)
        self.assertEqual(job.estimated_cost_cny, len(job.chapters) * self.orchestration.per_call_reserve_cny)

    def test_dependency_chapters_wait_and_inherit(self):
        accepted = self._create()
        detail = run_until_terminal(self.orchestration, accepted.job_id)
        self.assertEqual(detail.status, "COMPLETED", detail.error)
        document = self.store.get_version(
            accepted.report_id, detail.result_version_id,
        )
        by_key = {task.section_key: task.chapter_id for task in document.outline.chapters}
        chapters = {c.chapter_id: c for c in document.chapters}
        synthesis = chapters[by_key["summary"]]
        self.assertTrue(synthesis.summary)
        # The synthesis chapter may only reference evidence from the frozen run.
        evidence_ids = {item.evidence_id for item in document.evidences}
        for block in synthesis.blocks:
            if block.type == "paragraph":
                self.assertTrue(set(block.evidence_ids) <= evidence_ids)


    def test_sources_frozen_before_worker(self):
        accepted=self._create()
        frozen=self.store.get_job(accepted.job_id).frozen
        self.assertIsNotNone(frozen)
        before=list(frozen.source_version_ids)
        self.store.ready_version_ids=lambda:['later-source']
        self.orchestration.run_cycle()
        self.assertEqual(self.store.get_job(accepted.job_id).frozen.source_version_ids,before)

    def test_budget_shared_between_jobs(self):
        from decimal import Decimal
        self.orchestration.budget_cny=Decimal('0.10')
        first=self._create('one');second=self._create('two')
        self.orchestration._reserve_budget(first.job_id,'chapter')
        with self.assertRaises(ServiceError):self.orchestration._reserve_budget(second.job_id,'chapter')

    def test_retry_replay_preserves_actual_report_pointer(self):
        accepted=self._create()
        self.store.update_job(accepted.job_id,status='FAILED')
        first=self.orchestration.retry_job(accepted.job_id,'retry')
        self.store.set_report_job(accepted.report_id,first.job_id,'COMPLETED',self.stack.clock.now())
        second=self.orchestration.retry_job(accepted.job_id,'retry')
        self.assertEqual(first,second)
        report=self.store.get_report(accepted.report_id)
        self.assertEqual(report.latest_job_id,first.job_id)
        self.assertEqual(report.job_status,'COMPLETED')

    def test_cancel_drops_late_success_and_pack(self):
        accepted=self._create()
        original=self.orchestration._generate_and_check
        def cancelled(job_id,frozen,task):
            result=original(job_id,frozen,task)
            self.orchestration.cancel_job(job_id)
            return result
        self.orchestration._generate_and_check=cancelled
        self.orchestration.run_cycle()
        job=self.store.get_job(accepted.job_id)
        self.assertEqual(job.status,'CANCELLED')
        self.assertFalse(any(c.status=='SUCCEEDED' for c in job.chapters))
        self.assertIsNone(job.context)

    def test_cancel_during_final_quality_never_publishes(self):
        accepted = self._create()
        original = self.orchestration.quality.validate_report
        def cancel(document):
            result = original(document)
            self.orchestration.cancel_job(accepted.job_id)
            return result
        self.orchestration.quality.validate_report = cancel
        self.orchestration.run_cycle()
        self.assertEqual(self.store.get_job(accepted.job_id).status, 'CANCELLED')
        self.assertIsNone(self.store.get_report(accepted.report_id).current_version_id)
        self.assertEqual(self.store.list_versions(accepted.report_id, 1, 20)[0], 0)

    def test_replaced_attempt_rejects_late_success_and_failure(self):
        from backend.app.contracts.services import ServiceError
        for outcome in ("success", "failure", "retryable"):
            with self.subTest(outcome=outcome):
                accepted = self._create('late-' + outcome)
                claimed = self.store.claim_next_queued(self.stack.clock.now())
                original = self.orchestration._generate_and_check
                def replace(job_id, frozen, task):
                    result = original(job_id, frozen, task)
                    if task.chapter_id != "overview":
                        return result
                    self.store.update_chapter(job_id, task.chapter_id, attempt_id='replacement')
                    if outcome != 'success':
                        raise ServiceError(m.ErrorInfo(code='OLD_CALL', message='old',
                                                       retryable=outcome == 'retryable', details={}))
                    return result
                self.orchestration._generate_and_check = replace
                try:
                    self.orchestration._execute_job(claimed)
                finally:
                    self.orchestration._generate_and_check = original
                chapter = next(c for c in self.store.get_job(accepted.job_id).chapters if c.chapter_id == "overview")
                self.assertEqual(chapter.status, 'RUNNING')
                self.assertEqual(chapter.attempt_id, 'replacement')
                self.assertEqual(chapter.retries, 0)
                self.assertIsNone(chapter.error)
                self.assertIsNone(chapter.content)
                self.assertEqual(self.store.get_job(accepted.job_id).status, "RUNNING")
                self.assertFalse(any(c.status == 'SKIPPED' for c in self.store.get_job(accepted.job_id).chapters))
                self.orchestration.cancel_job(accepted.job_id)



class OrchestrationPreviewTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.stack = build_stack(Path(self.tmp.name))

    def test_preview_returns_content_after_success(self):
        accepted = self.stack.orchestration.schedule_report(fixture_request("R01"), "key-p")
        detail = run_until_terminal(self.stack.orchestration, accepted.job_id)
        succeeded = next(c for c in detail.chapters if c.status == "SUCCEEDED")
        preview = self.stack.orchestration.preview(accepted.job_id, succeeded.chapter_id)
        self.assertEqual(preview.status, "SUCCEEDED")
        self.assertEqual(preview.content.chapter_id, succeeded.chapter_id)
        with self.assertRaises(ServiceError):
            self.stack.orchestration.preview(accepted.job_id, "no-such-chapter")

    def test_report_summary_exposes_latest_state(self):
        accepted = self.stack.orchestration.schedule_report(fixture_request("R01"), "key-s")
        run_until_terminal(self.stack.orchestration, accepted.job_id)
        report = self.stack.store.get_report(accepted.report_id)
        summary = self.stack.orchestration.report_summary(report)
        self.assertEqual(summary.status, "COMPLETED")
        self.assertEqual(summary.current_version_id, report.current_version_id)
        self.assertTrue(summary.title)


class QualityBlockRetryTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.stack = build_stack(Path(self.tmp.name))

    def test_retryable_quality_block_retries_once_while_missing_evidence_stops(self):
        from unittest.mock import patch
        from backend.app.contracts import models as m

        quality = self.stack.orchestration.quality
        real_validate = quality.validate_chapter
        calls = {"count": 0}

        def flaky_metric_mismatch(chapter, evidences, metrics):
            if chapter.chapter_id == "market":
                calls["count"] += 1
                if calls["count"] == 1:
                    return m.QualitySummary(rules=[], issues=[m.Issue(
                        issue_id="iss-retry", severity="BLOCK", code="METRIC_VALUE_MISMATCH",
                        location=m.Location(chapter_id="market", block_id=None), description="mismatch", related_ids=[],
                    )])
            return real_validate(chapter, evidences, metrics)

        with patch.object(quality, "validate_chapter", side_effect=flaky_metric_mismatch):
            accepted = self.stack.orchestration.schedule_report(fixture_request("R01"), "key-qb-1")
            detail = run_until_terminal(self.stack.orchestration, accepted.job_id)
        self.assertEqual(detail.status, "COMPLETED")
        self.assertEqual(calls["count"], 2)
        market = next(c for c in detail.chapters if c.chapter_id == "market")
        self.assertEqual(market.retries, 1)

        missing_calls = {"count": 0}

        def missing_required(chapter, evidences, metrics):
            if chapter.chapter_id == "market":
                missing_calls["count"] += 1
                return m.QualitySummary(rules=[], issues=[m.Issue(
                    issue_id="iss-miss", severity="BLOCK", code="MISSING_REQUIRED_EVIDENCE",
                    location=m.Location(chapter_id="market", block_id=None), description="missing", related_ids=[],
                )])
            return real_validate(chapter, evidences, metrics)

        with patch.object(quality, "validate_chapter", side_effect=missing_required):
            accepted2 = self.stack.orchestration.schedule_report(fixture_request("R01"), "key-qb-2")
            detail2 = run_until_terminal(self.stack.orchestration, accepted2.job_id)
        self.assertEqual(detail2.status, "FAILED")
        self.assertEqual(missing_calls["count"], 1)


if __name__ == "__main__":
    unittest.main()
