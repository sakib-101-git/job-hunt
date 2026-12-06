"""Log applications in a tracker: a Google Sheet (through a small Apps Script
web app, scripts/apply_tracker.gs) and an Excel workbook.

Both are upserts keyed by the id column: a row is added once and updated in
place, and only the configured columns are written, so columns the owner adds
to the right (notes, interview dates) are kept.
"""

from collections.abc import Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Protocol

import httpx
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.worksheet.worksheet import Worksheet

from jobhunt.config.models import ApplyTracker
from jobhunt.db import Database, Param, timestamp

TRACKER_URL_ENV = "APPLY_TRACKER_URL"
TRACKER_SECRET_ENV = "APPLY_TRACKER_SECRET"  # noqa: S105 (a variable name)
SHEET_TITLE = "Applications"

_ROWS = """
SELECT a.id, a.created_at, a.updated_at, a.status, a.channel, a.score, j.title, j.company,
       j.location_raw AS location, j.source, a.to_address AS apply_to, a.apply_url, a.subject,
       a.sent_at, a.last_error
FROM applications a JOIN jobs j ON j.id = a.job_id
WHERE a.user_id = ? {where}
ORDER BY a.id
"""

TrackerRow = Sequence[Param]


class TrackerError(Exception):
    """The tracker refused or could not be reached."""


class Tracker(Protocol):
    async def upsert(self, columns: Sequence[str], rows: Sequence[TrackerRow]) -> None: ...


async def tracker_rows(
    db: Database, user_id: int, columns: Sequence[str], *, unsynced_only: bool
) -> list[TrackerRow]:
    where = "AND (a.synced_at IS NULL OR a.synced_at < a.updated_at)" if unsynced_only else ""
    rows = await db.query(_ROWS.format(where=where), (user_id,))
    return [[row[c] for c in columns] for row in rows]


async def mark_synced(db: Database, ids: Sequence[Param], now: datetime) -> None:
    for start in range(0, len(ids), 50):
        chunk = ids[start : start + 50]
        marks = ", ".join("?" for _ in chunk)
        await db.execute(
            f"UPDATE applications SET synced_at = ? WHERE id IN ({marks})",  # noqa: S608
            (timestamp(now), *chunk),
        )


class SheetTracker:
    """POSTs rows to the Apps Script web app bound to the owner's Google Sheet."""

    def __init__(
        self, url: str, secret: str, settings: ApplyTracker, client: httpx.AsyncClient | None = None
    ) -> None:
        self._url = url
        self._secret = secret
        self._client = client or httpx.AsyncClient(
            follow_redirects=True, timeout=settings.request_timeout_seconds
        )

    @classmethod
    def from_env(cls, environ: Mapping[str, str], settings: ApplyTracker) -> "SheetTracker | None":
        url, secret = environ.get(TRACKER_URL_ENV, ""), environ.get(TRACKER_SECRET_ENV, "")
        if not url:
            return None
        if not secret:
            raise TrackerError(f"{TRACKER_URL_ENV} is set but {TRACKER_SECRET_ENV} is not")
        return cls(url, secret, settings)

    async def upsert(self, columns: Sequence[str], rows: Sequence[TrackerRow]) -> None:
        if not rows:
            return
        payload = {
            "secret": self._secret,
            "columns": list(columns),
            "rows": [list(r) for r in rows],
        }
        try:
            response = await self._client.post(self._url, json=payload)
        except httpx.HTTPError as exc:
            raise TrackerError(f"Google Sheet unreachable: {type(exc).__name__}") from exc
        try:
            answer = response.json()
        except ValueError:
            answer = None
        if response.status_code != httpx.codes.OK or not isinstance(answer, dict):
            raise TrackerError(f"Google Sheet answered HTTP {response.status_code}")
        if not answer.get("ok"):
            raise TrackerError(f"Google Sheet refused the rows: {answer.get('error', 'no reason')}")

    async def aclose(self) -> None:
        await self._client.aclose()


_HEADER_FONT = Font(bold=True, color="FFFFFF")
_HEADER_FILL = PatternFill("solid", fgColor="1F4E78")
_WIDTHS = {
    "title": 40, "company": 24, "location": 24, "apply_url": 48, "subject": 48, "apply_to": 28,
    "last_error": 30, "created_at": 21, "updated_at": 21, "sent_at": 21,
}  # fmt: skip


class WorkbookTracker:
    """An Excel workbook: one sheet, a header row, one row per application."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def _sheet(self, columns: Sequence[str]) -> tuple[Workbook, Worksheet]:
        if self.path.is_file():
            book = load_workbook(self.path)
            sheet = book[SHEET_TITLE] if SHEET_TITLE in book.sheetnames else book.active
        else:
            book = Workbook()
            sheet = book.active
        if not isinstance(sheet, Worksheet):
            raise TrackerError(f"{self.path}: no worksheet to write to")
        sheet.title = SHEET_TITLE
        for index, name in enumerate(columns, start=1):
            cell = sheet.cell(row=1, column=index, value=name)
            cell.font = _HEADER_FONT
            cell.fill = _HEADER_FILL
            letter = cell.column_letter
            sheet.column_dimensions[letter].width = _WIDTHS.get(name, 12)
        sheet.freeze_panes = "B2"
        sheet.auto_filter.ref = sheet.dimensions
        return book, sheet

    async def upsert(self, columns: Sequence[str], rows: Sequence[TrackerRow]) -> None:
        book, sheet = self._sheet(columns)
        found = {
            str(sheet.cell(row=r, column=1).value): r
            for r in range(2, sheet.max_row + 1)
            if sheet.cell(row=r, column=1).value is not None
        }
        url_column = columns.index("apply_url") + 1 if "apply_url" in columns else None
        # The row after the last id: max_row also counts rows that only carry
        # formatting or validation, which an owner's template may have.
        next_row = max(found.values(), default=1) + 1
        for values in rows:
            r = found.get(str(values[0]))
            if r is None:
                r = next_row
                next_row += 1
                found[str(values[0])] = r
            for index, value in enumerate(values, start=1):
                cell = sheet.cell(row=r, column=index, value=value)
                if index == url_column and isinstance(value, str) and value:
                    cell.hyperlink = value
                    cell.style = "Hyperlink"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        partial = self.path.with_name(f".{self.path.name}.partial")
        book.save(partial)
        partial.replace(self.path)
