"""R12 chapter edits and rewrites on MemoryStore with fixture knowledge."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.app.contracts import models as m
from backend.app.contracts.services import ServiceError
from backend.app.contracts.validation import check_snapshot
from backend.app.generation import GenerationService
from backend.app.orchestration import FixedWriter
from backend.tests.unit.orchestration_helpers import (
    build_stack,
    fixture_request,
    run_until_terminal,
)

EDITED = "本段为人工修订的市场规模分析。"
REWRITTEN = "（已重新生成。）"


class RewritingWriter:
    """FixedWriter that marks the text of selected chapters and logs the calls."""

    def __init__(self, chapter_id: str | None = None) -> None:
        self.base = FixedWriter()
        self.chapter_id = chapter_id  # None rewrites every chapter
        self.calls: list[str] = []
        self.on_call = None  # optional hook, run while the chapter is written

    def complete(self, instructions: str, context: str) -> str:
        task = json.loads(context)["task"]
        self.calls.append(task["chapter_id"])
        if self.on_call is not None:
            self.on_call()
        raw = self.base.complete(instructions, context)
        if self.chapter_id in (None, task["chapter_id"]):
            chapter = json.loads(raw)
            chapter["blocks"][0]["text"] += REWRITTEN
            raw = json.dumps(chapter, ensure_ascii=False)
        return raw


class FailingWriter(RewritingWriter):
    def complete(self, instructions: str, context: str) -> str:
        task = json.loads(context)["task"]
        if task["chapter_id"] == self.chapter_id:
            raise ServiceError(m.ErrorInfo(
                code="MODEL_UNAVAILABLE", message="模拟不可恢复故障。",
                retryable=False, details={},
            ))
        return self.base.complete(instructions, context)


class GeneratedReport(unittest.TestCase):
    """One completed 产业分析 report.

    summary (shown first) depends on all later chapters, trend on market,
    chain, competition and policy, conclusion on overview and trend.
    """

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.stack = build_stack(self.root, writer=self.writer_class())
        self.orchestration = self.stack.orchestration
        self.store = self.stack.store
        accepted = self.orchestration.schedule_report(fixture_request("R01"), "key-1")
        detail = run_until_terminal(self.orchestration, accepted.job_id)
        self.assertEqual(detail.status, "COMPLETED", detail.error)
        self.report_id = accepted.report_id
        self.v1 = detail.result_version_id
        self.base = self.store.get_version(self.report_id, self.v1)
        self.assertTrue(self.base.exportable)

    writer_class = FixedWriter

    @staticmethod
    def chapter(document: m.ReportDocument, chapter_id: str) -> m.Chapter:
        return next(item for item in document.chapters if item.chapter_id == chapter_id)

    def blocks(self, chapter_id: str, text: str = EDITED) -> list[dict]:
        """Wire-format blocks of a chapter with its first paragraph reworded."""
        blocks = [
            block.model_dump(mode="json", by_alias=True)
            for block in self.chapter(self.base, chapter_id).blocks
        ]
        next(block for block in blocks if block["type"] == "paragraph")["text"] = text
        return blocks

    def edit(self, chapter_id: str, blocks: list | None = None,
             base_version_id: str | None = None) -> m.Edited:
        return self.orchestration.edit_chapter(
            self.report_id, chapter_id,
            m.Edit(base_version_id=base_version_id or self.v1,
                   blocks=self.blocks(chapter_id) if blocks is None else blocks),
        )

    def rewrite(self, chapter_id: str, scope: str, key: str,
                base_version_id: str | None = None) -> m.JobAccepted:
        return self.orchestration.regenerate_chapter(
            self.report_id, chapter_id,
            m.Rewrite(base_version_id=base_version_id or self.v1, scope=scope), key,
        )

    def use(self, writer):
        self.orchestration.generation = GenerationService(writer)
        return writer

    def version_count(self) -> int:
        return self.store.list_versions(self.report_id, 1, 20)[0]


class ChapterEditTests(GeneratedReport):
    def test_edit_derives_a_version_marks_downstream_and_keeps_the_base(self):
        edited = self.edit("market")
        # The summary is displayed first but depends on every later chapter.
        self.assertEqual(edited.stale_chapter_ids, ["summary", "trend", "conclusion"])
        self.assertFalse(edited.exportable)
        derived = self.store.get_version(self.report_id, edited.new_version_id)
        self.assertEqual(derived.parent_version_id, self.v1)
        self.assertEqual(self.chapter(derived, "market").blocks[0].text, EDITED)
        self.assertEqual(
            self.chapter(derived, "market").chart_requests,
            self.chapter(self.base, "market").chart_requests,
        )
        for chapter in self.base.chapters:
            if chapter.chapter_id != "market":
                self.assertEqual(self.chapter(derived, chapter.chapter_id), chapter)
        self.assertEqual(
            [chart.asset_id for chart in derived.charts],
            [chart.asset_id for chart in self.base.charts],
        )
        for chart in derived.charts:
            path = self.root / "assets" / derived.version_id / f"{chart.asset_id}.png"
            self.assertTrue(path.is_file(), path)
        self.assertEqual(
            [issue.code for issue in derived.quality.issues], ["STALE_CHAPTER"] * 3,
        )
        # The base version is untouched, stays readable and can still be exported.
        self.assertEqual(self.store.get_version(self.report_id, self.v1), self.base)
        report = self.store.get_report(self.report_id)
        self.assertEqual(report.current_version_id, edited.new_version_id)
        total, versions = self.store.list_versions(self.report_id, 1, 20)
        self.assertEqual(total, 2)
        self.assertEqual(versions[0].version_id, edited.new_version_id)
        self.assertEqual(versions[0].parent_version_id, self.v1)
        with self.assertRaises(ServiceError) as error:
            self.orchestration.create_export(
                self.report_id, edited.new_version_id, "docx", "export-stale",
            )
        self.assertEqual(error.exception.error.code, "REPORT_NOT_EXPORTABLE")
        self.orchestration.create_export(self.report_id, self.v1, "docx", "export-base")

    def test_edit_of_a_leaf_chapter_keeps_the_version_exportable(self):
        # The summary is the only chapter nothing depends on.
        edited = self.edit("summary")
        self.assertEqual((edited.stale_chapter_ids, edited.exportable), ([], True))
        derived = self.store.get_version(self.report_id, edited.new_version_id)
        self.assertEqual(self.chapter(derived, "summary").blocks[0].text, EDITED)
        self.orchestration.create_export(
            self.report_id, edited.new_version_id, "docx", "export-leaf",
        )

    def test_edit_rejects_a_superseded_base_and_unknown_resources(self):
        first = self.edit("summary")
        second = self.edit("overview", base_version_id=first.new_version_id)
        self.assertEqual(self.store.get_report(self.report_id).current_version_id,
                         second.new_version_id)
        with self.assertRaises(ServiceError) as error:
            self.edit("overview")
        self.assertEqual(error.exception.error.code, "REPORT_VERSION_CONFLICT")
        self.assertEqual(error.exception.error.details,
                         {"current_version_id": second.new_version_id})
        self.assertEqual(self.version_count(), 3)
        for report_id, chapter_id, base_version_id in (
            ("missing-report", "market", self.v1),
            (self.report_id, "missing-chapter", self.v1),
            (self.report_id, "market", "missing-version"),
        ):
            with self.subTest(report_id=report_id, chapter_id=chapter_id):
                with self.assertRaises(ServiceError) as error:
                    self.orchestration.edit_chapter(
                        report_id, chapter_id,
                        m.Edit(base_version_id=base_version_id,
                               blocks=self.blocks("market")),
                    )
                self.assertEqual(error.exception.error.code, "RESOURCE_NOT_FOUND")

    def test_edit_rejects_content_that_fails_the_checks(self):
        blocks = self.blocks("market")
        percent = next(metric for metric in self.base.metrics if metric.unit == "%")
        unknown = blocks + [{
            "type": "paragraph", "block_id": "p_new", "text": EDITED,
            "evidence_ids": ["EV-NOT-IN-VERSION"], "metric_ids": [],
        }]
        mismatch = [{
            "type": "paragraph", "block_id": "b1", "text": "同比增长 99.99%。",
            "evidence_ids": [], "metric_ids": [percent.metric_id],
        }]
        for label, content in (
            ("unknown evidence", unknown),
            ("duplicate block id", blocks + [dict(blocks[0])]),
            ("no blocks", []),
            ("wrong percent", mismatch),
        ):
            with self.subTest(label):
                with self.assertRaises(ServiceError) as error:
                    self.edit("market", blocks=content)
                self.assertEqual(error.exception.error.code, "VALIDATION_ERROR")
                self.assertEqual(
                    set(error.exception.error.details["errors"][0]), {"path", "message"},
                )
        # Nothing was saved and the base is still the current version.
        self.assertEqual(self.store.get_report(self.report_id).current_version_id, self.v1)
        self.assertEqual(self.version_count(), 1)

    def test_edit_points_at_the_offending_block(self):
        added = [{
            "type": "paragraph", "block_id": "p_new", "text": EDITED,
            "evidence_ids": ["EV-NOT-IN-VERSION"], "metric_ids": [],
        }]
        with self.assertRaises(ServiceError) as error:
            self.edit("market", blocks=self.blocks("market") + added)
        paths = [item["path"] for item in error.exception.error.details["errors"]]
        self.assertEqual(paths, ["/blocks/2"])

    def test_edit_dropping_a_chart_block_drops_its_chart(self):
        blocks = [block for block in self.blocks("market") if block["type"] != "chart_ref"]
        derived_version = self.edit("market", blocks).new_version_id
        derived = self.store.get_version(self.report_id, derived_version)
        self.assertEqual(self.chapter(derived, "market").chart_requests, [])
        self.assertEqual(derived.charts, [chart for chart in self.base.charts if chart.chapter_id != "market"])


class CitedWriter(FixedWriter):
    """Give each chapter distinguishable prior conclusions and shared facts."""

    def complete(self, instructions, context):
        chapter = json.loads(super().complete(instructions, context))
        paragraph = chapter["blocks"][0]
        chapter["summary"] = f"{chapter['title']}的初步判断是需求增长。"
        chapter["fact_candidates"] = [{
            "text": chapter["summary"],
            "evidence_ids": paragraph["evidence_ids"], "metric_ids": paragraph["metric_ids"],
        }]
        return json.dumps(chapter, ensure_ascii=False)


class EditedFactsTests(GeneratedReport):
    writer_class = CitedWriter

    def check_rewrite_input(self, chapter_id, scope):
        before = self.base.model_dump_json()
        old = self.chapter(self.base, "market")
        self.assertIn(old.fact_candidates[0], self.base.facts)
        text = "修订后的市场判断是需求趋稳。"
        paragraph = self.blocks("market", text)[0]
        edited = self.edit("market", [paragraph])
        document = self.store.get_version(self.report_id, edited.new_version_id)
        check_snapshot(document)
        market = self.chapter(document, "market")
        fact = m.Fact(text=text, evidence_ids=paragraph["evidence_ids"],
                      metric_ids=paragraph["metric_ids"])
        self.assertEqual((market.summary, market.fact_candidates), (text, [fact]))
        baseline = [
            candidate for chapter in self.base.chapters
            if chapter.chapter_id not in edited.stale_chapter_ids
            for candidate in ([fact] if chapter.chapter_id == "market" else chapter.fact_candidates)
        ]
        self.assertEqual(document.facts, baseline)
        self.assertNotEqual(document.facts_version, self.base.facts_version)
        generation = self.orchestration.generation
        with patch.object(generation, "generate_synthesis", wraps=generation.generate_synthesis) as generate:
            accepted = self.rewrite(chapter_id, scope, "rw", document.version_id)
            detail = run_until_terminal(self.orchestration, accepted.job_id)
        self.assertIn(detail.status, ("COMPLETED", "COMPLETED_WITH_WARNINGS"), detail.error)
        context = generate.call_args_list[0].args[0]
        self.assertEqual(context.task.chapter_id, "trend")
        self.assertEqual((context.facts, context.facts_version), (baseline, document.facts_version))
        predecessor = next(item for item in context.predecessors if item.chapter_id == "market")
        self.assertEqual(predecessor, m.Summary(chapter_id="market", **fact.model_dump()))
        for call in generate.call_args_list:
            context = call.args[0]
            self.assertNotIn(old.summary, [item.text for item in context.predecessors])
            self.assertNotIn(old.fact_candidates[0], context.facts)
        self.assertEqual(self.store.get_version(self.report_id, self.v1).model_dump_json(), before)

    def test_edit_propagates_to_single_chapter_rewrite(self):
        self.check_rewrite_input("trend", "chapter")

    def test_edit_propagates_to_downstream_rewrite(self):
        self.check_rewrite_input("market", "dependents")

    def test_replacing_one_fact_updates_its_version_even_at_equal_count(self):
        edited = self.edit("summary")
        document = self.store.get_version(self.report_id, edited.new_version_id)
        self.assertEqual(len(document.facts), len(self.base.facts))
        self.assertNotEqual(document.facts_version, self.base.facts_version)

    def test_edit_with_only_uncited_text_table_or_chart(self):
        paragraph, chart = self.blocks("market")
        uncited = dict(paragraph, evidence_ids=[], metric_ids=[])
        cell = m.Fact(text="需求趋稳", evidence_ids=paragraph["evidence_ids"], metric_ids=[])
        table = m.Table(type="table", block_id="tbl", columns=["需求"], rows=[[cell.model_dump()]])
        base = self.v1
        for block, excerpt, expected in (
            (chart, self.chapter(self.base, "market").chart_requests[0].title, []),
            (uncited, EDITED, []),
            (table, cell.text, [cell.model_copy(update={"text": "需求：需求趋稳"})]),
        ):
            with self.subTest(excerpt=excerpt):
                base = self.edit("market", [block], base).new_version_id
                document = self.store.get_version(self.report_id, base)
                check_snapshot(document)
                market = self.chapter(document, "market")
                self.assertIn(excerpt, market.summary)
                self.assertEqual(market.fact_candidates, expected)
                self.assertNotIn(self.chapter(self.base, "market").fact_candidates[0], document.facts)


class ChapterRewriteTests(GeneratedReport):
    def test_rewrite_chapter_runs_only_the_target_and_stales_its_dependents(self):
        writer = self.use(RewritingWriter("market"))
        accepted = self.rewrite("market", "chapter", "rewrite-1")
        self.assertEqual(
            (accepted.report_id, accepted.previous_job_id, accepted.status_url),
            (self.report_id, None, f"/api/v1/jobs/{accepted.job_id}"),
        )
        job = self.store.get_job(accepted.job_id)
        self.assertEqual(
            (job.base_version_id, job.rewrite_scope, job.target_chapter_id),
            (self.v1, "chapter", "market"),
        )
        self.assertEqual(
            [(c.chapter_id, c.status) for c in job.chapters if c.status != "SUCCEEDED"],
            [("market", "PENDING")],
        )
        self.assertEqual(self.store.get_report(self.report_id).latest_job_id,
                         accepted.job_id)
        # Chapters outside the scope are previewed as already approved.
        preview = self.orchestration.preview(accepted.job_id, "trend")
        self.assertEqual((preview.status, preview.content),
                         ("SUCCEEDED", self.chapter(self.base, "trend")))
        detail = run_until_terminal(self.orchestration, accepted.job_id)
        self.assertEqual(detail.status, "COMPLETED_WITH_WARNINGS", detail.error)
        self.assertEqual(writer.calls, ["market"])
        derived = self.store.get_version(self.report_id, detail.result_version_id)
        self.assertEqual(derived.parent_version_id, self.v1)
        self.assertTrue(self.chapter(derived, "market").blocks[0].text.endswith(REWRITTEN))
        self.assertEqual(derived.stale_chapter_ids, ["summary", "trend", "conclusion"])
        self.assertFalse(derived.exportable)
        self.assertEqual(self.chapter(derived, "trend"), self.chapter(self.base, "trend"))
        self.assertEqual(self.store.get_version(self.report_id, self.v1), self.base)

    def test_rewrite_with_identical_text_leaves_the_report_exportable(self):
        self.use(FixedWriter())
        accepted = self.rewrite("market", "chapter", "rewrite-same")
        detail = run_until_terminal(self.orchestration, accepted.job_id)
        self.assertEqual(detail.status, "COMPLETED", detail.error)
        final = self.store.get_version(self.report_id, detail.result_version_id)
        self.assertEqual((final.stale_chapter_ids, final.exportable), ([], True))
        self.assertEqual(self.chapter(final, "market"), self.chapter(self.base, "market"))

    def test_rewrite_dependents_refreshes_stale_chapters_in_dependency_order(self):
        edited = self.edit("market")
        writer = self.use(RewritingWriter())
        accepted = self.rewrite("market", "dependents", "rewrite-2", edited.new_version_id)
        pending = {
            c.chapter_id: c.status
            for c in self.store.get_job(accepted.job_id).chapters
            if c.status != "SUCCEEDED"
        }
        self.assertEqual(pending, {
            "trend": "PENDING",
            "conclusion": "WAITING_DEPENDENCY",
            "summary": "WAITING_DEPENDENCY",
        })
        detail = run_until_terminal(self.orchestration, accepted.job_id)
        self.assertEqual(detail.status, "COMPLETED", detail.error)
        self.assertEqual(writer.calls, ["trend", "conclusion", "summary"])
        final = self.store.get_version(self.report_id, detail.result_version_id)
        self.assertEqual(
            (final.parent_version_id, final.stale_chapter_ids, final.exportable),
            (edited.new_version_id, [], True),
        )
        for chapter_id in writer.calls:
            self.assertTrue(self.chapter(final, chapter_id).blocks[0].text.endswith(REWRITTEN))
        self.assertEqual(self.chapter(final, "market").blocks[0].text, EDITED)
        self.assertEqual(final.quality.issues, [])
        self.orchestration.create_export(
            self.report_id, final.version_id, "docx", "export-final",
        )

    def test_rewrite_of_a_stale_chapter_clears_only_its_own_flag(self):
        edited = self.edit("market")
        writer = self.use(RewritingWriter())
        accepted = self.rewrite("trend", "chapter", "rewrite-3", edited.new_version_id)
        detail = run_until_terminal(self.orchestration, accepted.job_id)
        self.assertEqual((detail.status, writer.calls),
                         ("COMPLETED_WITH_WARNINGS", ["trend"]))
        final = self.store.get_version(self.report_id, detail.result_version_id)
        self.assertEqual(final.stale_chapter_ids, ["summary", "conclusion"])

    def test_rewrite_dependents_refuses_when_their_upstream_stays_stale(self):
        # conclusion and summary hang off trend, which is not downstream of overview.
        edited = self.edit("market")
        writer = self.use(RewritingWriter())
        before = self.store.get_report(self.report_id)
        with self.assertRaises(ServiceError) as error:
            self.rewrite("overview", "dependents", "rewrite-4", edited.new_version_id)
        self.assertEqual(error.exception.error.code, "INVALID_JOB_STATE")
        self.assertEqual(error.exception.error.details, {"chapter_ids": ["trend"]})
        report = self.store.get_report(self.report_id)
        self.assertEqual(
            (writer.calls, report.job_status, report.latest_job_id),
            ([], before.job_status, before.latest_job_id),
        )

    def test_rewrite_rejects_requests_that_cannot_run(self):
        with self.assertRaises(ServiceError) as error:
            self.rewrite("policy", "dependents", "key-nothing-stale")  # nothing is stale yet
        self.assertEqual(error.exception.error.code, "INVALID_JOB_STATE")
        edited = self.edit("market")
        for chapter_id, scope, code in (
            ("conclusion", "chapter", "INVALID_JOB_STATE"),  # its predecessor trend is stale
            ("missing", "chapter", "RESOURCE_NOT_FOUND"),
        ):
            with self.subTest(chapter_id=chapter_id, scope=scope):
                with self.assertRaises(ServiceError) as error:
                    self.rewrite(chapter_id, scope, f"key-{chapter_id}-{scope}",
                                 edited.new_version_id)
                self.assertEqual(error.exception.error.code, code)
        with self.assertRaises(ServiceError) as error:
            self.rewrite("market", "chapter", "key-superseded")  # base is behind the edit
        self.assertEqual(error.exception.error.code, "REPORT_VERSION_CONFLICT")
        self.assertEqual(error.exception.error.details,
                         {"current_version_id": edited.new_version_id})

    def test_rewrite_key_replays_and_rejects_a_different_body(self):
        self.use(RewritingWriter("market"))
        first = self.rewrite("market", "chapter", "same-key")
        self.assertEqual(self.rewrite("market", "chapter", "same-key").job_id, first.job_id)
        run_until_terminal(self.orchestration, first.job_id)
        # An accepted key still replays once the base version is no longer current.
        self.assertEqual(self.rewrite("market", "chapter", "same-key").job_id, first.job_id)
        with self.assertRaises(ServiceError) as error:
            self.rewrite("market", "dependents", "same-key")
        self.assertEqual(error.exception.error.code, "IDEMPOTENCY_CONFLICT")
        self.assertEqual(self.store.get_report(self.report_id).latest_job_id, first.job_id)

    def test_rewrite_result_never_replaces_a_newer_edit(self):
        # The edit lands before the worker claims the job: no model call is spent.
        writer = self.use(RewritingWriter("market"))
        accepted = self.rewrite("market", "chapter", "rewrite-5")
        edited = self.edit("market")
        detail = run_until_terminal(self.orchestration, accepted.job_id)
        self.assertEqual((detail.status, detail.error.code),
                         ("FAILED", "REPORT_VERSION_CONFLICT"))
        self.assertEqual(detail.error.details,
                         {"current_version_id": edited.new_version_id})
        self.assertEqual((writer.calls, detail.result_version_id), ([], None))
        self.assertEqual(self.store.get_report(self.report_id).current_version_id,
                         edited.new_version_id)
        self.assertEqual(self.version_count(), 2)

        # The edit lands while the chapter is being written: the commit is refused.
        writer = self.use(RewritingWriter("market"))
        newer: dict[str, str] = {}

        def edit_meanwhile() -> None:
            newer["version"] = self.edit(
                "policy", base_version_id=edited.new_version_id,
            ).new_version_id

        writer.on_call = edit_meanwhile
        accepted = self.rewrite("market", "chapter", "rewrite-6", edited.new_version_id)
        detail = run_until_terminal(self.orchestration, accepted.job_id)
        self.assertEqual((detail.status, detail.error.code, writer.calls),
                         ("FAILED", "REPORT_VERSION_CONFLICT", ["market"]))
        self.assertEqual(detail.error.details, {"current_version_id": newer["version"]})
        self.assertIsNone(detail.result_version_id)
        self.assertEqual(self.store.get_report(self.report_id).current_version_id,
                         newer["version"])
        self.assertEqual(self.version_count(), 3)

    def test_rewrite_failure_keeps_the_base_and_the_retry_stays_a_rewrite(self):
        self.use(FailingWriter("market"))
        accepted = self.rewrite("market", "chapter", "rewrite-7")
        detail = run_until_terminal(self.orchestration, accepted.job_id)
        self.assertEqual((detail.status, detail.error.code, detail.result_version_id),
                         ("FAILED", "MODEL_UNAVAILABLE", None))
        # Chapters outside the scope are not reported as skipped.
        self.assertEqual(
            [(c.chapter_id, c.status) for c in detail.chapters if c.status != "SUCCEEDED"],
            [("market", "FAILED")],
        )
        self.assertEqual(self.store.get_report(self.report_id).current_version_id, self.v1)
        self.assertEqual(self.version_count(), 1)
        writer = self.use(RewritingWriter("market"))
        retry = self.orchestration.retry_job(accepted.job_id, "retry-1")
        job = self.store.get_job(retry.job_id)
        self.assertEqual(
            (job.base_version_id, job.rewrite_scope, job.target_chapter_id,
             job.previous_job_id),
            (self.v1, "chapter", "market", accepted.job_id),
        )
        final = run_until_terminal(self.orchestration, retry.job_id)
        self.assertEqual((final.status, writer.calls),
                         ("COMPLETED_WITH_WARNINGS", ["market"]))
        self.assertEqual(self.store.get_report(self.report_id).current_version_id,
                         final.result_version_id)

    def test_rewrite_waits_for_earlier_jobs_and_survives_cancellation(self):
        first = self.rewrite("market", "chapter", "rewrite-8")
        with self.assertRaises(ServiceError) as error:
            self.rewrite("trend", "chapter", "rewrite-9")
        self.assertEqual(error.exception.error.code, "INVALID_JOB_STATE")
        self.assertEqual(self.store.get_report(self.report_id).latest_job_id, first.job_id)
        self.orchestration.cancel_job(first.job_id)
        self.assertEqual(self.store.get_report(self.report_id).job_status, "CANCELLED")
        second = self.rewrite("trend", "chapter", "rewrite-9")
        self.assertEqual(self.store.get_report(self.report_id).latest_job_id,
                         second.job_id)
        # The cancelled job is never picked up; the new one builds on the same base.
        detail = run_until_terminal(self.orchestration, second.job_id)
        self.assertEqual(detail.status, "COMPLETED", detail.error)
        self.assertEqual(self.store.get_report(self.report_id).current_version_id,
                         detail.result_version_id)
        final = self.store.get_version(self.report_id, detail.result_version_id)
        self.assertEqual((final.parent_version_id, final.exportable), (self.v1, True))


if __name__ == "__main__":
    unittest.main()
