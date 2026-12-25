"""First-sheet XLSX previews.

Two renderers share this module:

* ``build_workbook_snapshot`` converts the first worksheet into an Univer workbook snapshot,
  keeping values, formulas, fonts, theme colors, fills, borders, alignment, merges, row and
  column sizes, hidden rows/columns, gridlines and freeze panes. Univer draws it on a canvas.
* ``build_xlsx_preview`` is the dependency-free HTML table fallback.
"""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import uuid
import xml.etree.ElementTree as ElementTree
from datetime import date, datetime, time
from pathlib import Path
from typing import Optional

from openpyxl import load_workbook
from openpyxl.styles.colors import COLOR_INDEX
from openpyxl.utils import get_column_letter
from openpyxl.utils.cell import column_index_from_string, coordinate_from_string
from openpyxl.worksheet.page import PageMargins
from openpyxl.worksheet.properties import PageSetupProperties

# HTML fallback limits.
MAX_PREVIEW_ROWS = 500
MAX_PREVIEW_COLUMNS = 80
MAX_CELL_CHARACTERS = 1000
DEFAULT_COLUMN_WIDTH = 8.43
DEFAULT_ROW_HEIGHT = 15.0

# Snapshot limits.
MAX_SNAPSHOT_ROWS = 5000
MAX_SNAPSHOT_COLUMNS = 256

EXCEL_EPOCH = datetime(1899, 12, 30)
MAX_DIGIT_WIDTH = 7
PDF_CACHE_SUFFIX = ".preview.pdf"
LIBREOFFICE_TIMEOUT_SECONDS = 120

# Univer style enums (verified against @univerjs/core 1.7.0).
UNIVER_BORDER = {
    "thin": 1,
    "hair": 2,
    "dotted": 3,
    "dashed": 4,
    "dashDot": 5,
    "dashDotDot": 6,
    "double": 7,
    "medium": 8,
    "mediumDashed": 9,
    "mediumDashDot": 10,
    "mediumDashDotDot": 11,
    "slantDashDot": 12,
    "thick": 13,
}
UNIVER_HORIZONTAL = {"left": 1, "center": 2, "centerContinuous": 2, "right": 3, "justify": 4, "distributed": 6}
UNIVER_VERTICAL = {"top": 1, "center": 2, "bottom": 3}
UNIVER_STRING, UNIVER_NUMBER, UNIVER_BOOLEAN = 1, 2, 3

# Excel cell theme indexes: 0=Background 1, 1=Text 1, 2=Background 2, 3=Text 2, then accents.
# Values point into the theme scheme order (dk1, lt1, dk2, lt2, accent1-6, hlink, folHlink).
THEME_SLOTS = (1, 0, 3, 2, 4, 5, 6, 7, 8, 9, 10, 11)
THEME_FALLBACK = {0: "FFFFFF", 1: "000000"}


class SnapshotError(ValueError):
    """Raised when a workbook cannot be rendered."""


# ------------------------------------------------------------------ colors


def _hex6(value) -> str:
    """Return the last six hex digits of an ARGB string, or an empty string."""
    if isinstance(value, str) and len(value) >= 6:
        return value[-6:].upper()
    return ""


def _tint(value: str, tint: float) -> str:
    """Apply an Excel tint (negative darkens, positive lightens) to ``#RRGGBB``-free hex."""
    if not value or not tint:
        return value
    try:
        channels = [int(value[index : index + 2], 16) for index in (0, 2, 4)]
    except ValueError:
        return value
    if tint < 0:
        shaded = [round(channel * (1 + tint)) for channel in channels]
    else:
        shaded = [round(channel + (255 - channel) * tint) for channel in channels]
    return "".join("{:02X}".format(max(0, min(255, channel))) for channel in shaded)


def theme_palette(workbook) -> list:
    """Return theme colors in scheme order, or an empty list when the theme is unavailable."""
    raw = getattr(workbook, "loaded_theme", None)
    if not raw:
        return []
    try:
        if isinstance(raw, str):
            raw = raw.encode("utf-8")
        root = ElementTree.fromstring(raw)
    except (ElementTree.ParseError, ValueError, UnicodeEncodeError):
        return []
    scheme = next((node for node in root.iter() if node.tag.endswith("}clrScheme")), None)
    if scheme is None:
        return []
    palette = []
    for slot in scheme:
        resolved = ""
        for child in slot:
            if child.tag.endswith("}srgbClr"):
                resolved = _hex6(child.get("val"))
            elif child.tag.endswith("}sysClr"):
                resolved = _hex6(child.get("lastClr"))
        palette.append(resolved)
    return palette


