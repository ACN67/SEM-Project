"""Exercise the W5 fixture Knowledge through generation and quality."""
from __future__ import annotations

from datetime import datetime, timezone
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from PIL import Image
from docx import Document

from backend.app.contracts import models as m
from backend.app.contracts.services import ServiceError
from backend.app.contracts.validation import check_snapshot
from backend.app.generation import GenerationService
from backend.app.export.word import render_docx
from backend.app.orchestration import FixedWriter
from backend.app.quality import QualityService, render_chart_png
from orchestration_helpers import build_stack, run_until_terminal
from w5_fixture_knowledge import W5FixtureKnowledge


class W5FixtureKnowledgeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.knowledge = W5FixtureKnowledge()

    def test_retrieve_and_get_metrics_are_scoped_by_case_versions(self):
        versions = self.knowledge.source_version_ids("R01")
        filters = m.Filters(as_of=self.knowledge.cases["R01"]["request"]["as_of"])
        evidences = self.knowledge.retrieve("R01", filters, 50, versions)
        metrics = self.knowledge.get_metrics(filters, versions)

        self.assertEqual(len(evidences), 4)
        self.assertEqual(
            {item.metric_id for item in metrics},
            {
                "r01-cn-nev-sales-2022",
                "r01-cn-nev-sales-2023",
                "r01-cn-nev-sales-2024",
            },
        )
        self.assertTrue(all(item.indicator == "sales" for item in metrics))
        self.assertTrue(all(item.source_evidence_ids for item in metrics))
        self.assertTrue(
            any(isinstance(item.locator, m.Word) for item in evidences)
        )
        web = next(item for item in evidences if isinstance(item.locator, m.Word))
        self.assertIsNotNone(web.source_url)
        self.assertEqual(web.locator.section_path[0], "网页快照")

    def test_metrics_respect_evidence_date_and_industry(self):
        versions = self.knowledge.source_version_ids("R01")
        self.assertEqual(self.knowledge.get_metrics(m.Filters(as_of="2023-01-11"), versions), [])
        self.assertEqual(len(self.knowledge.get_metrics(m.Filters(as_of="2023-01-12"), versions)), 1)
        self.assertEqual(self.knowledge.get_metrics(m.Filters(industries=["unrelated"]), versions), [])

    def test_german_market_includes_reviewed_eu_policy_and_registration_sources(self):
        versions = self.knowledge.source_version_ids("R05")
        filters = m.Filters(regions=["德国"], industries=["新能源汽车"], as_of="2025-01-06")
        def evidence_ids(filters, versions):
            return {e.evidence_id for e in self.knowledge.retrieve("德国", filters, 50, versions)}

        case = self.knowledge.cases["R05"]
        self.assertEqual(evidence_ids(filters, versions), set(case["evidence_keys"]))
        self.assertEqual({m.metric_id for m in self.knowledge.get_metrics(filters, versions)},
                         set(case["metric_record_ids"]))
        for updates in ({"regions": ["中国"]}, {"industries": ["钢铁"]}):
            scoped = filters.model_copy(update=updates)
            self.assertFalse(evidence_ids(scoped, versions))
            self.assertFalse(self.knowledge.get_metrics(scoped, versions))
        earlier = m.Filters(regions=["德国"], industries=["新能源汽车"], as_of="2025-01-05")
        self.assertNotIn("EV-R05-KBA-XLSX-AL488", evidence_ids(earlier, versions))
        self.assertEqual([m.period for m in self.knowledge.get_metrics(earlier, versions)], ["2023"])
        policy_only = [self.knowledge.evidence_records["EV-R05-EU-ANTISUBSIDY"]["document_version_id"]]
        self.assertEqual(evidence_ids(filters, policy_only), {"EV-R05-EU-ANTISUBSIDY"})
        self.assertFalse(self.knowledge.get_metrics(filters, policy_only))

    def test_chapter_filters_keep_company_disclosures_and_local_capability(self):
        versions = [r["document_version_id"] for r in self.knowledge.evidence_records.values()]
        filters = m.Filters(regions=["中国"], industries=["新能源汽车"], entity_ids=["saic"])
        evidence = self.knowledge.retrieve("新能源汽车", filters, 10, versions)
        self.assertEqual({e.evidence_id for e in evidence},
                         {"EV-R02-SAIC-2023-P13", "EV-R02-SAIC-2024-P13"})
        self.assertEqual({m.entity_id for m in self.knowledge.get_metrics(filters, versions)}, {"saic"})
        local = m.Filters(regions=["合肥"], industries=["新能源汽车"], as_of="2024-12-31")
        self.assertEqual({e.evidence_id for e in self.knowledge.retrieve("合肥", local, 10, versions)},
                         set(self.knowledge.cases["R04"]["evidence_keys"]))

    def test_filters_unknown_versions_and_ingest_are_explicit(self):
        filters = m.Filters(indicators=["rd_investment"])
        versions = self.knowledge.source_version_ids("R02")
        metrics = self.knowledge.get_metrics(filters, versions)
        self.assertEqual(len(metrics), 4)
        self.assertTrue(all(item.indicator == "rd_investment" for item in metrics))

        self.assertEqual(self.knowledge.retrieve("R01", filters, 10, []), [])
        self.assertEqual(self.knowledge.get_metrics(filters, []), [])
        with self.assertRaises(ServiceError) as error:
            self.knowledge.ingest_document(
                __file__,
                m.Metadata(
                    title="fixture",
                    publisher="fixture",
                    published_at="2026-11-26",
                ),
            )
        self.assertEqual(error.exception.error.code, "FIXTURE_READ_ONLY")


