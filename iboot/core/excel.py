"""Bounded, single-sheet XLSX exchange for CRUD endpoints."""

from asyncio import to_thread
from io import BytesIO
from typing import Any
from zipfile import ZipFile

from fastapi import Response, UploadFile
from openpyxl import Workbook, load_workbook
from openpyxl.cell import Cell
from openpyxl.utils.exceptions import IllegalCharacterError

from .errors import Error
from .http import Problem

LIMIT = 1000
MAX_BYTES = 4 * 1024 * 1024


async def read_sheet(file: UploadFile, fields: list[str]) -> list[tuple[int, dict[str, Any]]]:
    data = await file.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise Problem(Error.FILE_TOO_LARGE, "Maximum XLSX size is 4 MiB")
    try:
        return await to_thread(_parse, data, fields)
    except Problem:
        raise
    except Exception as exc:
        raise Problem(Error.INVALID_RECORD, "Invalid XLSX file") from exc


def _parse(data: bytes, fields: list[str]) -> list[tuple[int, dict[str, Any]]]:
    with ZipFile(BytesIO(data)) as archive:
        if sum(item.file_size for item in archive.infolist()) > MAX_BYTES * 4:
            raise Problem(Error.FILE_TOO_LARGE, "Workbook too large")
    book = load_workbook(BytesIO(data), read_only=True, keep_links=False)
    try:
        (sheet,) = book.worksheets
        sheet.reset_dimensions()
        rows = sheet.iter_rows()
        if [cell.value for cell in next(rows)] != fields:
            raise Problem(Error.INVALID_RECORD, "Expected columns: " + ", ".join(fields))
        result = []
        for i, row in enumerate(rows, 2):
            if i > LIMIT + 1:
                raise Problem(Error.FILE_TOO_LARGE, f"Maximum {LIMIT} data rows")
            if any(c.data_type in ("f", "e") for c in row) or len(row) > len(fields):
                raise Problem(Error.INVALID_RECORD, f"Row {i}: unexpected cells or formulas")
            if any(c.value is not None for c in row):
                result.append(
                    (
                        i,
                        {
                            name: row[j].value if j < len(row) else None
                            for j, name in enumerate(fields)
                        },
                    )
                )
        if not result:
            raise Problem(Error.INVALID_RECORD, "No data rows")
        return result
    finally:
        book.close()


async def download(fields: list[str], rows: list[dict[str, Any]]) -> Response:
    if len(rows) > LIMIT:
        raise Problem(Error.FILE_TOO_LARGE, f"Filter to at most {LIMIT} rows")
    return Response(
        await to_thread(_encode, fields, rows),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": "attachment; filename=export.xlsx"},
    )


def _encode(fields: list[str], rows: list[dict[str, Any]]) -> bytes:
    book = Workbook()
    sheet = book.active
    sheet.append(fields)
    for row in rows:
        cells = []
        for name in fields:
            value = row[name]
            text = "" if value is None else str(value)
            if len(text) > 32767:
                raise Problem(Error.INVALID_RECORD, f"Cell too long: {name}")
            try:
                cell = Cell(sheet, value=text)
            except IllegalCharacterError as exc:
                raise Problem(Error.INVALID_RECORD, f"Invalid Excel characters: {name}") from exc
            cell.data_type = "s"
            cells.append(cell)
        sheet.append(cells)
    output = BytesIO()
    book.save(output)
    return output.getvalue()