def color_hex(color, palette: list, fallback: str = "") -> str:
    """Resolve an openpyxl color (RGB, indexed or theme) to ``RRGGBB`` without a leading ``#``."""
    if color is None:
        return fallback
    kind = getattr(color, "type", None)
    value = ""
    if kind == "theme":
        try:
            index = THEME_SLOTS[int(color.theme)]
        except (IndexError, TypeError, ValueError):
            index = -1
        if 0 <= index < len(palette):
            value = palette[index]
        if not value:
            value = THEME_FALLBACK.get(getattr(color, "theme", None), "")
    elif kind == "indexed":
        try:
            value = _hex6(COLOR_INDEX[color.indexed])
        except (IndexError, TypeError):
            value = ""
    else:
        value = _hex6(getattr(color, "rgb", None))
    value = value or fallback
    return _tint(value, getattr(color, "tint", 0.0) or 0.0)


# ------------------------------------------------------------------ shared geometry


def _excel_serial(value) -> float:
    if isinstance(value, datetime):
        delta = value - EXCEL_EPOCH
        return delta.days + (delta.seconds + delta.microseconds / 1_000_000) / 86400
    if isinstance(value, date):
        return float((value - EXCEL_EPOCH.date()).days)
    if isinstance(value, time):
        return (value.hour * 3600 + value.minute * 60 + value.second + value.microsecond / 1_000_000) / 86400
    return 0.0


def column_pixels(width: float) -> int:
    """Convert an Excel column width (characters) to pixels for an 11pt default font."""
    return int(math.trunc(((256 * width + math.trunc(128 / MAX_DIGIT_WIDTH)) / 256) * MAX_DIGIT_WIDTH))


def row_pixels(height: float) -> int:
    """Convert an Excel row height (points) to pixels."""
    return max(2, int(round(height * 4 / 3)))


# ------------------------------------------------------------------ PDF rendering


def find_libreoffice() -> str:
    """Return the LibreOffice executable used for XLSX to PDF conversion, or an empty string."""
    configured = (os.getenv("LIBREOFFICE_PATH") or "").strip()
    if configured and os.access(configured, os.X_OK):
        return configured
    for candidate in ("/Applications/LibreOffice.app/Contents/MacOS/soffice", "/usr/bin/soffice", "/usr/bin/libreoffice"):
        if os.access(candidate, os.X_OK):
            return candidate
    return shutil.which("soffice") or shutil.which("libreoffice") or ""


def _text_pixels(cell) -> int:
    """Estimate the rendered width of a text cell in pixels."""
    size = float(getattr(cell.font, "sz", None) or 11) * 4 / 3
    bold = 1.08 if getattr(cell.font, "b", False) else 1.0
    return int(sum(size * (1.05 if ord(char) > 0x2E7F else 0.6) for char in str(cell.value)) * bold)


def _widen_centered_text(sheet) -> None:
    """Widen columns whose centred or right-aligned text does not fit.

    Unlike Excel, the PDF converter does not let centred text spill to the left, so long
    labels would be cut on both sides. Left-aligned text may still overflow to the right.
    """
    merged = {cell.coordinate for cell_range in sheet.merged_cells.ranges for row in sheet[cell_range.coord] for cell in row}
    needed = {}
    for row in sheet.iter_rows(min_row=1, max_row=min(sheet.max_row or 0, MAX_SNAPSHOT_ROWS)):
        for cell in row:
            if not isinstance(cell.value, str) or not cell.value or cell.coordinate in merged:
                continue
            alignment = cell.alignment
            if alignment is None or alignment.horizontal not in ("center", "centerContinuous", "right", "distributed"):
                continue
            if alignment.wrap_text or alignment.shrink_to_fit:
                continue
            needed[cell.column] = max(needed.get(cell.column, 0), _text_pixels(cell))

    for column, text_pixels in needed.items():
        letter = get_column_letter(column)
        dimension = sheet.column_dimensions[letter]
        current = column_pixels(float(dimension.width or sheet.sheet_format.defaultColWidth or DEFAULT_COLUMN_WIDTH))
        target = min(560, text_pixels + 18)
        if target > current:
            dimension.width = max(dimension.width or 0, (target - 5) / MAX_DIGIT_WIDTH)


