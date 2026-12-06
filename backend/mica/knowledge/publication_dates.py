"""按 DOI 补足 OpenAlex 索引日期的出版证据，保留源数据的年、月、日精度。"""

from __future__ import annotations

import json
import re
from datetime import date
from typing import Callable
from urllib.parse import quote

from .workspace import WorkspaceError

# 期刊卷期记录优先于仍带旧索引日期的 DOI 元数据。
# 值依次为原索引日期、期刊卷期年月、核对依据。
PUBLISHER_ISSUES = {
    "10.5705/ss.202024.0199": (
        "2027-01-01", "2027-07", "https://www3.stat.sinica.edu.tw/statistica/fp/SS-2024-0199.html",
    ),
    "10.5705/ss.202024.0261": (
        "2027-01-01", "2027-04", "https://www3.stat.sinica.edu.tw/statistica/fp/SS-2024-0261.html",
    ),
    "10.5705/ss.202023.0099": (
        "2027-01-01", "2026-10", "https://www3.stat.sinica.edu.tw/statistica/J36N4/36-4.html",
    ),
}
_DOI = re.compile(r"10\.[0-9]{4,9}/[^,\s?#]{1,200}", re.ASCII)
_POSSIBLY_PADDED_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-01")
_CROSSREF_WORKS = "https://api.crossref.org/works"


def _crossref_date(field: object) -> str | None:
    parts = field.get("date-parts") if isinstance(field, dict) else None
    values = parts[0] if isinstance(parts, list) and parts else None
    if not isinstance(values, list) or not 1 <= len(values) <= 3 or any(type(part) is not int for part in values):
        return None
    try:
        day = date(*(values + [1] * (3 - len(values))))
    except (ValueError, OverflowError):
        return None
    return day.isoformat()[: (4, 7, 10)[len(values) - 1]]


def verify_openalex_dates(
    indexed_dates: dict[str, str], fetch: Callable[[str], bytes],
) -> dict[str, tuple[str, str]]:
    verified = {
        doi: (month, source) for doi, (indexed_date, month, source) in PUBLISHER_ISSUES.items()
        if indexed_dates.get(doi) == indexed_date
    }
    pending = {
        doi: indexed_date for doi, indexed_date in indexed_dates.items()
        if doi not in verified and _DOI.fullmatch(doi) and _POSSIBLY_PADDED_DATE.fullmatch(indexed_date)
    }
    if not pending:
        return verified

    fields = ("published", "issued", "published-online", "published-print")
    prefix = f"{_CROSSREF_WORKS}?select=DOI,{','.join(fields)}&rows={len(pending)}&filter="
    filters = "%2C".join(quote(f"doi:{doi}", safe="") for doi in pending)
    # HTTPS 读取入口限制地址长度为 2048，截取时保留完整 DOI 条件。
    if len(prefix) + len(filters) > 2048:
        filters = filters[:2048 - len(prefix)].rsplit("%2C", 1)[0]
    try:
        payload = json.loads(fetch(prefix + filters))
    except (ValueError, WorkspaceError):
        return verified
    message = payload.get("message") if isinstance(payload, dict) else None
    items = message.get("items") if isinstance(message, dict) else None
    if not isinstance(items, list):
        return verified
    for item in items:
        if not isinstance(item, dict):
            continue
        doi = str(item.get("DOI") or "").lower()
        indexed_date = pending.get(doi)
        if indexed_date is None:
            continue
        dates = (_crossref_date(item.get(field)) for field in fields)
        matches = (
            value for value in dates
            if value and (indexed_date == value or indexed_date.startswith(value + "-"))
        )
        if publication_date := max(matches, key=len, default=None):
            verified[doi] = (publication_date, f"{_CROSSREF_WORKS}/{quote(doi, safe='/')}")
    return verified
