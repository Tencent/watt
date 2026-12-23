"""Shared CSV / XLSX table writers. No Excel application dependency."""

from __future__ import annotations

import csv
import zipfile
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, Callable, Iterable, Sequence
from xml.sax.saxutils import escape


def write_csv_file(
    filepath: str | Path,
    headers: Sequence[str],
    items: Iterable[Any],
    row_func: Callable[[Any], Sequence[Any]],
) -> Path:
    """Publish a UTF-8 BOM CSV only after all rows have been written and closed."""
    path = Path(filepath)
    handle = NamedTemporaryFile("w", dir=path.parent, newline="", encoding="utf-8-sig", delete=False)
    pending = Path(handle.name)
    try:
        with handle:
            writer = csv.writer(handle)
            if headers:
                writer.writerow(headers)
            writer.writerows(map(row_func, items))
        pending.replace(path)
    finally:
        pending.unlink(missing_ok=True)
    return path


def write_xlsx_file(
    filepath: str | Path,
    headers: Sequence[str],
    items: Iterable[Any],
    row_func: Callable[[Any], Sequence[Any]],
) -> Path:
    """Write a minimal Office Open XML workbook (zip + sheet XML)."""
    path = Path(filepath)
    rows = [list(headers)]
    rows.extend(list(row_func(item)) for item in items)

    def cell_ref(row_index: int, column_index: int) -> str:
        name = ""
        column = column_index
        while column:
            column, remainder = divmod(column - 1, 26)
            name = chr(65 + remainder) + name
        return f"{name}{row_index}"

    def sheet_xml() -> str:
        sheet_rows = []
        for row_index, row in enumerate(rows, start=1):
            cells = []
            for column_index, value in enumerate(row, start=1):
                text = "" if value is None else str(value)
                text = escape(text, {'"': "&quot;"})
                cells.append(
                    f'<c r="{cell_ref(row_index, column_index)}" t="inlineStr"><is><t>{text}</t></is></c>'
                )
            sheet_rows.append(f'<row r="{row_index}">{"".join(cells)}</row>')
        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            f'<sheetData>{"".join(sheet_rows)}</sheetData>'
            "</worksheet>"
        )

    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">\n'
        '  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>\n'
        '  <Default Extension="xml" ContentType="application/xml"/>\n'
        '  <Override PartName="/xl/workbook.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>\n'
        '  <Override PartName="/xl/worksheets/sheet1.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>\n'
        '</Types>'
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
        '  <Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="xl/workbook.xml"/>\n'
        '</Relationships>'
    )
    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">\n'
        '  <sheets>\n'
        '    <sheet name="Data" sheetId="1" r:id="rId1"/>\n'
        '  </sheets>\n'
        '</workbook>'
    )
    workbook_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
        '  <Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
        'Target="worksheets/sheet1.xml"/>\n'
        '</Relationships>'
    )

    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as workbook:
        workbook.writestr("[Content_Types].xml", content_types)
        workbook.writestr("_rels/.rels", root_rels)
        workbook.writestr("xl/workbook.xml", workbook_xml)
        workbook.writestr("xl/_rels/workbook.xml.rels", workbook_rels)
        workbook.writestr("xl/worksheets/sheet1.xml", sheet_xml())
    return path
