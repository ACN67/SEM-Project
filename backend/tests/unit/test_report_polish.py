"""Regression coverage for retrieval, citations, chart axes and DOCX layout."""
from decimal import Decimal
from io import BytesIO
from pathlib import Path
import unittest
from unittest.mock import Mock

from docx import Document
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH

from backend.app.config import Settings
from backend.app.contracts import models as m
from backend.app.export.citations import Citations
from backend.app.export.word import render_docx
from backend.app.orchestration.service import OrchestrationService
from backend.app.quality.render import _axis_ticks, render_chart_png
from backend.tests.unit.test_export_evidence import snapshot


class RetrievalTests(unittest.TestCase):
    def setUp(self):
        self.knowledge = Mock()
        self.service = OrchestrationService(
            Mock(), Mock(), self.knowledge, Mock(), Mock(), Mock(), runtime_root=Path("."),
        )
        self.base = snapshot().evidences[0]

    def hit(self, number, document="a", text="政策要求企业按年度公开披露各地区的销量及同比增速，并单独说明统计口径发生的变化。"):
        return self.base.model_copy(update={
            "evidence_id": f"e{number}", "document_version_id": document, "excerpt": text,
        })

    def search(self, limit, terms, results):
        self.service.top_k = limit
        self.knowledge.retrieve.side_effect = results
        hits = self.service._retrieve_union(terms, m.Filters(), ["a", "b"], fallback_terms=("industry", "region"))
        return [hit.evidence_id for hit in hits]

    def test_full_title_still_queries_all_questions_and_fuses_repeated_hits(self):
        self.assertEqual(Settings.from_env({}).top_k, 15)
        self.assertEqual(self.service.top_k, 15)
        terms = ["title", "question one", "question two"]
        ids = self.search(2, terms, [
            [self.hit(1), self.hit(2)], [self.hit(3), self.hit(2)], [self.hit(3)],
        ])
        self.assertEqual([call.args[0] for call in self.knowledge.retrieve.call_args_list], terms)
        self.assertEqual(ids, ["e3", "e2"])

    def test_paragraph_beats_short_heading_and_long_contents(self):
        ids = self.search(3, ["title"], [[
            self.hit(1, text="第一章"), self.hit(2, text="目录" + "行业发展趋势……12" * 5), self.hit(3),
        ]])
        self.assertEqual(ids[0], "e3")

    def test_soft_cap_promotes_a_second_document_and_backfills(self):
        hits = [self.hit(i) for i in range(6)]
        self.assertEqual(self.search(6, ["title"], [hits]), [f"e{i}" for i in range(6)])
        ids = self.search(6, ["title", "question"], [hits, [self.hit(0), self.hit(1), self.hit(2),
                                                            self.hit(3), self.hit(4), self.hit(6, "b")]])
        self.assertEqual(ids, ["e0", "e1", "e2", "e3", "e6", "e4"])

    def test_sparse_fallback_stops_when_full(self):
        self.assertEqual(self.search(2, ["title"], [[self.hit(1)], [self.hit(2)]]), ["e1", "e2"])
        self.assertEqual(self.knowledge.retrieve.call_args.args[0], "industry")


class ReportLayoutTests(unittest.TestCase):
    def test_sorted_ranges_preserve_every_bibliography_entry(self):
        snap = snapshot()
        snap.evidences.extend(snap.evidences[0].model_copy(update={"evidence_id": f"ev{i}", "document_id": f"doc{i}"}) for i in range(3, 10))
        citations = Citations(snap)
        self.assertEqual(citations.markers(), "")
        self.assertEqual(citations.markers(metric_ids=["derived"]), "[1,2]")
        self.assertEqual(citations.markers([e.evidence_id for e in snap.evidences]), "[1‑9]")
        self.assertEqual(citations.markers(["ev9", "ev7", "ev3", "ev3"], ["derived"]), "[1‑3,7,9]")
        self.assertEqual(len(list(citations.entries())), 9)

    def test_mixed_cells_long_rows_and_chart_crop(self):
        snap = snapshot()
        table = snap.chapters[0].blocks[-1]
        for value in ("54,160,964,000.00 元", "-0.91%", "—", "说明" * 131):
            table.rows.append([m.Cell(text=text, evidence_ids=[], metric_ids=[]) for text in ("项目", value)])
        png = render_chart_png(snap.charts[0])
        doc = Document(BytesIO(render_docx(snap, asset_resolver=lambda *_: png)))
        self.assertIn("a:srcRect", doc.element.xml)
        rows = doc.tables[0].rows
        self.assertEqual(rows[0].cells[1].paragraphs[0].alignment, WD_ALIGN_PARAGRAPH.CENTER)
        for row in rows[1:-1]:
            cell = row.cells[1]
            self.assertEqual(cell.paragraphs[0].alignment, WD_ALIGN_PARAGRAPH.RIGHT)
            self.assertIn("w:tcMar", cell._tc.xml)
            self.assertIn("w:cantSplit", row._tr.xml)
        self.assertNotIn("w:cantSplit", rows[-1]._tr.xml)
        self.assertEqual(rows[-1].cells[1].vertical_alignment, WD_CELL_VERTICAL_ALIGNMENT.TOP)

    def test_rounded_ticks_cover_large_and_signed_ranges(self):
        self.assertEqual(_axis_ticks(Decimal(0), Decimal(14924400)), list(range(0, 15000001, 2500000)))
        self.assertEqual(_axis_ticks(Decimal("-6.6"), Decimal("6.6")),
                         [Decimal("2.5") * i for i in range(-3, 4)])