class W5EndToEndFixtureTests(unittest.TestCase):
    def setUp(self):
        self.knowledge = W5FixtureKnowledge()
        self.context = self.knowledge.case_context("R01")
        self.quality = QualityService()

    def test_r05_six_chapters_reach_exportable_snapshot(self):
        with TemporaryDirectory() as directory:
            writer = Mock(wraps=FixedWriter())
            stack = build_stack(Path(directory), writer=writer)
            accepted = stack.orchestration.schedule_report(self.knowledge.cases["R05"]["request"], "r05")
            detail = run_until_terminal(stack.orchestration, accepted.job_id)
            self.assertEqual(detail.status, "COMPLETED", detail.error)
            self.assertEqual({c.chapter_id for c in detail.chapters if c.status == "SUCCEEDED"},
                             {"scope", "market", "policy", "risk", "entry", "summary"})
            self.assertEqual(writer.complete.call_count, 6)
            for call in writer.complete.call_args_list:
                package = json.loads(call.args[1])
                self.assertEqual({e["evidence_id"] for e in package["evidences"]},
                                 set(self.knowledge.cases["R05"]["evidence_keys"]))
                self.assertEqual({m["metric_id"] for m in package["metrics"] if not m["formula_id"]},
                                 set(self.knowledge.cases["R05"]["metric_record_ids"]))
            document = stack.store.get_version(accepted.report_id, detail.result_version_id)
            self.assertTrue(document.exportable)
            self.assertEqual(document.template_ref.version, 2)
            chart, = document.charts
            self.assertEqual((chart.chapter_id, chart.type, chart.unit), ("market", "bar", "辆"))
            self.assertEqual(set(chart.source_metric_ids), set(self.knowledge.cases["R05"]["metric_record_ids"]))
            self.assertEqual(document.quality.issues, [])
            self.assertEqual({e.evidence_id for e in document.evidences},
                             set(self.knowledge.cases["R05"]["evidence_keys"]))
            check_snapshot(document)

    def test_comparison_and_prosperity_v2_charts_and_captions(self):
        for case in ("R02", "R03"):
            with self.subTest(case=case), TemporaryDirectory() as directory:
                root = Path(directory)
                stack = build_stack(root)
                accepted = stack.orchestration.schedule_report(self.knowledge.cases[case]["request"], case)
                detail = run_until_terminal(stack.orchestration, accepted.job_id)
                self.assertEqual(detail.status, "COMPLETED", detail.error)
                report = stack.store.get_version(accepted.report_id, detail.result_version_id)
                self.assertEqual(report.template_ref.version, 2)
                charts = {chart.chapter_id: chart for chart in report.charts}
                if case == "R02":
                    chart = charts["operations"]
                    self.assertEqual((chart.type, chart.unit), ("bar", "亿元"))
                    self.assertEqual(set(chart.source_metric_ids), set(self.knowledge.cases[case]["metric_record_ids"]))
                    self.assertEqual(len({point.series for point in chart.data}), 2)
                else:
                    chart = charts["change"]
                    self.assertEqual((chart.type, chart.unit), ("bar", "%"))
                    rates = {metric.metric_id: metric for metric in report.metrics if metric.formula_id == "yoy_pct"}
                    self.assertEqual([rates[key].period for key in chart.source_metric_ids],
                                     [f"2024-Q{quarter}" for quarter in range(1, 5)])
                    self.assertTrue(all("-Q" in point.label for point in charts["quarterly"].data))

                docx = Document(BytesIO(render_docx(report, asset_resolver=lambda version, asset:
                    (root / "assets" / version / f"{asset}.png").read_bytes())))
                text = [paragraph.text for paragraph in docx.paragraphs]
                expected_order = ["operations"] if case == "R02" else ["quarterly", "change"]
                for number, chapter_id in enumerate(expected_order, 1):
                    chart = charts[chapter_id]
                    index = text.index(f"图 {number}  {chart.title}（单位：{chart.unit}）")
                    self.assertIn("w:drawing", docx.paragraphs[index - 1]._p.xml)
                    self.assertTrue(text[index + 1].startswith("来源：["))
                callout = docx.paragraphs[text.index("摘要") + 1]._p
                self.assertEqual(callout.xpath("./w:pPr/w:pBdr/w:left/@w:sz"), ["24"])
                self.assertEqual(callout.xpath("./w:pPr/w:shd/@w:fill"), ["F4F8FB"])

    def _model_output(self) -> str:
        raw_ids = [
            "r01-cn-nev-sales-2022",
            "r01-cn-nev-sales-2023",
            "r01-cn-nev-sales-2024",
        ]
        yoy_id = "yoy:r01-cn-nev-sales-2024"
        metric = next(item for item in self.context.metrics if item.metric_id == yoy_id)
        return json.dumps(
            {
                "chapter_id": self.context.task.chapter_id,
                "title": self.context.task.title,
                "blocks": [
                    {
                        "type": "paragraph",
                        "block_id": "b_text",
                        "text": "2024年中国新能源汽车销量同比增长35.50%。",
                        "evidence_ids": metric.source_evidence_ids,
                        "metric_ids": [yoy_id],
                    },
                    {
                        "type": "chart_ref",
                        "block_id": "b_chart",
                        "chart_id": "placeholder",
                    },
                ],
                "summary": "中国新能源汽车销量持续增长。",
                "fact_candidates": [],
                "chart_requests": [
                    {
                        "chart_id": "placeholder",
                        "block_id": "b_chart",
                        "title": "中国新能源汽车销量趋势",
                        "type": "line",
                        "source_metric_ids": raw_ids,
                    }
                ],
                "missing_evidence": [],
            },
            ensure_ascii=False,
        )

    def test_metrics_generation_quality_chart_and_report(self):
        writer = Mock()
        writer.complete.return_value = self._model_output()
        chapter = GenerationService(writer).generate_chapter(self.context)

        chapter_quality = self.quality.validate_chapter(
            chapter,
            self.context.evidences,
            self.context.metrics,
        )
        self.assertEqual(chapter_quality.issues, [])

        charts = self.quality.build_charts(
            chapter.chapter_id,
            self.context.metrics,
            chapter.chart_requests,
        )
        self.assertEqual(charts.issues, [])
        self.assertEqual(len(charts.charts), 1)
        chart = charts.charts[0]
        png = render_chart_png(chart)
        with Image.open(BytesIO(png)) as image:
            self.assertEqual(image.format, "PNG")
            self.assertEqual(image.size, (1200, 720))

        initial_quality = m.QualitySummary(rules=[], issues=[])
        document = m.ReportDocument(
            run_id=self.context.run_id,
            spec=self.context.spec,
            template_ref=self.context.template_ref,
            source_version_ids=self.context.source_version_ids,
            facts_version=self.context.facts_version,
            facts=[],
            version_id="v_w5_fixture",
            parent_version_id=None,
            created_at=datetime(2026, 11, 26, tzinfo=timezone.utc),
            stale_chapter_ids=[],
            exportable=False,
            report_id="report_w5_fixture",
            schema_version="1.0",
            layout_version="1",
            model_id="fixture",
            outline=m.Outline(chapters=[self.context.task]),
            chapters=[chapter],
            evidences=self.context.evidences,
            metrics=self.context.metrics,
            charts=charts.charts,
            quality=initial_quality,
        )
        report_quality = self.quality.validate_report(document)
        self.assertEqual(report_quality.issues, [])
        document.quality = report_quality
        document.exportable = True
        check_snapshot(document)


if __name__ == "__main__":
    unittest.main()
