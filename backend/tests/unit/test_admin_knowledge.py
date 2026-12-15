"""Admin KB HTTP workflows, without external DNS, model or HTTP calls."""

from io import BytesIO
import os
import socket
import tempfile
import unittest
from unittest.mock import Mock, patch

from docx import Document
from fastapi.testclient import TestClient

from backend.app.config import Settings
from backend.app.main import create_app

ROOT = "/api/v1"
KB = ROOT + "/admin/knowledge"
SESSION = ROOT + "/admin/session"
SITE = "https://www.miit.gov.cn"
META = '{"title":"资料","publisher":"机构","published_at":"2025-01-01"}'


def addresses(host, port, **kwargs):
    return [
        (
            socket.AF_INET,
            socket.SOCK_STREAM,
            6,
            "",
            (host if host[0].isdigit() else "93.184.216.34", port),
        )
    ]


class AdminKnowledgeTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        settings = Settings.from_env({"RUNTIME_DIR": tmp, "ADMIN_CREDENTIAL": "secret"})
        app = create_app(settings, start_worker=False)
        self.client = self.enterContext(TestClient(app))
        self.service = app.state.services.admin_knowledge
        self.fetch = self.service.http_fetcher = Mock(
            return_value=("text/html", b"<p>content</p>")
        )
        self.dns = self.enterContext(patch("socket.getaddrinfo", side_effect=addresses))
        self.enterContext(patch.dict(os.environ, KB_SEARCH_API_URL=""))
        self.assertEqual(
            self.client.post(SESSION, json={"credential": "secret"}).status_code, 204
        )

    def post(self, path, data=None):
        return self.client.post(KB + path, json=data)

    def test_session_and_guards(self):
        self.assertEqual(self.client.get(SESSION).json(), {"authenticated": True})
        endpoints = {
            "get": ["/documents", "/sources", "/candidates"],
            "post": [
                "/prefill",
                "/capture-url",
                "/sources",
                "/patrol",
                "/candidates",
                "/candidates/a/approve",
                "/candidates/a/reject",
            ],
            "patch": ["/documents/a/labels", "/sources/a"],
        }
        for origin in ("https://other.example", None):
            if not origin:
                self.client.delete(SESSION)
                self.assertEqual(
                    self.client.get(SESSION).json(), {"authenticated": False}
                )
            for method, paths in endpoints.items():
                for path in paths:
                    with self.subTest(method=method, path=path, origin=origin):
                        resp = self.client.request(
                            method,
                            KB + path,
                            headers={"Origin": origin} if origin else {},
                        )
                        self.assertEqual(resp.status_code, 401)
                        self.assertEqual(resp.json()["error"]["code"], "AUTH_REQUIRED")

    def test_upload_labels_and_compatibility(self):
        def upload(**extra):
            return self.client.post(
                ROOT + "/documents",
                files={"file": ("产业.csv", b"a,b\n1,2")},
                data={"metadata": META, **extra},
            )

        for bad in ("bad", '{"industries":"bad"}', '{"_index_fingerprint":"a"}'):
            self.assertEqual(upload(labels=bad).status_code, 422)
        self.assertEqual(upload().status_code, 202)
        resp = upload(labels='{"industries":[" 光伏 ","光伏",""],"regions":["中国"]}')
        self.assertEqual(resp.status_code, 202)
        self.assertEqual(resp.json()["ingest_status"], "READY")
        version = resp.json()["document_version_id"]

        def latest():
            return self.client.get(KB + "/documents?limit=1").json()["items"][0]

        row = latest()
        self.assertEqual(row["labels"]["industries"], ["光伏"])
        self.assertEqual(row["original_filename"], "产业.csv")
        self.assertTrue(row["created_at"])
        self.assertNotIn("labels", self.client.get(resp.json()["status_url"]).json())
        path = KB + "/documents/" + version + "/labels"
        self.assertEqual(
            self.client.patch(path, json={"regions": ["德国"]}).status_code, 200
        )
        self.assertEqual(latest()["labels"], {"industries": [], "regions": ["德国"]})
        self.assertEqual(
            self.client.patch(KB + "/documents/missing/labels", json={}).status_code,
            404,
        )

    def test_prefill_and_bad_model_fallback(self):
        self.service.llm_completer = Mock(return_value='{"title":"x","extra":0}')
        result = self.post(
            "/prefill",
            {"filename": "2024-09-15光伏.pdf", "text_hint": "工信部 浙江省 储能"},
        ).json()
        self.assertEqual(result["published_at"], "2024-09-15")
        self.assertEqual(result["publisher"], "工信部")
        self.assertEqual(result["industries"], ["光伏", "储能"])
        self.assertEqual(result["regions"], ["浙江省"])
        out = BytesIO()
        doc = Document()
        doc.add_heading("德国新能源汽车2023", 0)
        doc.save(out)
        result = self.client.post(
            KB + "/prefill", files={"file": ("report.docx", out.getvalue())}
        ).json()
        self.assertEqual(result["title"], "德国新能源汽车2023")
        self.assertEqual(result["published_at"], "2023-01-01")
        self.assertEqual(
            self.post("/prefill", {"url": SITE}).json()["publisher"], "工信部"
        )

    def test_rejects_nonpublic_and_untrusted(self):
        for url in (
            "http://127.0.0.1",
            "http://localhost",
            "file:///tmp/a",
            "http://10.1.1.1",
            "http://169.254.169.254",
            "http://224.1.1.1",
            "http://240.0.0.1",
        ):
            with self.subTest(url=url):
                resp = self.post("/capture-url", dict(url=url, allow_unlisted=True))
                self.assertEqual(resp.status_code, 422)
                self.assertEqual(resp.json()["error"]["code"], "UNSAFE_URL")
        resp = self.post("/capture-url", dict(url="https://evilmiit.gov.cn/x"))
        self.assertEqual(resp.status_code, 422)
        self.assertEqual(resp.json()["error"]["code"], "UNTRUSTED_SOURCE")
        self.dns.side_effect = lambda *a, **k: addresses("public", 443) + [
            (10, 1, 6, "", ("::1", 443, 0, 0))
        ]
        self.assertEqual(self.post("/capture-url", dict(url=SITE)).status_code, 422)
        self.fetch.assert_not_called()

    def test_redirects_and_size(self):
        for target, code in [
            ("http://10.0.0.8", "UNSAFE_URL"),
            ("https://other.example", "UNTRUSTED_SOURCE"),
        ]:
            self.fetch.return_value = ("", b"", target)
            resp = self.post("/capture-url", dict(url=SITE))
            self.assertEqual(resp.json()["error"]["code"], code)
        self.assertEqual(self.fetch.call_count, 2)
        self.fetch.return_value = ("text/plain", b"12345")
        with patch("backend.app.knowledge.admin_fetch.MAX_SIZE", 4):
            self.assertEqual(self.post("/capture-url", dict(url=SITE)).status_code, 413)

    def collect_files(self):
        files = []
        original = self.service.knowledge.ingest_document

        def ingest(path, record):
            files.append((path.name, path.read_bytes(), record))
            return original(path, record)

        self.service.knowledge.ingest_document = ingest
        return files

    def test_capture_html_pdf(self):
        files = self.collect_files()
        self.fetch.return_value = (
            "text/html",
            (
                "<title>产业观察</title><nav>hidden</nav><p>光伏 2024</p>"
                "<style>hidden</style><script>hidden</script><footer>hidden</footer>"
            ).encode(),
        )
        resp = self.post("/capture-url", dict(url=SITE + "/report"))
        self.assertEqual(resp.status_code, 202, resp.text)
        name, data, record = files[0]
        self.assertTrue(name.endswith(".docx"))
        self.assertEqual(record.title, "产业观察")
        body = "\n".join(p.text for p in Document(BytesIO(data)).paragraphs)
        for part in ("光伏 2024", "来源机构", "抓取时间", SITE, "工信部"):
            self.assertIn(part, body)
        self.assertNotIn("hidden", body)
        self.assertEqual(
            self.service.store.get_document_labels(resp.json()["document_version_id"])[
                "industries"
            ],
            ["光伏"],
        )
        pdf = b"%PDF-1.4\n%%EOF"
        self.fetch.return_value = ("application/pdf", pdf)
        resp = self.post("/capture-url", dict(url=SITE + "/report.pdf"))
        self.assertEqual(resp.status_code, 202)
        self.assertTrue(files[-1][0].endswith(".pdf"))
        self.assertEqual(files[-1][1], pdf)

    def test_sources_patrol_and_review(self):
        self.assertEqual(self.client.get(KB + "/sources").json()["total"], 5)
        self.assertTrue(self.post("/patrol").json()["hint"])
        source = self.post(
            "/sources",
            dict(
                name="研究院",
                domain="Example.org",
                source_type="research",
                feed_url="https://example.org/rss",
                default_regions=["德国"],
            ),
        )
        self.assertEqual(source.status_code, 201, source.text)
        key = source.json()["source_id"]
        path = KB + "/sources/" + key
        self.client.patch(path, json={"enabled": False})
        self.assertEqual(self.post("/patrol").json()["fetched"], 0)
        self.client.patch(path, json={"enabled": True})
        rss = "<rss><channel><item><link>https://example.org/a</link><title>德国光伏</title><description>新增</description></item></channel></rss>"
        atom = '<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>德国光伏</title><link href="/b"/><summary>新增</summary></entry></feed>'
        for xml in (rss, atom):
            self.fetch.return_value = ("application/xml", xml.encode())
            self.assertEqual(
                self.post("/patrol", dict(query="无匹配")).json()["created"], 0
            )
            result = self.post(
                "/patrol",
                dict(industry="光伏", region="德国", query="新增", source_ids=[key]),
            ).json()
            self.assertEqual(result["created"], 1, result)
            self.assertEqual(self.post("/patrol").json()["skipped_duplicates"], 1)
        rows = self.client.get(KB + "/candidates?status=PENDING").json()["items"]
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["suggested_industries"], ["光伏"])
        self.assertEqual(rows[0]["trust_tier"], "research")
        first, second = ["/candidates/" + r["candidate_id"] for r in rows]
        self.assertEqual(self.post(first + "/reject").json()["status"], "REJECTED")
        self.assertEqual(self.post(first + "/approve").status_code, 409)
        self.fetch.return_value = ("text/plain", b"report")
        approved = self.post(
            second + "/approve", {"labels": {"regions": ["德国"]}}
        ).json()
        self.assertEqual(approved["status"], "INGESTED")
        self.assertTrue(approved["document_id"])
        self.assertEqual(self.post(second + "/approve").status_code, 409)
        self.assertEqual(
            self.post("/candidates", dict(source_url=rows[1]["source_url"])).json()[
                "candidate_id"
            ],
            rows[1]["candidate_id"],
        )

    def test_manual_failure_then_explicit_offline_snapshot(self):
        files = self.collect_files()
        row = self.post(
            "/candidates",
            dict(source_url="https://example.org/r", title="观察", summary="摘要内容"),
        ).json()
        path = "/candidates/" + row["candidate_id"] + "/approve"
        self.fetch.side_effect = TimeoutError
        self.assertEqual(self.post(path).status_code, 502)
        self.assertTrue(
            self.client.get(KB + "/candidates?status=FAILED").json()["items"][0][
                "error_message"
            ]
        )
        self.assertFalse(files)
        self.assertEqual(
            self.post(path, {"snapshot_from_summary": True}).json()["status"],
            "INGESTED",
        )
        self.assertEqual(self.fetch.call_count, 1)
        self.assertIn("摘要快照", files[0][2].title)
        self.assertIn(
            "摘要内容", [p.text for p in Document(BytesIO(files[0][1])).paragraphs]
        )

    def test_patrol_redirect_and_search(self):
        self.client.patch(KB + "/sources/src_miit", json={"feed_url": SITE + "/feed"})
        self.fetch.return_value = ("", b"", "http://127.0.0.1")
        self.assertTrue(self.post("/patrol").json()["errors"])
        self.fetch.assert_called_once()
        self.fetch.return_value = (
            "application/json",
            b'{"items":[{"url":"https://miit.gov.cn/a"},{"url":"https://other.example/b"}]}',
        )
        self.client.patch(KB + "/sources/src_miit", json={"feed_url": None})
        with patch.dict(os.environ, KB_SEARCH_API_URL="https://search.example/api"):
            self.assertEqual(self.post("/patrol").json()["created"], 1)

    def test_transport_pins_address_and_preserves_host(self):
        from backend.app.knowledge.admin_fetch import fetch

        sock = Mock()
        sock.makefile.return_value = BytesIO(
            b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nContent-Length: 4\r\n\r\ntest"
        )
        with patch(
            "backend.app.knowledge.admin_fetch.socket.socket", return_value=sock
        ):
            mime, body, _ = fetch("http://www.miit.gov.cn/data")
        self.assertEqual((mime, body), ("text/plain", b"test"))
        self.dns.assert_called_once()
        sock.connect.assert_called_once_with(("93.184.216.34", 80))
        self.assertIn(b"Host: www.miit.gov.cn", sock.sendall.call_args.args[0])
        self.assertLessEqual(sock.settimeout.call_args.args[0], 20)
