"""XLSX with openpyxl (read-only, data_only = cached formula results, not formulas).

- One section per sheet: a heading block with the sheet name, then its table(s).
- A fully empty row splits a sheet into separate tables; empty columns are dropped.
- The first row of each table is used as the header.
"""

import io
import zipfile
from datetime import date, datetime, time
from typing import Any

from openpyxl import load_workbook

from core.ingestion.base import BlockBuilder
from core.ingestion.cleanup import markdown_table
from core.ingestion.errors import ParseError
from core.ingestion.models import FileType, ParsedDocument

MAX_ROWS_PER_SHEET = 10_000  # protects memory and keeps the parsed JSON reasonable


class XlsxParser:
    file_type: FileType = "xlsx"

    def parse(self, data: bytes, title: str) -> ParsedDocument:
        try:
            workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        except (zipfile.BadZipFile, KeyError, ValueError, OSError) as exc:
            raise ParseError("This Excel file is damaged and could not be opened.") from exc

        builder = BlockBuilder()
        warnings: list[str] = []
        sheet_count = len(workbook.sheetnames)
        try:
            for sheet in workbook.worksheets:
                builder.add("heading", sheet.title, metadata={"level": 1})
                tables: list[list[list[str]]] = [[]]
                for index, row in enumerate(sheet.iter_rows(values_only=True)):
                    if index >= MAX_ROWS_PER_SHEET:
                        warnings.append(f"Sheet '{sheet.title}' has more than {MAX_ROWS_PER_SHEET:,} rows; the rest was skipped.")
                        break
                    cells = [_format(value) for value in row]
                    if any(cells):
                        tables[-1].append(cells)
                    elif tables[-1]:
                        tables.append([])  # an empty row ends the current table
                for rows in tables:
                    builder.add("table", markdown_table(rows))
        finally:
            workbook.close()
        return ParsedDocument(
            title=title,
            file_type="xlsx",
            page_count=sheet_count,
            blocks=builder.blocks,
            warnings=warnings,
        )


def _format(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M") if value.time() != time(0) else value.strftime("%Y-%m-%d")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float) and value.is_integer():
        return str(int(value))  # 1500.0 -> "1500"
    return str(value).strip()
