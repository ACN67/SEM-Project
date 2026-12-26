"""Round 2 regressions against the actual seed and frozen report contracts."""

import hashlib
from io import BytesIO
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from docx import Document
from PIL import Image, ImageDraw

from backend.app.contracts import models as m
from backend.app.export.citations import Citations
from backend.app.export.word import render_docx
from backend.app.generation.service import GenerationService
from backend.app.knowledge.retrieval import refine_hits
from backend.app.knowledge.tabular import parse_tabular
from backend.app.knowledge.text import parse_text
from backend.app.orchestration.fallback import FixedWriter
from backend.app.quality.charts import build_charts
from backend.app.quality.common import display_value
from backend.app.quality.metrics import calculate_metrics
from backend.app.quality.render import render_chart_png
from backend.app.quality.validation import validate_chapter
from quality_helpers import chapter, evidence, metric, paragraph, task
from test_export_evidence import snapshot

SEED = Path("data/knowledge_seed")
DOCS = json.loads((SEED / "manifest.json").read_text("utf8"))["documents"]


def source(item):
    path = SEED / item["file"]
    record = m.DocumentRecord(
        **item["metadata"],
        document_id=path.stem,
        document_version_id=path.stem,
        ingest_status="READY",
        error=None,
    )
    return path, record


class RoundTwo(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = []
        for item in DOCS:
            if "sha256" in item:
                path, record = source(item)
                cls.rows.extend(parse_tabular(path, path.name, record))
        cls.nev = [row for row in cls.rows if row.evidence.document_id[:2] in {"16", "17", "18", "54", "55"}]

    def test_hashes_and_row_sources(self):
        for item in DOCS:
            if "sha256" in item:
                data = (SEED / item["file"]).read_bytes()
                self.assertEqual(len(data), item["size_bytes"])
                self.assertEqual(hashlib.sha256(data).hexdigest(), item["sha256"])
        reports = {"byd": "2025-03-25/1222881496.PDF", "saic": "2025-04-30/1223418977.PDF"}
        annual = {}
        for row in self.rows:
            ev, x = row.evidence, row.metric
            if x.entity_id:
                self.assertIn({"byd": "比亚迪", "saic": "上汽集团"}.get(x.entity_id, x.entity_id), ev.title)
                self.assertIn(str(ev.published_at), ev.source_url)
                if x.entity_id in reports:
                    self.assertTrue(ev.source_url.endswith(reports[x.entity_id]))
            elif x.granularity == "year":
                self.assertEqual(ev.title, x.period + "年12月汽车工业经济运行情况")
                annual[x.period] = ev.source_url
        self.assertEqual(len(set(annual.values())), 4)

    def test_disclosures_win_only_with_matching_scope(self):
        raw = [r.metric for r in self.nev]
        result = calculate_metrics(raw, task(required_metrics=["sales", "nev_exports"]))
        self.assertEqual(
            [x.value for x in result.metrics if x.indicator.endswith("_official_yoy")],
            ["93.4", "37.9", "35.5", "77.6", "6.7"],
        )
        self.assertFalse(any(x.formula_id and x.granularity == "year" for x in result.metrics))
        other = [
            x.model_copy(update={"scope": "其他"}) if x.indicator.endswith("_official_yoy") else x
            for x in raw
        ]
        self.assertIn("95.60%", [display_value(x) for x in calculate_metrics(other, task()).metrics])

    def test_seed_charts_and_labels(self):
        spec = m.Industry.model_validate_json(Path("templates/examples/industry_analysis.json").read_bytes())
        sections = json.loads(Path("templates/content/industry_analysis_v1/1.json").read_text("utf8"))[
            "sections"
        ]
        seen = {}
        for section in sections:
            if not section["desired_chart"]:
                continue
            current = m.Task.model_validate(section)
            metrics = calculate_metrics([r.metric for r in self.nev], current).metrics
            context = m.ChapterInput(
                run_id="run",
                spec=spec,
                template_ref={"template_id": spec.template_id, "version": 1},
                source_version_ids=sorted({r.evidence.document_version_id for r in self.nev}),
                facts_version="v",
                facts=[],
                task=current,
                predecessors=[
                    m.Summary(chapter_id=k, text="前章", metric_ids=[], evidence_ids=[])
                    for k in current.depends_on
                ],
                evidences=[r.evidence for r in self.nev],
                metrics=metrics,
                gaps=[],
            )
            output = GenerationService(FixedWriter()).generate_chapter(context)
            (chart,) = build_charts(current.chapter_id, metrics, output.chart_requests).charts
            labels = {}
            original = ImageDraw.ImageDraw.text

            def capture(draw, xy, text, *args, **kwargs):
                labels[text] = xy
                return original(draw, xy, text, *args, **kwargs)

            with patch.object(ImageDraw.ImageDraw, "text", capture):
                png = render_chart_png(chart)
            with Image.open(BytesIO(png)) as image:
                seen[current.chapter_id] = (chart.type, len(chart.data), image.info["display-unit"])
            self.assertFalse(any("sales" in label or "rd_" in label for label in labels))
            if current.chapter_id == "market":
                self.assertIn("750", labels)
                self.assertIn("1,286.6", labels)
                self.assertGreater(labels["688.7"][0], labels["0"][0] + 80)
            elif current.chapter_id == "competition":
                self.assertTrue(
                    all(any(name in label for label in labels) for name in ("上汽集团", "比亚迪"))
                )
                self.assertIn("427.21", labels)
            else:
                self.assertIn("31.78", labels)
                self.assertIn("41.31", labels)
        self.assertEqual(
            seen,
            {"market": ("line", 3, "万辆"), "competition": ("bar", 4, "万辆"), "trend": ("line", 4, "%")},
        )

    def test_actual_document_expansion(self):
        for number, query, expected in (("33", "政策", {103, 104}), ("07", "动力电池", {17, 20})):
            path, record = source(next(item for item in DOCS if item["file"][6:8] == number))
            rows = parse_text(path, path.name, record).evidences
            noise = rows[0].model_copy(update={"excerpt": r"城乡建设、环境保护\节能与资源综合利用"})
            hits = refine_hits(
                query, {e.evidence_id: e for e in [*rows, noise]}, [(noise.evidence_id, 0.9)], 4
            )
            self.assertNotIn(noise.evidence_id, [item.evidence_id for item in hits])
            self.assertTrue(
                expected <= {getattr(item.locator, "page", None) or item.locator.paragraph for item in hits}
            )

    def test_units_sign_and_header_validation(self):
        for value, unit, shown, display, bad in [
            ("4272145", "辆", "427.21", "万辆", "427.22"),
            ("12866000", "辆", "1,286.6", "万辆", "1286.61"),
            ("54160964000", "元", "541.61", "亿元", "541.60"),
            ("21813090045.30", "元", "218.13", "亿元", "218.14"),
            ("1234500", "元", "123.45", "万元", "123.46"),
            ("-0.909", "%", "-0.91", "%", "0.91"),
        ]:
            item = metric(value=value, unit=unit)
            for raw, valid in ((shown, True), (bad, False)):
                prose = "同比下降 0.91%" if raw == "-0.91" else raw + " " + display
                table = m.Table(
                    type="table",
                    block_id="t",
                    columns=[f"指标（{display}）"],
                    rows=[[m.Cell(text=raw, metric_ids=["m1"], evidence_ids=["ev1"])]],
                )
                result = validate_chapter(
                    chapter(blocks=[paragraph(text=prose), table]), [evidence()], [item]
                )
                self.assertEqual(
                    [x.code for x in result.issues], [] if valid else ["METRIC_VALUE_MISMATCH"] * 2
                )

    def test_grouped_locators_and_formal_table(self):
        snap = snapshot()
        for row in snap.evidences:
            row.source_url = "https://example.org/report"
        snap.evidences[0].locator = m.Csv(kind="csv", row=2, column="raw_value")
        refs = Citations(snap)
        self.assertEqual(refs.markers(metric_ids=["derived"]), "[1]")
        (entry,) = refs.entries()
        self.assertIn("PDF 第 13 页", entry)
        self.assertIn("第 2 行", entry)
        self.assertNotIn("raw_value", entry)
        table = snap.chapters[0].blocks[-1]
        table.columns = ["企业名称", "数值（辆）"]
        table.rows[0][0].evidence_ids = ["ev1"]
        table.rows[0][1].text = "240 辆"
        doc = Document(BytesIO(render_docx(snap, asset_resolver=lambda *_: render_chart_png(snap.charts[0]))))
        self.assertEqual([cell.text for cell in doc.tables[0].rows[1].cells], ["合计", "240[1]"])
