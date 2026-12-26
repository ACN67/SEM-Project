from pathlib import Path
from tempfile import TemporaryDirectory
from datetime import date
import csv
import unittest
from openpyxl import Workbook
from backend.app.contracts.models import DocumentRecord
from backend.app.knowledge.tabular import COLUMNS, parse_tabular
from backend.app.contracts.services import ServiceError

class TabularTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "original"
        self.record = DocumentRecord(document_id="doc", document_version_id="version",
            title="test", publisher="publisher", published_at=date(2024,1,1),
            ingest_status="QUEUED", error=None)
        self.row = ["sales","Sales","A","2024","year","CN","retail","1.20","万辆","10000","辆",""]

    def test_csv_bom_and_missing_zero(self):
        with self.path.open("w", encoding="utf-8-sig", newline="") as file:
            writer = csv.writer(file)
            writer.writerow(COLUMNS)
            for entity, raw in [("A","1.20"),("B","0"),("C","—")]:
                row = self.row.copy()
                row[2], row[7] = entity, raw
                writer.writerow(row)
        output = parse_tabular(self.path, "source.csv", self.record)
        self.assertEqual([x.metric.value for x in output], ["12000","0",None])
        self.assertEqual(output[0].evidence.locator.row, 2)
        self.assertEqual(output, parse_tabular(self.path, "source.csv", self.record))

    def test_partial_xlsx_source_overrides(self):
        book = Workbook()
        book.active.append([*COLUMNS, "source_url", "title", "source_org", "published_at"])
        book.active.append([*self.row, "https://example.org/annual", " ", "机构", date(2025,4,30)])
        book.save(self.path)
        observation, = parse_tabular(self.path, "source.xlsx", self.record)
        self.assertEqual(observation.evidence.publisher, "机构")
        self.assertEqual(observation.evidence.title, self.record.title)
        self.assertEqual(observation.evidence.source_url, "https://example.org/annual")
        self.assertEqual(observation.evidence.published_at, date(2025,4,30))
        self.assertEqual(observation.metric.value, "12000")

    def test_xlsx_without_cached_formula(self):
        book = Workbook()
        sheet = book.active
        sheet.title = "Source"
        sheet.append(COLUMNS)
        row = self.row.copy()
        row[7] = "=1+2"
        sheet.append(row)
        book.save(self.path)
        observation = parse_tabular(self.path, "source.xlsx", self.record)[0]
        self.assertIsNone(observation.metric.value)
        self.assertEqual(observation.evidence.locator.cells, "H2")

    def test_conflicting_rows_fail(self):
        with self.path.open("w", encoding="utf-8", newline="") as file:
            writer = csv.writer(file)
            writer.writerow(COLUMNS)
            writer.writerows([self.row,self.row])
        with self.assertRaises(ServiceError):
            parse_tabular(self.path, "source.csv", self.record)


    def test_currency_and_exact_decimal(self):
        from backend.app.knowledge.tabular import _observation
        from backend.app.contracts.models import Csv
        row = dict(zip(COLUMNS, self.row))
        locator = Csv(kind="csv", row=2, column="raw_value")
        row.update(raw_unit="亿元", unit="亿元", multiplier="1", currency="")
        with self.assertRaises(ValueError):
            _observation(self.record,row,locator,"source",None)
        row.update(currency="CNY",unit="元",multiplier="100000000",
                   raw_value="12345678901234567890123456789.123456789")
        metric = _observation(self.record,row,locator,"source",None).metric
        self.assertEqual(metric.value,"1234567890123456789012345678912345678.9")
        self.assertEqual(metric.currency,"CNY")
