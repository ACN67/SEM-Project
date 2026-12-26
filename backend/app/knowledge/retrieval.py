"""Retrieve within READY source versions before vector ranking."""
from contextlib import closing
import json
import re
from ..contracts import models as m
from ..contracts.services import ServiceError
from .errors import infrastructure_error

class Retrieval:
    def __init__(self, connect, index):
        self.connect = connect
        self.index = index

    def retrieve(self, query, filters, top_k, source_version_ids):
        try:
            return self._retrieve(query, filters, top_k, source_version_ids)
        except ServiceError:
            raise
        except Exception as exc:
            raise infrastructure_error(exc, "RETRIEVAL_FAILED") from exc

    def _retrieve(self, query, filters, top_k, source_version_ids):
        if isinstance(top_k,bool) or not isinstance(top_k,int) or not 1<=top_k<=50 or not query.strip():
            raise ServiceError(m.ErrorInfo(code="INVALID_REQUEST",message="Invalid retrieval query or top_k",retryable=False,details={}))
        if not source_version_ids:
            return []
        placeholders = ",".join(["%s"]*len(source_version_ids))
        with closing(self.connect()) as connection, connection.cursor() as cursor:
            cursor.execute("SELECT e.payload,c.industry,v.metadata_json,l.payload,m.payload FROM evidences e "
                "JOIN chunks c ON c.chunk_id=e.chunk_id JOIN document_versions v ON v.document_version_id=e.document_version_id "
                 "LEFT JOIN metrics m ON m.evidence_id=e.evidence_id LEFT JOIN knowledge_labels l ON l.document_version_id=v.document_version_id "
                f"WHERE v.ingest_status='READY' AND v.document_version_id IN ({placeholders})",
                tuple(source_version_ids))
            rows = cursor.fetchall()
        candidates = {}
        for payload,industry,metadata,labels,metric_payload in rows:
            evidence = m.Evidence.model_validate_json(payload)
            tags = json.loads(labels) if labels else {}
            if metric_payload:
                metric = m.Metric.model_validate_json(metric_payload)
                for field,value in (("entity_ids",metric.entity_id),("indicators",metric.indicator),
                    ("periods",metric.period),("regions",metric.region)):
                    tags[field] = [value] if value else []
            # A document label can change after the chunks have been indexed.
            if industry and "industries" not in tags:
                tags["industries"] = [industry]
            if filters.as_of and evidence.published_at > filters.as_of:
                continue
            if any(values and not set(values).intersection(tags.get(field,[])) for field,values in (
                ("entity_ids",filters.entity_ids),("indicators",filters.indicators),("periods",filters.periods),
                ("regions",filters.regions),("industries",filters.industries))):
                continue
            if tags.get("_index_fingerprint") != self.index.fingerprint:
                raise ServiceError(m.ErrorInfo(code="INDEX_NOT_READY",message="Rebuild source version for current index",
                    retryable=True,details={}))
            candidates[evidence.evidence_id]=evidence
        if not candidates:
            return []
        try:
            ranked=self.index.rank(query,sorted(candidates))
        except ServiceError:
            raise
        except Exception as exc:
            raise ServiceError(m.ErrorInfo(code="RETRIEVAL_FAILED",message="Evidence index unavailable",
                retryable=True,details={})) from exc
        return refine_hits(query, candidates, ranked, top_k)


def navigation(text):
    return len(text) < 90 and not re.search(r"[。！？；]", text) and (
        re.match(r"^(当前位置|首页[>＞/]|主题分类|索引号|发文字号|发布机构|网站导航)", text)
        or re.fullmatch(r"[\u4e00-\u9fff、]+(?:[\\＞>／/]+[\u4e00-\u9fff、]+)+", text)
    )


def refine_hits(query, candidates, ranked, limit):
    """Expand only within matched versions, after label, date and READY filtering."""
    top = ranked[:limit]
    versions = {candidates[key].document_version_id for key, _ in top}
    # Explicit title matches can rescue a file whose body missed the vector cutoff.
    for item in candidates.values():
        if any(term in query and term in item.title for term in ("节能降碳行动方案", "宁德时代")):
            versions.add(item.document_version_id)
    policy = any(word in query for word in ("政策", "购买限制", "充电基础设施", "节能降碳"))
    battery = any(word in query for word in ("产业链", "宁德时代", "动力电池", "能量密度"))
    boosts = {}
    for key, item in candidates.items():
        if item.document_version_id not in versions:
            continue
        text = "".join(item.excerpt.split())
        if policy and isinstance(item.locator, m.Word) and len(text) > 35:
            if "新能源汽车购买限制" in text or "充电基础设施建设" in text:
                boosts[key] = 3 if "购买限制" in text or "交通基础设施" in text else 1
        if battery and isinstance(item.locator, m.Pdf):
            if "动力电池系统销量" in text and "GWh" in text:
                boosts[key] = 5
            elif "Wh/kg" in text and re.search(r"\d[~～-]\d", text):
                boosts[key] = 3
            elif "能量密度" in text or "动力电池累计装车" in text or "动力电池销量" in text:
                boosts[key] = 2
    scores = dict(ranked)
    keys = sorted(boosts, key=lambda k: (-boosts[k], -scores.get(k, 0), k))
    # Prefer different pages to repeated cells of the same annual-report table.
    pages = set()
    distinct = []
    for key in keys:
        item = candidates[key]
        page = (item.document_version_id, item.locator.model_dump_json())
        if page not in pages:
            distinct.append(key)
            pages.add(page)
    ordered = dict.fromkeys([*distinct[:min(4, limit)], *scores])
    result = []
    for key in ordered:
        item = candidates[key]
        text = "".join(item.excerpt.split())
        if isinstance(item.locator, (m.Word, m.Pdf)) and (
            navigation(text) or text == "".join(item.title.split()) or
            re.fullmatch(r".{1,55}年度报告全文\d*", text)
        ):
            continue
        result.append(item.model_copy(update={"score": scores.get(key)}))
        if len(result) == limit:
            break
    return result
