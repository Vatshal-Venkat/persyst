"""Turn an uploaded CSV/TSV/XLSX into Parquet tables with inferred column types.

Choices (kept simple on purpose):
- CSV/TSV: one table. The first row is the header. Types are inferred over the whole file by
  DuckDB's CSV reader. UTF-8 is expected; Latin-1 is tried as a fallback.
- XLSX: one table per visible, non-empty sheet (max MAX_SHEETS). The first non-empty row of a
  sheet is its header. Formula cells contribute their cached values, never the formula text.
  Sheets are written to a temporary CSV first so both formats share one typing path.
- Column names are sanitized to snake_case so the model can write plain SQL.
- Formula-looking cells ("=HYPERLINK(...)") are ordinary text. CSV export already defuses them.

All DuckDB work here runs in a locked-down connection that can read only the uploaded file
and write only into the upload's staging directory.
"""

# ruff: noqa: S608  (DuckDB SQL built only from our own paths/names, quoted via duck.py)

from __future__ import annotations

import csv
import datetime as dt
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import duckdb
import openpyxl  # type: ignore[import-untyped]

from app.connectors.engines.files.duck import locked_connection, posix, sql_ident, sql_string
from app.connectors.engines.files.store import sanitize_identifier, unique_name

FileKind = Literal["csv", "tsv", "xlsx"]

MAX_ROWS = 1_000_000
MAX_COLUMNS = 500
MAX_SHEETS = 20
MAX_LINE_BYTES = 1024 * 1024  # one CSV line
MAX_CELL_CHARS = 32_767  # Excel's own limit
MAX_XLSX_UNCOMPRESSED = 400 * 1024 * 1024  # zip-bomb guard

CONTENT_TYPES: dict[FileKind, str] = {
    "csv": "text/csv",
    "tsv": "text/tab-separated-values",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}

# Magic numbers of formats that are definitely not text.
_BINARY_MAGIC = (
    b"PK\x03\x04",  # zip (xlsx, docx, ...)
    b"\xd0\xcf\x11\xe0",  # legacy Office (xls, doc)
    b"%PDF",
    b"\x89PNG",
    b"\xff\xd8\xff",  # jpeg
    b"GIF8",
    b"\x1f\x8b",  # gzip
    b"MZ",  # windows executable
    b"\x7fELF",
    b"PAR1",  # parquet
    b"SQLite format 3",
    b"\xff\xfe",  # UTF-16 BOMs
    b"\xfe\xff",
)


