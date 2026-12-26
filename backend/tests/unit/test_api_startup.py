from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from backend.app.main import _build_services, create_app
from backend.app.config import Settings
from backend.app.export.pdf import PdfConverter
class StartupTests(unittest.TestCase):
    def test_default_wiring_starts(self):
        from fastapi.testclient import TestClient
        with TemporaryDirectory() as root:
            app=create_app(Settings.from_env({'RUNTIME_DIR':root}),start_worker=False)
            with TestClient(app) as client:
                self.assertEqual(client.get('/api/v1/templates').status_code,200)

    def test_budget_configuration_rejects_invalid_values(self):
        for key,values in [('PER_CALL_RESERVE_CNY',['-1','0','NaN','Infinity','oops']),('BUDGET_CNY',['-1','NaN','Infinity','oops'])]:
            for value in values:
                with self.subTest(key=key,value=value),self.assertRaises(ValueError):
                    Settings.from_env({key:value})
        self.assertEqual(Settings.from_env({'BUDGET_CNY':'0','PER_CALL_RESERVE_CNY':'0.01'}).budget_cny,0)

    def test_chapter_concurrency_configuration(self):
        self.assertEqual(Settings.from_env({}).chapter_concurrency, 2)
        with TemporaryDirectory() as root:
            for value in (1, 2, 3):
                with self.subTest(value=value):
                    settings = Settings.from_env({"CHAPTER_CONCURRENCY": str(value), "RUNTIME_DIR": root})
                    self.assertEqual(settings.chapter_concurrency, value)
                    self.assertEqual(_build_services(settings).orchestration.max_parallel_chapters, value)
        for value in ("0", "4", "-1", "abc", "1.5"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                Settings.from_env({"CHAPTER_CONCURRENCY": value})

    def test_pdf_configuration(self):
        self.assertIsNone(Settings.from_env({"LIBREOFFICE_BIN": " "}).libreoffice_bin)
        self.assertEqual(Settings.from_env({}).pdf_convert_timeout_seconds, 90.0)
        settings = Settings.from_env({
            "LIBREOFFICE_BIN": "tools/soffice", "PDF_CONVERT_TIMEOUT_SECONDS": "3.5",
        })
        self.assertEqual(settings.libreoffice_bin, Path("tools/soffice"))
        self.assertEqual(settings.pdf_convert_timeout_seconds, 3.5)
        for timeout in ("0", "-1", "NaN", "inf", "-inf", "", "oops"):
            with self.subTest(timeout=timeout), self.assertRaises(ValueError):
                Settings.from_env({"PDF_CONVERT_TIMEOUT_SECONDS": timeout})

    def test_explicit_converter_skips_discovery_even_if_missing(self):
        with TemporaryDirectory() as root, patch("backend.app.export.pdf.discover_libreoffice") as discover:
            executable = Path(root) / "missing"
            settings = Settings.from_env({"RUNTIME_DIR": root, "LIBREOFFICE_BIN": str(executable),
                                          "PDF_CONVERT_TIMEOUT_SECONDS": "7.5"})
            converter = _build_services(settings).orchestration.export.converter
            discover.assert_not_called()
            self.assertIsInstance(converter, PdfConverter)
            self.assertEqual((converter.executable, converter.timeout), (executable, 7.5))

    def test_converter_discovery_wiring(self):
        with TemporaryDirectory() as root, patch.dict("os.environ", {"ProgramFiles": root, "ProgramFiles(x86)": root}):
            settings = Settings.from_env({"RUNTIME_DIR": root})
            for name in ("soffice", "libreoffice", None):
                executable = Path(root) / (name or "absent")
                def which(command):
                    return str(executable) if command == name else None
                with self.subTest(name=name), patch("backend.app.export.pdf.shutil.which", side_effect=which):
                    converter = _build_services(settings).orchestration.export.converter
                    if name is None:
                        self.assertIsNone(converter)
                    else:
                        self.assertIsInstance(converter, PdfConverter)
                        self.assertEqual((converter.executable, converter.timeout), (executable, 90.0))

    def test_model_reasoning_and_timeout_configuration(self):
        defaults = Settings.from_env({})
        self.assertIsNone(defaults.model_reasoning_effort)
        self.assertEqual(defaults.model_timeout_seconds, 60.0)
        custom = Settings.from_env({"MODEL_REASONING_EFFORT": "high", "MODEL_TIMEOUT_SECONDS": "180"})
        self.assertEqual((custom.model_reasoning_effort, custom.model_timeout_seconds), ("high", 180.0))
        for bad in ("xhigh", "invalid"):
            with self.subTest(effort=bad), self.assertRaises(ValueError):
                Settings.from_env({"MODEL_REASONING_EFFORT": bad})
        for timeout in ("0", "-5", "NaN", "inf", "oops"):
            with self.subTest(timeout=timeout), self.assertRaises(ValueError):
                Settings.from_env({"MODEL_TIMEOUT_SECONDS": timeout})

    def test_connect_from_url_unquotes_credentials(self):
        from backend.app.database.mysql import connect_from_url
        with patch("backend.app.database.mysql.pymysql.connect") as connect:
            connect_from_url("mysql://user%401:p%40ss%23word@127.0.0.1:3306/sem_db")()
            kwargs = connect.call_args.kwargs
            self.assertEqual((kwargs["user"], kwargs["password"], kwargs["database"]),
                             ("user@1", "p@ss#word", "sem_db"))
