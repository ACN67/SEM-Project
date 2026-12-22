"""Resolve citations from frozen direct evidence and recursive metric inputs."""
from ..contracts import models as m
from ..contracts.services import ServiceError

def require_chart_sources(snapshot: m.ReportDocument, chart: m.Chart) -> None:
    metrics = {metric.metric_id: metric for metric in snapshot.metrics}
    evidence_ids = {e.evidence_id for e in snapshot.evidences}
    pending = list(chart.source_metric_ids)
    visited = set()
    if not pending:
        raise ServiceError(m.ErrorInfo(code="EXPORT_FAILED", message="Chart has no source metrics",
            retryable=False, details={"chart_id":chart.chart_id,"asset_id":chart.asset_id}))
    while pending:
        metric_id = pending.pop()
        if metric_id in visited:
            continue
        visited.add(metric_id)
        metric = metrics.get(metric_id)
        if metric is None:
            raise ServiceError(m.ErrorInfo(code="EXPORT_FAILED", message=f"Missing chart metric {metric_id}",
                retryable=False, details={"chart_id":chart.chart_id,"asset_id":chart.asset_id,"metric_id":metric_id}))
        if metric.input_metric_ids:
            pending.extend(metric.input_metric_ids)
        elif (not metric.source_evidence_ids or metric.formula_id is not None
              or not set(metric.source_evidence_ids) <= evidence_ids):
            raise ServiceError(m.ErrorInfo(code="EXPORT_FAILED",
                message=f"Chart metric {metric_id} has no traceable original evidence",
                retryable=False, details={"chart_id":chart.chart_id,"asset_id":chart.asset_id,"metric_id":metric_id}))


class Citations:
    def __init__(self, snapshot: m.ReportDocument):
        self.evidences = {e.evidence_id:e for e in snapshot.evidences}
        self.metrics = {metric.metric_id:metric for metric in snapshot.metrics}
        self.numbers: dict[tuple[str, str], int] = {}
        self.groups: dict[tuple[str, str], dict[str, m.Evidence]] = {}
        self._metric_sources: dict[str,tuple[str,...]] = {}
        self.transcriptions = {}
        for metric in self.metrics.values():
            self._sources(metric.metric_id,set())
            if not metric.formula_id:
                for source in metric.source_evidence_ids:
                    self.transcriptions[source] = metric

    def _sources(self, metric_id, active):
        if metric_id in active:
            raise ValueError(f"cyclic metric inputs: {metric_id}")
        if metric_id in self._metric_sources:
            return self._metric_sources[metric_id]
        metric = self.metrics[metric_id]
        active.add(metric_id)
        sources = list(metric.source_evidence_ids)
        for child in metric.input_metric_ids:
            sources.extend(self._sources(child,active))
        active.remove(metric_id)
        result = tuple(dict.fromkeys(sources))
        for evidence_id in result:
            if evidence_id not in self.evidences:
                raise ValueError(f"unresolved evidence: {evidence_id}")
        self._metric_sources[metric_id] = result
        return result

    def markers(self, evidence_ids=(), metric_ids=()) -> str:
        sources = list(evidence_ids)
        for metric in metric_ids:
            sources.extend(self._metric_sources[metric])
        # Assign in citation order, then display sorted runs of three or more as ranges.
        assigned = set()
        for source in sources:
            evidence = self.evidences[source]
            key = ("url", evidence.source_url) if evidence.source_url else ("document", evidence.document_id)
            self.groups.setdefault(key, {})[source] = evidence
            assigned.add(self.numbers.setdefault(key, len(self.numbers) + 1))
        numbers = sorted(assigned)
        parts = []
        start = 0
        while start < len(numbers):
            end = start
            while end + 1 < len(numbers) and numbers[end + 1] == numbers[end] + 1:
                end += 1
            if end - start >= 2:
                parts.append(f"{numbers[start]}‑{numbers[end]}")
            else:
                parts.extend(map(str, numbers[start:end + 1]))
            start = end + 1
        return f"[{','.join(parts)}]" if parts else ""

    def entries(self):
        for key, number in self.numbers.items():
            group = self.groups[key].values()
            evidence = next(iter(group))
            places = {}
            for item in group:
                locator = item.locator
                if isinstance(locator, m.Pdf):
                    label, value = "PDF 第 {} 页", locator.page
                elif isinstance(locator, m.Word):
                    label, value = "第 {} 段", locator.paragraph
                elif isinstance(locator, m.Sheet):
                    label, value = "工作表 {}", f"{locator.sheet}!{locator.cells}"
                else:
                    metric = self.transcriptions.get(item.evidence_id)
                    subject = ""
                    if metric:
                        subject = {"sales": "季度销量" if metric.granularity == "quarter" else "年度销量",
                                   "oem_nev_sales": "企业销量", "rd_investment": "研发",
                                   "nev_exports": "出口", "nev_penetration": "渗透率"}.get(
                                       metric.indicator.removesuffix("_official_yoy"), "")
                    label, value = subject + "转录表第 {} 行", locator.row
                places.setdefault(label, set()).add(value)
            location = "；".join(label.format("、".join(map(str, sorted(values))))
                                for label, values in places.items())
            publisher = evidence.publisher.strip(" ．。，,")
            title = evidence.title.strip(" ．。，,").removesuffix("（核心披露节选）")
            text = f"[{number}] {publisher}．{title}．{evidence.published_at.isoformat()}．{location}"
            if evidence.source_url:
                text += f"\n{evidence.source_url}"
            yield text
