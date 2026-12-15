"""Admin-only document suggestions, capture and review queue."""

import json
import os
import re
import tempfile
from datetime import date
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from io import BytesIO
from pathlib import Path
from urllib.parse import unquote, urlencode, urljoin
from uuid import uuid4
from xml.etree import ElementTree

from docx import Document

from ..contracts.models import Metadata
from ..contracts.services import ServiceError
from ..database import admin_kb as kb
from . import admin_models as dto
from .admin_fetch import fetch, parse_url
from .storage import ingest_error

MIME = {
    "application/pdf": ".pdf",
    "text/csv": ".csv",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
}
INDUSTRIES = (
    "新能源汽车",
    "光伏",
    "半导体",
    "人工智能",
    "生物医药",
    "储能",
    "低空经济",
)
REGIONS = ("中国", "德国", "欧洲", "美国", "浙江省", "上海市", "广东省")


class ReadableHTML(HTMLParser):
    ignored = {"script", "style", "nav", "footer", "noscript"}
    blocks = {
        "p",
        "br",
        "li",
        "article",
        "div",
        "section",
        "h1",
        "h2",
        "h3",
        "tr",
        "title",
    }

    def __init__(self, text):
        super().__init__()
        self.hidden = []
        self.in_title = False
        self.heading = []
        self.body = []
        self.feed(text)
        self.close()
        self.title = " ".join("".join(self.heading).split())
        self.text = "\n".join(
            " ".join(line.split())
            for line in "".join(self.body).splitlines()
            if line.strip()
        )

    def handle_starttag(self, tag, attrs):
        if tag in self.ignored:
            self.hidden.append(tag)
        if not self.hidden:
            if tag == "title":
                self.in_title = True
            if tag in self.blocks:
                self.body.append("\n")

    def handle_endtag(self, tag):
        if self.hidden:
            if tag == self.hidden[-1]:
                self.hidden.pop()
        elif tag == "title":
            self.in_title = False
        elif tag in self.blocks:
            self.body.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            (self.heading if self.in_title else self.body).append(data)


def extract(filename, data):
    suffix = Path(filename).suffix.lower()
    try:
        if suffix == ".pdf":
            from pypdf import PdfReader

            reader = PdfReader(BytesIO(data))
            text = reader.pages[0].extract_text() or ""
            return (reader.metadata and reader.metadata.title) or text.partition("\n")[
                0
            ], text
        if suffix == ".docx":
            doc = Document(BytesIO(data))
            text = "\n".join(p.text for p in doc.paragraphs[:60] if p.text.strip())
            return doc.core_properties.title or text.partition("\n")[0], text
        if suffix == ".xlsx":
            return "", ""
        text = data[:131072].decode("utf-8-sig", errors="replace")
        if suffix == ".csv":
            return text.partition("\n")[0], text
        html = ReadableHTML(text)
        return html.title, html.text
    except Exception:
        # Suggestions are best effort. OriginalStorage validates actual imports.
        return "", ""


def infer_date(text):
    for match in re.finditer(
        r"(?<!\d)((?:19|20)\d{2})[-./年](\d{1,2})[-./月](\d{1,2})(?!\d)", text
    ):
        try:
            return date(*map(int, match.groups()))
        except ValueError:
            continue
    year = re.search(r"(?<!\d)((?:19|20)\d{2})(?!\d)", text)
    return date(int(year[1]), 1, 1) if year else date.today()


def snapshot(path, metadata, body, summary=False):
    doc = Document()
    doc.add_heading(metadata.title, 0)
    if summary:
        doc.add_paragraph("摘要快照，仅含候选摘要，未抓取或核验原文。")
    for name, value in (
        ("标题", metadata.title),
        ("来源机构", metadata.publisher),
        ("抓取时间", kb.now().isoformat()),
        ("原始链接", metadata.source_url),
    ):
        doc.add_paragraph(f"{name}：{value}")
    for line in body.splitlines():
        if line.strip():
            doc.add_paragraph(re.sub(r"[\x00-\x08\x0b-\x1f\ufffe\uffff]", "", line))
    doc.save(path)


def feed_entries(data, base):
    root = ElementTree.fromstring(data)
    for node in root.iter():
        node.tag = node.tag.split("}")[-1]
    for item in root.iter():
        if item.tag not in ("item", "entry"):
            continue
        link = next(
            (
                el.get("href") or el.text
                for el in item.findall("link")
                if el.get("rel", "alternate") == "alternate"
            ),
            None,
        )
        if not link:
            continue
        summary = (
            item.findtext("description")
            or item.findtext("summary")
            or item.findtext("content")
            or ""
        )
        published = (
            item.findtext("pubDate")
            or item.findtext("published")
            or item.findtext("updated")
        )
        if published:
            try:
                published = parsedate_to_datetime(published).date()
            except (ValueError, TypeError):
                published = infer_date(published)
        yield dict(
            source_url=urljoin(base, link.strip()),
            title=item.findtext("title") or None,
            summary=ReadableHTML(summary).text[:16000],
            published_at=published,
        )