def _print_ready_workbook(source: Path, target: Path) -> None:
    """Keep only the first worksheet and lay it out for one-page-wide, centred PDF output."""
    workbook = load_workbook(source, read_only=False, data_only=False, keep_links=False)
    try:
        for worksheet in workbook.worksheets[1:]:
            workbook.remove(worksheet)
        sheet = workbook.worksheets[0]
        _widen_centered_text(sheet)
        sheet.page_setup.orientation = "landscape"
        sheet.page_setup.paperSize = sheet.PAPERSIZE_A4
        sheet.page_setup.fitToWidth = 1
        sheet.page_setup.fitToHeight = 0
        sheet.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=True)
        sheet.print_options.horizontalCentered = True
        sheet.page_margins = PageMargins(left=0.25, right=0.25, top=0.35, bottom=0.35, header=0.2, footer=0.2)
        workbook.save(target)
    finally:
        workbook.close()


def build_xlsx_pdf(source: Path, destination: Path) -> bool:
    """Convert the first worksheet of ``source`` to a PDF at ``destination``.

    Returns ``False`` when LibreOffice is not installed or the conversion fails.
    """
    executable = find_libreoffice()
    if not executable:
        return False
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="xlsx-pdf-") as temp_dir:
        temp = Path(temp_dir)
        workbook_path = temp / "sheet.xlsx"
        _print_ready_workbook(source, workbook_path)
        try:
            result = subprocess.run(
                [
                    executable,
                    "--headless",
                    "-env:UserInstallation=file://" + str(temp / "profile"),
                    "--convert-to",
                    "pdf",
                    "--outdir",
                    str(temp),
                    str(workbook_path),
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=LIBREOFFICE_TIMEOUT_SECONDS,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return False
        generated = temp / "sheet.pdf"
        if result.returncode != 0 or not generated.is_file():
            return False
        partial = destination.with_name(destination.name + ".{}.part".format(uuid.uuid4().hex))
        shutil.copyfile(generated, partial)
        os.replace(partial, destination)
    return True


def cached_xlsx_pdf(source: Path) -> Optional[Path]:
    """Return a PDF of the first worksheet, generating it when missing or older than the source."""
    destination = source.with_name(source.name + PDF_CACHE_SUFFIX)
    try:
        if destination.is_file() and destination.stat().st_mtime >= source.stat().st_mtime:
            return destination
    except OSError:
        return None
    return destination if build_xlsx_pdf(source, destination) else None


# --------------------------------------------------------- Univer snapshot builder


class _StyleTable:
    """Deduplicate style objects; cells reference them by id."""

    def __init__(self) -> None:
        self.styles = {}
        self.index = {}

    def ref(self, style: dict) -> Optional[str]:
        if not style:
            return None
        key = json.dumps(style, sort_keys=True, separators=(",", ":"))
        found = self.index.get(key)
        if found is None:
            found = "s{}".format(len(self.styles))
            self.index[key] = found
            self.styles[found] = style
        return found


def _univer_style(cell, palette: list) -> dict:
    style = {}

    font = cell.font
    if font is not None:
        name = str(font.name or "").strip()
        if name:
            style["ff"] = name[:64]
        if font.sz:
            style["fs"] = min(96, max(6, round(float(font.sz), 1)))
        if font.b:
            style["bl"] = 1
        if font.i:
            style["it"] = 1
        text_color = color_hex(getattr(font, "color", None), palette)
        if text_color:
            style["cl"] = {"rgb": "#" + text_color}
        if font.u:
            style["ul"] = {"s": 1}
        if font.strike:
            style["st"] = {"s": 1}

    fill = cell.fill
    if fill is not None and fill.patternType == "solid":
        background = color_hex(getattr(fill, "fgColor", None), palette)
        if background:
            style["bg"] = {"rgb": "#" + background}

    border = cell.border
    if border is not None:
        edges = {}
        for side, name in (("top", "t"), ("bottom", "b"), ("left", "l"), ("right", "r")):
            edge = getattr(border, side, None)
            if edge is not None and edge.style and edge.style in UNIVER_BORDER:
                edges[name] = {
                    "s": UNIVER_BORDER[edge.style],
                    "cl": {"rgb": "#" + color_hex(getattr(edge, "color", None), palette, "000000")},
                }
        if edges:
            style["bd"] = edges

    alignment = cell.alignment
    if alignment is not None:
        horizontal = UNIVER_HORIZONTAL.get(alignment.horizontal or "", 0)
        if horizontal:
            style["ht"] = horizontal
        vertical = UNIVER_VERTICAL.get(alignment.vertical or "", 0)
        if vertical:
            style["vt"] = vertical
        if alignment.wrap_text:
            style["tb"] = 3
        elif alignment.shrink_to_fit:
            style["tb"] = 2
        rotation = getattr(alignment, "text_rotation", 0) or 0
        if rotation == 255:
            style["tr"] = {"a": 0, "v": 1}
        elif rotation:
            style["tr"] = {"a": rotation if rotation <= 90 else -(rotation - 90), "v": 0}

    return style


def _formula_text(value) -> str:
    """Return a formula including its leading ``=``, accepting plain and array formulas."""
    text = getattr(value, "text", None) if not isinstance(value, (str, int, float, type(None))) else value
    if isinstance(text, str) and text.startswith("="):
        return text[:MAX_CELL_CHARACTERS]
    return ""


def _cell_entry(value, formula_cell, number_format: str) -> dict:
    """Return value/type/formula fields for one cell, without its style."""
    entry = {}
    if isinstance(value, bool):
        entry = {"v": 1 if value else 0, "t": UNIVER_BOOLEAN}
    elif isinstance(value, (datetime, date, time)):
        entry = {"v": round(_excel_serial(value), 8), "t": UNIVER_NUMBER}
    elif isinstance(value, (int, float)):
        if not (isinstance(value, float) and (math.isnan(value) or math.isinf(value))):
            entry = {"v": value, "t": UNIVER_NUMBER}
    elif isinstance(value, str):
        entry = {"v": value[:MAX_CELL_CHARACTERS], "t": UNIVER_STRING}

    # Keep the cached result; only hand the formula to Univer when the file has none.
    formula = _formula_text(getattr(formula_cell, "value", None))
    if formula and "v" not in entry:
        entry["f"] = formula
    return entry


def _number_pattern(value, number_format: str) -> str:
    """Return the Excel number pattern; plain numbers in General format keep General."""
    if number_format and number_format != "General":
        return number_format
    if isinstance(value, time):
        return "hh:mm:ss"
    if isinstance(value, datetime):
        return "yyyy-mm-dd hh:mm:ss" if (value.hour or value.minute or value.second) else "yyyy-mm-dd"
    if isinstance(value, date):
        return "yyyy-mm-dd"
    return "General"


def build_workbook_snapshot(path: Path, title: str = "") -> dict:
    """Convert the first worksheet of ``path`` into an Univer workbook snapshot."""
    try:
        values_book = load_workbook(path, read_only=False, data_only=True, keep_links=False)
        try:
            formulas_book = load_workbook(path, read_only=False, data_only=False, keep_links=False)
        except Exception:
            values_book.close()
            raise
    except Exception as exc:  # invalid archives, unreadable XML and similar
        raise SnapshotError("The file is not a valid XLSX workbook.") from exc

    try:
        sheet = values_book.worksheets[0]
        formula_sheet = formulas_book.worksheets[0]
        palette = theme_palette(formulas_book)

        total_rows = int(sheet.max_row or 0)
        total_columns = int(sheet.max_column or 0)
        row_cap = min(total_rows, MAX_SNAPSHOT_ROWS)
        column_cap = min(total_columns, MAX_SNAPSHOT_COLUMNS)

        sheet_format = sheet.sheet_format
        default_width = float(getattr(sheet_format, "defaultColWidth", None) or DEFAULT_COLUMN_WIDTH)
        default_height = float(getattr(sheet_format, "defaultRowHeight", None) or DEFAULT_ROW_HEIGHT)

        column_data = {}
        for key, dimension in (sheet.column_dimensions or {}).items():
            if not (dimension.hidden or dimension.width):
                continue
            first = int(dimension.min or column_index_from_string(key))
            last = int(dimension.max or first)
            entry = {}
            if dimension.width:
                entry["w"] = column_pixels(float(dimension.width))
            if dimension.hidden:
                entry["hd"] = 1
            for index in range(first, min(last, column_cap) + 1):
                column_data[index - 1] = dict(entry)

        merges = [
            {
                "startRow": cell_range.min_row - 1,
                "startColumn": cell_range.min_col - 1,
                "endRow": min(cell_range.max_row, row_cap) - 1,
                "endColumn": min(cell_range.max_col, column_cap) - 1,
            }
            for cell_range in sheet.merged_cells.ranges
            if cell_range.min_row <= row_cap and cell_range.min_col <= column_cap
        ]

        table = _StyleTable()
        cell_data = {}
        row_data = {}
        value_rows = sheet.iter_rows(min_row=1, max_row=row_cap, max_col=column_cap)
        formula_rows = formula_sheet.iter_rows(min_row=1, max_row=row_cap, max_col=column_cap)
        for row_index, (value_row, formula_row) in enumerate(zip(value_rows, formula_rows)):
            dimension = sheet.row_dimensions[row_index + 1]
            if dimension.hidden:
                row_data[row_index] = {"hd": 1}
            elif dimension.height:
                row_data[row_index] = {"h": row_pixels(float(dimension.height))}

            for column_index, (cell, formula_cell) in enumerate(zip(value_row, formula_row)):
                entry = _cell_entry(cell.value, formula_cell, cell.number_format or "General")
                style = _univer_style(cell, palette)
                if entry.get("t") == UNIVER_NUMBER:
                    pattern = _number_pattern(cell.value, cell.number_format or "General")
                    if pattern != "General":
                        style["n"] = {"pattern": pattern}
                style_ref = table.ref(style)
                if style_ref:
                    entry["s"] = style_ref
                if entry:
                    cell_data.setdefault(row_index, {})[column_index] = entry

        tab_color = color_hex(getattr(getattr(sheet, "sheet_properties", None), "tabColor", None), palette)
        freeze = {"xSplit": 0, "ySplit": 0, "startRow": -1, "startColumn": -1}
        freeze_cell = sheet.freeze_panes
        if isinstance(freeze_cell, str):
            try:
                column_letters, row_number = coordinate_from_string(freeze_cell)
                column_index = column_index_from_string(column_letters) - 1
                row_number = int(row_number) - 1
                freeze = {
                    "xSplit": column_index,
                    "ySplit": row_number,
                    "startRow": row_number,
                    "startColumn": column_index,
                }
            except (ValueError, TypeError):
                pass

        worksheet = {
            "id": "sheet-1",
            "name": sheet.title or "Sheet1",
            "tabColor": "#" + tab_color if tab_color else "",
            "hidden": 0,
            "rowCount": max(1, row_cap),
            "columnCount": max(1, column_cap),
            "defaultColumnWidth": column_pixels(default_width),
            "defaultRowHeight": row_pixels(default_height),
            "freeze": freeze,
            "mergeData": merges,
            "cellData": cell_data,
            "rowData": row_data,
            "columnData": column_data,
            "showGridlines": 0 if getattr(sheet.sheet_view, "showGridLines", True) is False else 1,
            "rowHeader": {"width": 46, "hidden": 0},
            "columnHeader": {"height": 20, "hidden": 0},
            "rightToLeft": 0,
        }
        return {
            "id": "bill-preview",
            "sheetOrder": ["sheet-1"],
            "name": title or path.stem,
            "styles": table.styles,
            "sheets": {"sheet-1": worksheet},
            "sheetCount": len(values_book.worksheets),
            "truncated": total_rows > row_cap or total_columns > column_cap,
            "cell_count": sum(len(row) for row in cell_data.values()),
            "limits": {"rows": MAX_SNAPSHOT_ROWS, "columns": MAX_SNAPSHOT_COLUMNS},
        }
    finally:
        values_book.close()
        formulas_book.close()


# ------------------------------------------------------------- HTML table fallback


def _number_and_date_text(cell, value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S" if (value.hour or value.minute or value.second) else "%Y-%m-%d")
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, (int, float)):
        number_format = cell.number_format or ""
        if "%" in number_format:
            decimals = 0
            if "." in number_format:
                decimals = len(number_format.split(".", 1)[1].split("%", 1)[0].rstrip("0"))
            return "{:.{precision}f}%".format(value * 100, precision=decimals)
        decimals = 0
        if "." in number_format:
            decimals = len(number_format.split(".", 1)[1].split(";", 1)[0].rstrip("0"))
        prefix = ""
        for symbol in ("$", "€", "¥", "£"):
            if symbol in number_format:
                prefix = symbol
                break
        body = "{:,.{precision}f}".format(value, precision=decimals)
        if value < 0 and "(" in number_format and ")" in number_format:
            return "{}({})".format(prefix, body[1:])
        return prefix + body
    return str(value)[:MAX_CELL_CHARACTERS]


def _css_border(side, palette: list) -> str:
    if not side or not side.style:
        return ""
    width = 2 if side.style in ("medium", "thick") else 1
    line_style = "solid"
    if "dash" in side.style:
        line_style = "dashed"
    elif "dot" in side.style:
        line_style = "dotted"
    elif side.style == "double":
        line_style = "double"
    return "{}px {} #{}".format(width, line_style, color_hex(getattr(side, "color", None), palette, "000000"))


def _css_style(cell, value, palette: list) -> str:
    styles = []
    font = cell.font
    font_name = re.sub(r"[^A-Za-z0-9 _,-]", "", str(font.name or ""))[:40]
    if font_name:
        styles.append("font-family:'{}'".format(font_name))
    if font.sz:
        styles.append("font-size:{}pt".format(min(48, max(6, float(font.sz)))))
    if font.b:
        styles.append("font-weight:700")
    if font.i:
        styles.append("font-style:italic")
    text_color = color_hex(getattr(font, "color", None), palette)
    if text_color:
        styles.append("color:#{}".format(text_color))
    if font.u:
        styles.append("text-decoration:underline")
    if font.strike:
        styles.append("text-decoration:line-through")

    fill = cell.fill
    if fill is not None and fill.patternType == "solid":
        background = color_hex(getattr(fill, "fgColor", None), palette)
        if background:
            styles.append("background-color:#{}".format(background))

    border = cell.border
    if border is not None:
        styles.extend(
            "border-{}:{}".format(name, _css_border(getattr(border, name, None), palette))
            for name in ("left", "right", "top", "bottom")
            if _css_border(getattr(border, name, None), palette)
        )

    alignment = cell.alignment
    if alignment is not None:
        if alignment.horizontal in ("left", "center", "right", "justify", "distributed"):
            styles.append("text-align:{}".format(alignment.horizontal))
        elif isinstance(value, (int, float)):
            styles.append("text-align:right")
        if alignment.vertical in ("top", "center", "bottom"):
            styles.append("vertical-align:{}".format(alignment.vertical))
        styles.append("white-space:pre-wrap" if alignment.wrap_text else "white-space:nowrap")
    return ";".join(styles)


def build_xlsx_preview(path: Path) -> dict:
    """Return styled cells from only the first worksheet, safe for Jinja HTML escaping."""
    workbook = load_workbook(path, read_only=False, data_only=True, keep_links=False)
    try:
        worksheet = workbook.worksheets[0]
        palette = theme_palette(workbook)
        max_row = min(worksheet.max_row or 0, MAX_PREVIEW_ROWS)
        max_col = min(worksheet.max_column or 0, MAX_PREVIEW_COLUMNS)
        merged = {}
        skipped = set()
        for cell_range in worksheet.merged_cells.ranges:
            for row in range(cell_range.min_row, cell_range.max_row + 1):
                for column in range(cell_range.min_col, cell_range.max_col + 1):
                    if row == cell_range.min_row and column == cell_range.min_col:
                        merged[(row, column)] = (
                            min(cell_range.max_row, max_row) - row + 1,
                            min(cell_range.max_col, max_col) - column + 1,
                        )
                    else:
                        skipped.add((row, column))

        rows = []
        for row_index in range(1, max_row + 1):
            if worksheet.row_dimensions[row_index].hidden:
                continue
            cells = []
            row_height = worksheet.row_dimensions[row_index].height
            for column_index in range(1, max_col + 1):
                if (row_index, column_index) in skipped:
                    continue
                cell = worksheet.cell(row_index, column_index)
                rowspan, colspan = merged.get((row_index, column_index), (1, 1))
                cells.append(
                    {
                        "text": _number_and_date_text(cell, cell.value),
                        "style": _css_style(cell, cell.value, palette),
                        "rowspan": max(1, rowspan),
                        "colspan": max(1, colspan),
                    }
                )
            rows.append({"cells": cells, "height": row_pixels(float(row_height)) if row_height else None})

        widths = []
        for column_index in range(1, max_col + 1):
            letter = get_column_letter(column_index)
            width = worksheet.column_dimensions[letter].width or DEFAULT_COLUMN_WIDTH
            widths.append(max(48, min(240, column_pixels(float(width)))))
        return {
            "sheets": [
                {
                    "name": worksheet.title,
                    "rows": rows,
                    "widths": widths,
                    "truncated": bool(
                        (worksheet.max_row or 0) > MAX_PREVIEW_ROWS or (worksheet.max_column or 0) > MAX_PREVIEW_COLUMNS
                    ),
                }
            ],
            "sheetCount": len(workbook.worksheets),
            "max_rows": MAX_PREVIEW_ROWS,
            "max_columns": MAX_PREVIEW_COLUMNS,
        }
    finally:
        workbook.close()
