"""Shared storage defaults and invariants."""

from datetime import datetime, timezone
from uuid import uuid4

from ..knowledge.storage import ingest_error


def defaults():
    for key, name, domain, kind, industries, regions in [
        (
            "miit",
            "工信部",
            "miit.gov.cn",
            "government",
            ["新能源汽车", "工业和信息化"],
            ["中国"],
        ),
        (
            "ndrc",
            "国家发改委",
            "ndrc.gov.cn",
            "government",
            ["宏观产业", "新能源汽车"],
            ["中国"],
        ),
        (
            "caam",
            "中国汽车工业协会",
            "caam.org.cn",
            "association",
            ["新能源汽车", "汽车"],
            ["中国"],
        ),
        (
            "cninfo",
            "巨潮资讯网",
            "cninfo.com.cn",
            "filing",
            ["新能源汽车", "上市公司年报"],
            ["中国"],
        ),
        (
            "kba",
            "德国联邦机动车管理局 KBA",
            "kba.de",
            "government",
            ["新能源汽车"],
            ["德国", "欧洲"],
        ),
    ]:
        yield dict(
            source_id="src_" + key,
            name=name,
            domain=domain,
            source_type=kind,
            default_industries=industries,
            default_regions=regions,
            enabled=True,
            feed_url=None,
        )


def missing():
    return ingest_error("RESOURCE_NOT_FOUND", "未找到指定资料、可信源或候选项。")


def conflict():
    return ingest_error("KB_CONFLICT", "可信源域名已存在或候选项状态已变化。")


def candidate_row(values):
    return dict(
        {
            "candidate_id": uuid4().hex,
            "trust_tier": "other",
            "summary": "",
            "suggested_industries": [],
            "suggested_regions": [],
            "status": "PENDING",
            "document_id": None,
            "document_version_id": None,
            "error_message": None,
            "reviewed_at": None,
        },
        **values,
    )


def now():
    return datetime.now(timezone.utc)


class SourceLookup:
    def find_trusted_source_by_domain(self, domain):
        host = domain.lower().rstrip(".")
        matches = [
            s
            for s in self.list_trusted_sources()
            if host == s["domain"] or host.endswith("." + s["domain"])
        ]
        return max(matches, key=lambda s: len(s["domain"]), default=None)