class UploadRejected(Exception):
    """A user-safe reason the file can't be used."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class ConvertedTable:
    base_name: str  # sanitized, not yet made unique within the source
    sheet: str | None
    parquet: Path
    columns: list[tuple[str, str]]  # (name, type)
    rows: int


def detect_kind(filename: str, head: bytes) -> FileKind:
    """Decide the type from the extension AND the content; both must agree."""
    ext = Path(filename).suffix.lower()
    if ext == ".xlsx":
        if not head.startswith(b"PK\x03\x04"):
            raise UploadRejected("wrong_type", "This file isn't a valid .xlsx workbook.")
        return "xlsx"
    if ext in (".csv", ".tsv", ".txt"):
        if head.startswith(_BINARY_MAGIC) or b"\x00" in head:
            raise UploadRejected(
                "wrong_type", "This file doesn't look like CSV text. Save it as UTF-8 CSV."
            )
        return "tsv" if ext == ".tsv" else "csv"
    if ext in (".xls", ".xlsm", ".xlsb"):
        raise UploadRejected("wrong_type", "Save the workbook as .xlsx and upload it again.")
    raise UploadRejected("wrong_type", "Upload a .csv, .tsv or .xlsx file.")


def convert(src: Path, kind: FileKind, filename: str, staging: Path) -> list[ConvertedTable]:
    """Convert `src` into Parquet files inside `staging`. Blocking; run in a thread."""
    stem = sanitize_identifier(Path(filename).stem, fallback="upload")
    if kind == "xlsx":
        return _convert_xlsx(src, stem, staging)
    out = staging / "t0.parquet"
    columns, rows = _csv_to_parquet(src, out, staging, delim="\t" if kind == "tsv" else None)
    return [ConvertedTable(stem, None, out, columns, rows)]


# ---------------------------------------------------------------- CSV


def _first_line(exc: Exception, staging: Path) -> str:
    text = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
    for path in {str(staging), posix(staging), str(staging.parent), posix(staging.parent)}:
        text = text.replace(path, "")
    return text[:300]


def _csv_to_parquet(
    src: Path, out: Path, staging: Path, *, delim: str | None
) -> tuple[list[tuple[str, str]], int]:
    conn = locked_connection(read_files=[src], write_dirs=[staging])
    try:
        rel = ""
        cols: list[Any] = []
        for encoding in ("utf-8", "latin-1"):
            opts = [
                "header = true",
                "sample_size = -1",
                f"max_line_size = {MAX_LINE_BYTES}",
                "strict_mode = false",
                f"encoding = {sql_string(encoding)}",
            ]
            if delim:
                opts.append(f"delim = {sql_string(delim)}")
            rel = f"read_csv({sql_string(posix(src))}, {', '.join(opts)})"
            try:
                cols = conn.execute(f"DESCRIBE SELECT * FROM {rel}").fetchall()
                break
            except duckdb.Error as exc:
                if encoding == "utf-8" and "unicode" in str(exc).lower():
                    continue
                raise UploadRejected(
                    "unreadable", f"We couldn't read this file: {_first_line(exc, staging)}"
                ) from None
        if not cols:
            raise UploadRejected("empty", "The file has no columns.")
        if len(cols) > MAX_COLUMNS:
            raise UploadRejected(
                "too_many_columns", f"Files can have at most {MAX_COLUMNS} columns."
            )

        taken: set[str] = set()
        select = []
        for i, col in enumerate(cols):
            original = str(col[0])
            name = unique_name(sanitize_identifier(original, fallback=f"column_{i + 1}"), taken)
            select.append(f"{sql_ident(original)} AS {sql_ident(name)}")
        try:
            conn.execute(
                f"COPY (SELECT {', '.join(select)} FROM {rel} LIMIT {MAX_ROWS + 1}) "
                f"TO {sql_string(posix(out))} (FORMAT parquet)"
            )
            parquet = f"read_parquet({sql_string(posix(out))})"
            rows = int(conn.execute(f"SELECT count(*) FROM {parquet}").fetchone()[0])  # type: ignore[index]
            described = conn.execute(f"DESCRIBE SELECT * FROM {parquet}").fetchall()
        except duckdb.Error as exc:
            raise UploadRejected(
                "unreadable", f"We couldn't read this file: {_first_line(exc, staging)}"
            ) from None
    finally:
        conn.close()
    if rows > MAX_ROWS:
        raise UploadRejected("too_many_rows", f"Files can have at most {MAX_ROWS:,} rows.")
    return [(str(c[0]), str(c[1])) for c in described], rows


# ---------------------------------------------------------------- XLSX


def _check_zip(src: Path) -> None:
    try:
        with zipfile.ZipFile(src) as zf:
            names = set(zf.namelist())
            total = sum(info.file_size for info in zf.infolist())
    except (zipfile.BadZipFile, OSError):
        raise UploadRejected("wrong_type", "This file isn't a valid .xlsx workbook.") from None
    if "xl/workbook.xml" not in names:
        raise UploadRejected("wrong_type", "This file isn't a valid .xlsx workbook.")
    if total > MAX_XLSX_UNCOMPRESSED:
        raise UploadRejected("too_large", "This workbook is too large once unpacked.")


def _cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, dt.datetime):
        # Excel has no date-only type: midnight datetimes are dates.
        if value.time() == dt.time(0) and value.tzinfo is None:
            return value.date().isoformat()
        return value.isoformat(sep=" ")
    if isinstance(value, (dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, float):
        return repr(value)
    return str(value)[:MAX_CELL_CHARS]


def _sheet_to_csv(ws: Any, target: Path) -> bool:
    """Write one sheet as CSV. Returns False if the sheet has no header row."""
    width = 0
    rows = 0
    with target.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        for values in ws.iter_rows(values_only=True):
            cells = [_cell(v) for v in values]
            if width == 0:
                while cells and cells[-1] == "":
                    cells.pop()
                if not cells:
                    continue  # leading blank rows
                if len(cells) > MAX_COLUMNS:
                    raise UploadRejected(
                        "too_many_columns", f"Sheets can have at most {MAX_COLUMNS} columns."
                    )
                width = len(cells)
                writer.writerow(c or f"column_{i + 1}" for i, c in enumerate(cells))
                continue
            row = (cells + [""] * width)[:width]
            if not any(row):
                continue
            rows += 1
            if rows > MAX_ROWS:
                raise UploadRejected("too_many_rows", f"Sheets can have at most {MAX_ROWS:,} rows.")
            writer.writerow(row)
    return width > 0


def _convert_xlsx(src: Path, stem: str, staging: Path) -> list[ConvertedTable]:
    _check_zip(src)
    try:
        wb = openpyxl.load_workbook(src, read_only=True, data_only=True)
    except UploadRejected:
        raise
    except Exception:
        raise UploadRejected("wrong_type", "This file isn't a valid .xlsx workbook.") from None
    try:
        sheets = [ws for ws in wb.worksheets if ws.sheet_state == "visible"]
        if len(sheets) > MAX_SHEETS:
            raise UploadRejected(
                "too_many_sheets", f"Workbooks can have at most {MAX_SHEETS} sheets."
            )
        written: list[tuple[str, Path]] = []
        for i, ws in enumerate(sheets):
            target = staging / f"sheet{i}.csv"
            try:
                has_data = _sheet_to_csv(ws, target)
            except UploadRejected:
                raise
            except Exception:
                raise UploadRejected(
                    "unreadable", f"We couldn't read the sheet '{str(ws.title)[:60]}'."
                ) from None
            if has_data:
                written.append((str(ws.title), target))
    finally:
        wb.close()
    if not written:
        raise UploadRejected("empty", "The workbook has no data.")

    tables = []
    for i, (sheet, csv_path) in enumerate(written):
        base = stem if len(written) == 1 else sanitize_identifier(f"{stem}_{sheet}", fallback=stem)
        out = staging / f"t{i}.parquet"
        columns, rows = _csv_to_parquet(csv_path, out, staging, delim=",")
        csv_path.unlink(missing_ok=True)
        tables.append(ConvertedTable(base, sheet[:255], out, columns, rows))
    return tables
