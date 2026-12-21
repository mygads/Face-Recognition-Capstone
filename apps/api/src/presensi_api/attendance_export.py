"""Teacher-facing downloads. Internal identifiers stay in the records API."""

import csv
import re
from datetime import datetime
from io import BytesIO, StringIO
from zoneinfo import ZoneInfo

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from presensi_api.api.v1.schemas.reports import AttendanceReportRow, ReportStatus

_STATUS: dict[ReportStatus, str] = {
    "present": "Hadir",
    "late": "Terlambat",
    "absent": "Alpha",
    "excused": "Izin",
    "not_recorded": "Belum tercatat",
}
_SOURCE = {
    "manual": "Dicatat petugas",
    "face_recognition": "Pengenalan wajah",
    "system": "Otomatis oleh sistem",
}
_ZONE_LABELS = {
    "Asia/Jakarta": "WIB",
    "Asia/Pontianak": "WIB",
    "Asia/Makassar": "WITA",
    "Asia/Jayapura": "WIT",
}
_INVALID_XLSX_TEXT = re.compile(
    r"[\x00-\x08\x0b-\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]"
)

# Keep the same fields, order and local time in both formats.
_COLUMNS = (
    ("student_number", "NIS/NISN", 18),
    ("student_name", "Nama siswa", 32),
    ("class_name", "Kelas", 18),
    ("session_opened_at", "Sesi dibuka ({zone})", 24),
    ("status", "Status", 20),
    ("source", "Sumber presensi", 30),
    ("occurred_at", "Waktu datang ({zone})", 24),
    ("minutes_late", "Terlambat (menit sejak sesi dibuka)", 23),
    ("subject", "Praktikum", 30),
    ("laboratory_name", "Laboratorium", 24),
    ("teacher_name", "Guru pengampu", 30),
    ("recorded_at", "Terakhir dicatat ({zone})", 24),
    ("note", "Catatan", 42),
)


def _headers(zone: ZoneInfo) -> list[str]:
    name = zone.key or "UTC"
    label = _ZONE_LABELS.get(name, name)
    return [title.format(zone=label) for _, title, _ in _COLUMNS]


def _source(row: AttendanceReportRow) -> str:
    if row.source is not None:
        return _SOURCE[row.source]
    if row.status == "absent":
        return "Otomatis saat sesi ditutup"
    return "Menunggu presensi"


def _values(
    row: AttendanceReportRow, zone: ZoneInfo
) -> list[str | int | datetime | None]:
    values = row.model_dump()
    values["status"] = _STATUS[row.status]
    values["source"] = _source(row)
    result: list[str | int | datetime | None] = []
    for key, _, _ in _COLUMNS:
        value = values[key]
        if isinstance(value, datetime):
            # Excel stores wall time without a zone. Convert before removing it.
            value = value.astimezone(zone).replace(tzinfo=None, microsecond=0)
        elif isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
            value = "'" + value
        result.append(value)
    return result


def attendance_csv(
    rows: list[AttendanceReportRow], zone: ZoneInfo, *, delimiter: str = ","
) -> str:
    stream = StringIO(newline="")
    writer = csv.writer(stream, delimiter=delimiter)
    writer.writerow(_headers(zone))
    for row in rows:
        writer.writerow(
            value.strftime("%d/%m/%Y %H:%M:%S")
            if isinstance(value, datetime)
            else value
            for value in _values(row, zone)
        )
    return "\ufeff" + stream.getvalue()


def attendance_xlsx(rows: list[AttendanceReportRow], zone: ZoneInfo) -> bytes:
    workbook = Workbook(write_only=True)
    sheet = workbook.create_sheet("Presensi")
    sheet.freeze_panes = "C2"
    sheet.print_title_rows = "1:1"
    sheet.auto_filter.ref = f"A1:{get_column_letter(len(_COLUMNS))}{len(rows) + 1}"
    sheet.row_dimensions[1].height = 36
    header_fill = PatternFill("solid", fgColor="183B56")
    header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    header_align = Alignment(vertical="center", horizontal="left", wrap_text=True)
    headers = []
    for i, (title, (_, _, width)) in enumerate(zip(_headers(zone), _COLUMNS), 1):
        sheet.column_dimensions[get_column_letter(i)].width = width
        cell = WriteOnlyCell(sheet, value=title)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = header_align
        headers.append(cell)
    sheet.append(headers)
    wrapped = Alignment(vertical="center", wrap_text=True)
    band = PatternFill("solid", fgColor="EFF5FA")
    for index, row in enumerate(rows):
        cells = []
        for value in _values(row, zone):
            if isinstance(value, str):
                # Keep pasted page breaks from making the workbook invalid XML.
                value = _INVALID_XLSX_TEXT.sub("\ufffd", value)
            cell = WriteOnlyCell(sheet, value=value)
            if isinstance(value, datetime):
                cell.number_format = "dd/mm/yyyy hh:mm:ss"
            elif isinstance(value, str):
                cell.alignment = wrapped
            if index % 2:
                cell.fill = band
            cells.append(cell)
        sheet.append(cells)
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()