class AdminKnowledgeService:
    def __init__(self, store, knowledge, http_fetcher=None, llm_completer=None):
        self.store = store
        self.knowledge = knowledge
        self.http_fetcher = http_fetcher
        self.llm_completer = llm_completer

    def prefill_metadata(
        self, filename=None, content_bytes=None, url=None, text_hint=None
    ):
        host = parse_url(url)[1] if url else ""
        source = self.store.find_trusted_source_by_domain(host) if host else None
        filename = filename or (
            unquote(parse_url(url)[0].path.split("/")[-1]) if url else ""
        )
        title, body = extract(filename, content_bytes) if content_bytes else ("", "")
        if text_hint and "<title" in text_hint.lower():
            page = ReadableHTML(text_hint)
            title = title or page.title
            text_hint = page.text
        text = "\n".join([filename, title or "", text_hint or "", body])
        publisher = (
            source["name"]
            if source
            else next(
                (
                    s["name"]
                    for s in self.store.list_trusted_sources()
                    if s["name"] in text
                ),
                None,
            )
        )
        if not publisher:
            publisher = next(
                (
                    v
                    for k, v in [
                        ("工业和信息化部", "工信部"),
                        ("国家发展和改革委员会", "国家发改委"),
                        ("KBA", "德国联邦机动车管理局 KBA"),
                    ]
                    if k in text
                ),
                host or "未知机构",
            )
        title = (
            (title or "").strip()
            or Path(filename).stem
            or (text_hint or "").strip().partition("\n")[0]
            or host
            or "未命名资料"
        )
        result = dto.Suggestions(
            title=title[:512],
            publisher=publisher,
            published_at=infer_date(text),
            industries=[v for v in INDUSTRIES if v in text]
            or (source or {}).get("default_industries", []),
            regions=[v for v in REGIONS if v in text]
            or (source or {}).get("default_regions", []),
        )
        if self.llm_completer:
            try:
                raw = self.llm_completer(
                    "仅返回 JSON，字段 title,publisher,published_at(YYYY-MM-DD),industries,regions。标签为字符串数组。",
                    text[:4000],
                )
                result = dto.Suggestions.model_validate_json(raw, strict=True)
            except Exception:
                pass
        return result.model_dump(mode="json")

    def _trusted(self, host):
        source = self.store.find_trusted_source_by_domain(host)
        if not source or not source["enabled"]:
            raise ingest_error(
                "UNTRUSTED_SOURCE",
                "该链接域名不在可信源白名单中，请先加入白名单或勾选允许非白名单抓取。",
            )

    def capture_url(
        self, url, metadata=None, labels=None, allow_unlisted=False, *, summary=None
    ):
        parse_url(url)
        page_title = ""
        content = None
        suffix = ""
        filename = ""
        if summary is None:
            mime, content, final = fetch(
                url, self.http_fetcher, None if allow_unlisted else self._trusted
            )
            filename = unquote(parse_url(final)[0].path.split("/")[-1])
            suffix = MIME.get(
                mime.partition(";")[0].strip(), Path(filename).suffix.lower()
            )
            if suffix not in MIME.values():
                if not (
                    mime.startswith(("text/html", "text/plain", "application/xhtml"))
                    or not mime
                ):
                    raise ingest_error(
                        "UNSUPPORTED_FILE_TYPE", "不支持该链接的文件类型。"
                    )
                suffix = ""
                html = ReadableHTML(content.decode("utf-8-sig", errors="replace"))
                body = html.text
                if not body:
                    raise ingest_error("INVALID_REQUEST", "网页无可读取正文。")
                page_title = html.title
                filename = page_title or filename
        else:
            body = summary
        if metadata is None or labels is None:
            info = self.prefill_metadata(
                filename=filename,
                content_bytes=content if suffix else None,
                url=url,
                text_hint=None if suffix else body,
            )
            if metadata is None:
                metadata = {k: info[k] for k in ("title", "publisher", "published_at")}
                if page_title:
                    metadata["title"] = page_title[:512]
            if labels is None:
                labels = {k: info[k] for k in ("industries", "regions")}
        record = Metadata.model_validate(metadata).model_copy(
            update={"source_url": url}
        )
        tags = dto.Labels.model_validate(labels).model_dump()
        if summary is not None:
            record = record.model_copy(update={"title": "【摘要快照】" + record.title})
        stem = re.sub(r"[^\w-]+", "_", Path(filename).stem or record.title)[:100]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / ("kb_" + stem + (suffix or ".docx"))
            if suffix:
                path.write_bytes(content)
            else:
                snapshot(path, record, body, summary is not None)
            accepted = self.knowledge.ingest_document(path, record)
            self.store.set_document_labels(accepted.document_version_id, tags)
            return accepted

    def enqueue(self, candidate, candidate_id=None):
        data = dto.Candidate.model_validate(candidate).model_dump()
        url = data["source_url"]
        host = parse_url(url)[1]
        source = self.store.find_trusted_source_by_domain(host)
        info = self.prefill_metadata(
            url=url, text_hint=(data["title"] or "") + "\n" + data["summary"]
        )
        for key in ("title", "publisher", "published_at"):
            data[key] = data[key] or info[key]
        for key in ("industries", "regions"):
            data["suggested_" + key] = data["suggested_" + key] or info[key]
        return self.store.create_candidate(
            dict(
                data,
                candidate_id=candidate_id or uuid4().hex,
                source_domain=host,
                trust_tier=source["source_type"]
                if source and source["enabled"]
                else "other",
            )
        )

    def run_patrol(self, industry=None, region=None, query=None, source_ids=None):
        result = dict(fetched=0, created=0, skipped_duplicates=0, errors=[], hint="")
        sources = [
            s
            for s in self.store.list_trusted_sources()
            if s["enabled"] and (source_ids is None or s["source_id"] in source_ids)
        ]
        targets = [(s["source_id"], s["feed_url"]) for s in sources if s["feed_url"]]
        search = os.getenv("KB_SEARCH_API_URL")
        if search and sources:
            params = urlencode(
                dict(
                    industry=industry or "",
                    region=region or "",
                    query=query or "",
                    domains=",".join(s["domain"] for s in sources),
                )
            )
            targets.append((None, search + ("&" if "?" in search else "?") + params))
        for key, url in targets:
            try:
                _, raw, base = fetch(url, self.http_fetcher)
                if key is None:
                    payload = json.loads(raw)
                    items = payload if isinstance(payload, list) else payload["items"]
                else:
                    items = feed_entries(raw, base)
                for item in items:
                    result["fetched"] += 1
                    try:
                        if not isinstance(item, dict):
                            raise ValueError("Expected a candidate object")
                        if "url" in item:
                            item["source_url"] = item.pop("url")
                        row = dto.Candidate.model_validate(item)
                        host = parse_url(row.source_url)[1]
                        if key is None and not any(
                            host == s["domain"] or host.endswith("." + s["domain"])
                            for s in sources
                        ):
                            continue
                        text = ((row.title or "") + " " + row.summary).casefold()
                        if any(
                            word and word.casefold() not in text
                            for word in (industry, region, query)
                        ):
                            continue
                        cid = uuid4().hex
                        saved = self.enqueue(row, cid)
                        result[
                            "created"
                            if saved["candidate_id"] == cid
                            else "skipped_duplicates"
                        ] += 1
                    except (ValueError, ServiceError, TypeError):
                        result["errors"].append(f"{key or 'search'} 候选条目格式无效。")
            except (
                ServiceError,
                ElementTree.ParseError,
                ValueError,
                KeyError,
                TypeError,
                LookupError,
            ) as exc:
                result["errors"].append(
                    f"{key or 'search'}：{exc.error.message if isinstance(exc, ServiceError) else '无法解析数据源。'}"
                )
        if not result["fetched"]:
            result["hint"] = (
                "未获取到条目，请配置可信源订阅地址、KB_SEARCH_API_URL 或手动提交候选资料。"
            )
        return result

    def approve_candidate(self, candidate_id, overrides=None):
        options = dto.Approval.model_validate(overrides or {})
        row = self.store.update_candidate(
            candidate_id,
            dict(status="APPROVED", reviewed_at=kb.now(), error_message=None),
            expected=("PENDING", "FAILED"),
        )
        try:
            metadata = options.metadata or {
                k: getattr(options, k) or row[k]
                for k in ("title", "publisher", "published_at")
            }
            labels = options.labels or {
                k: row["suggested_" + k] for k in ("industries", "regions")
            }
            if options.snapshot_from_summary and not row["summary"].strip():
                raise ingest_error(
                    "INVALID_REQUEST", "候选摘要为空，无法生成摘要快照。"
                )
            accepted = self.capture_url(
                row["source_url"],
                metadata,
                labels,
                allow_unlisted=True,
                summary=row["summary"] if options.snapshot_from_summary else None,
            )
        except Exception as exc:
            message = (
                exc.error.message if isinstance(exc, ServiceError) else "资料入库失败。"
            )
            self.store.update_candidate(
                candidate_id, dict(status="FAILED", error_message=message)
            )
            if isinstance(exc, ServiceError):
                raise
            raise ingest_error("DOCUMENT_STORE_UNAVAILABLE", message) from exc
        return self.store.update_candidate(
            candidate_id,
            dict(
                status="INGESTED",
                document_id=accepted.document_id,
                document_version_id=accepted.document_version_id,
            ),
        )

    def reject_candidate(self, candidate_id):
        return self.store.update_candidate(
            candidate_id,
            dict(status="REJECTED", reviewed_at=kb.now()),
            expected=("PENDING", "FAILED"),
        )
