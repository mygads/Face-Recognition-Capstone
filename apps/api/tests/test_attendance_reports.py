from __future__ import annotations

import asyncio
import csv
import os
from collections.abc import Generator, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, time, timedelta
from io import BytesIO, StringIO
from threading import Event
from typing import cast
from unittest.mock import patch
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import httpx
import pytest
from openpyxl import load_workbook
from sqlalchemy import Connection, Engine, create_engine, event, select
from sqlalchemy.engine.interfaces import DBAPICursor, ExecutionContext
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool
from sqlalchemy.schema import CreateSchema, DropSchema

from presensi_api.api.security.dependencies import get_current_user
from presensi_api.api.security.roles import AuthenticatedUser, Permission, RoleCode
from presensi_api.api.v1.schemas.reports import AttendanceReportRow
from presensi_api.attendance_export import attendance_csv, attendance_xlsx
from presensi_api.db.base import Base
from presensi_api.db.models import (
    AttendanceRecord,
    AttendanceSession,
    Laboratory,
    PracticumSchedule,
    SchoolClass,
    SessionStudent,
    Student,
    User,
)
from presensi_api.db.session import get_db_session
from presensi_api.main import app

ADMIN_ID = UUID("00000000-0000-0000-0000-000000000001")
TEACHER_A_ID = UUID("00000000-0000-0000-0000-000000000002")
TEACHER_B_ID = UUID("00000000-0000-0000-0000-000000000003")
STUDENT_A_ID = UUID("00000000-0000-0000-0000-000000000011")
STUDENT_B_ID = UUID("00000000-0000-0000-0000-000000000012")
STUDENT_C_ID = UUID("00000000-0000-0000-0000-000000000013")
STUDENT_D_ID = UUID("00000000-0000-0000-0000-000000000014")
CLASS_A_ID = UUID("00000000-0000-0000-0000-000000000021")
CLASS_B_ID = UUID("00000000-0000-0000-0000-000000000022")
LAB_A_ID = UUID("00000000-0000-0000-0000-000000000031")
LAB_B_ID = UUID("00000000-0000-0000-0000-000000000032")
SCHEDULE_A_ID = UUID("00000000-0000-0000-0000-000000000041")
SCHEDULE_B_ID = UUID("00000000-0000-0000-0000-000000000042")
SESSION_A_ID = UUID("00000000-0000-0000-0000-000000000051")
SESSION_B_ID = UUID("00000000-0000-0000-0000-000000000052")


@pytest.fixture
def report_database(
    request: pytest.FixtureRequest,
) -> Generator[sessionmaker[Session], None, None]:
    namespace_engine = None
    schema = f"staged_report_{uuid4().hex}"
    if getattr(request, "param", None) == "postgresql":
        url = os.getenv("PRESENSI_TEST_ENROLLMENT_POSTGRES_URL")
        if not url:
            pytest.skip("Disposable PostgreSQL test URL was not configured")
        namespace_engine = create_engine(url)
        with namespace_engine.begin() as conn:
            conn.execute(CreateSchema(schema))
        engine = create_engine(url, connect_args={"options": f"-csearch_path={schema}"})
    else:
        engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)

    def override_db() -> Generator[Session, None, None]:
        with factory() as session:
            yield session

    app.dependency_overrides[get_db_session] = override_db
    with factory.begin() as db:
        admin = User(
            id=ADMIN_ID,
            email="admin@example.test",
            full_name="Test Admin",
            password_hash="test-hash",
        )
        teacher_a = User(
            id=TEACHER_A_ID,
            email="teacher-a@example.test",
            full_name="Teacher A",
            password_hash="test-hash",
        )
        teacher_b = User(
            id=TEACHER_B_ID,
            email="teacher-b@example.test",
            full_name="Teacher B",
            password_hash="test-hash",
        )
        db.add_all(
            [
                admin,
                teacher_a,
                teacher_b,
                Student(
                    id=STUDENT_A_ID,
                    student_number="S-001",
                    full_name='=HYPERLINK("https://example.test","A")',
                ),
                Student(id=STUDENT_B_ID, student_number="S-002", full_name="Student B"),
                Student(id=STUDENT_C_ID, student_number="S-003", full_name="Student C"),
                Student(id=STUDENT_D_ID, student_number="S-004", full_name="Student D"),
                SchoolClass(
                    id=CLASS_A_ID,
                    code="X-A",
                    name="Class A",
                    grade=10,
                    academic_year="2026-2027",
                ),
                SchoolClass(
                    id=CLASS_B_ID,
                    code="X-B",
                    name="Class B",
                    grade=10,
                    academic_year="2026-2027",
                ),
                Laboratory(id=LAB_A_ID, code="LAB-A", name="Lab A"),
                Laboratory(id=LAB_B_ID, code="LAB-B", name="Lab B"),
            ]
        )
        db.flush()
        db.add_all(
            [
                PracticumSchedule(
                    id=SCHEDULE_A_ID,
                    class_id=CLASS_A_ID,
                    laboratory_id=LAB_A_ID,
                    teacher_user_id=TEACHER_A_ID,
                    subject="Chemistry",
                    weekday=1,
                    start_time=time(9),
                    end_time=time(10),
                    timezone_name="Asia/Jakarta",
                    effective_from=date(2026, 1, 1),
                    is_active=True,
                ),
                PracticumSchedule(
                    id=SCHEDULE_B_ID,
                    class_id=CLASS_B_ID,
                    laboratory_id=LAB_B_ID,
                    teacher_user_id=TEACHER_B_ID,
                    subject="Physics",
                    weekday=2,
                    start_time=time(10),
                    end_time=time(11),
                    timezone_name="Asia/Jakarta",
                    effective_from=date(2026, 1, 1),
                    is_active=True,
                ),
            ]
        )
        db.flush()
        db.add_all(
            [
                AttendanceSession(
                    id=SESSION_A_ID,
                    practicum_schedule_id=SCHEDULE_A_ID,
                    opened_by_user_id=TEACHER_A_ID,
                    status="active",
                    opened_at=datetime(2026, 9, 15, 2, tzinfo=UTC),
                    grace_period_minutes=15,
                ),
                AttendanceSession(
                    id=SESSION_B_ID,
                    practicum_schedule_id=SCHEDULE_B_ID,
                    opened_by_user_id=TEACHER_B_ID,
                    status="closed",
                    opened_at=datetime(2026, 9, 24, 2, tzinfo=UTC),
                    closed_at=datetime(2026, 9, 24, 3, tzinfo=UTC),
                    grace_period_minutes=15,
                ),
            ]
        )
        db.flush()
        db.add_all(
            [
                SessionStudent(
                    session_id=SESSION_A_ID,
                    student_id=STUDENT_A_ID,
                    student_number_snapshot="S-001",
                    full_name_snapshot='=HYPERLINK("https://example.test","A")',
                ),
                SessionStudent(
                    session_id=SESSION_A_ID,
                    student_id=STUDENT_B_ID,
                    student_number_snapshot="S-002",
                    full_name_snapshot="Student B",
                ),
                SessionStudent(
                    session_id=SESSION_B_ID,
                    student_id=STUDENT_C_ID,
                    student_number_snapshot="S-003",
                    full_name_snapshot="Student C",
                ),
                SessionStudent(
                    session_id=SESSION_B_ID,
                    student_id=STUDENT_D_ID,
                    student_number_snapshot="S-004",
                    full_name_snapshot="Student D",
                ),
            ]
        )
        db.flush()
        db.add_all(
            [
                AttendanceRecord(
                    session_id=SESSION_A_ID,
                    student_id=STUDENT_A_ID,
                    status="present",
                    source="manual",
                    recorded_at=datetime(2026, 9, 15, 2, 10, tzinfo=UTC),
                ),
                AttendanceRecord(
                    session_id=SESSION_B_ID,
                    student_id=STUDENT_C_ID,
                    status="late",
                    source="manual",
                    recorded_at=datetime(2026, 9, 24, 2, 30, tzinfo=UTC),
                ),
            ]
        )
    try:
        yield factory
    finally:
        app.dependency_overrides.clear()
        engine.dispose()
        if namespace_engine is not None:
            with namespace_engine.begin() as conn:
                conn.execute(DropSchema(schema, cascade=True))
            namespace_engine.dispose()


def principal(role: RoleCode, user_id: UUID) -> AuthenticatedUser:
    return AuthenticatedUser(
        id=user_id,
        email=f"{role.value.lower()}@example.test",
        full_name=role.value,
        roles=frozenset({role}),
    )


def request(
    path: str,
    user: AuthenticatedUser,
    *,
    method: str = "GET",
    json_body: dict[str, object] | None = None,
) -> httpx.Response:
    app.dependency_overrides[get_current_user] = lambda: user

    async def send() -> httpx.Response:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            return await client.request(method, path, json=json_body)

    return asyncio.run(send())


def test_report_filters_and_database_pagination(
    report_database: sessionmaker[Session],
) -> None:
    admin = principal(RoleCode.ADMIN, ADMIN_ID)
    base = "/api/v1/reports/attendance/records?starts_on=2026-09-01&ends_on=2026-09-30"

    all_rows = request(base + "&limit=1&offset=1", admin)
    assert all_rows.status_code == 200
    assert all_rows.json()["pagination"] == {"total": 4, "limit": 1, "offset": 1}
    assert len(all_rows.json()["items"]) == 1

    by_student = request(base + f"&student_id={STUDENT_A_ID}", admin).json()
    assert by_student["pagination"]["total"] == 1
    assert by_student["items"][0]["status"] == "present"
    by_identifier = request(base + "&student_number=s-001", admin).json()
    assert by_identifier["pagination"]["total"] == 1
    assert by_identifier["items"][0]["student_id"] == str(STUDENT_A_ID)

    by_class = request(base + f"&class_id={CLASS_B_ID}", admin).json()
    assert by_class["pagination"]["total"] == 2
    by_lab = request(base + f"&laboratory_id={LAB_A_ID}", admin).json()
    assert by_lab["pagination"]["total"] == 2
    by_session = request(base + f"&session_id={SESSION_B_ID}", admin).json()
    assert by_session["pagination"]["total"] == 2
    by_status = request(base + "&status=absent", admin).json()
    assert by_status["pagination"]["total"] == 1
    assert by_status["items"][0]["student_id"] == str(STUDENT_D_ID)

    outside_range = request(
        "/api/v1/reports/attendance/records?starts_on=2026-10-01&ends_on=2026-10-31",
        admin,
    ).json()
    assert outside_range["pagination"]["total"] == 0


@pytest.mark.parametrize("legacy_close_without_time", [False, True])
def test_closed_through_filters_absences_before_report_pagination(
    report_database: sessionmaker[Session], legacy_close_without_time: bool
) -> None:
    admin = principal(RoleCode.ADMIN, ADMIN_ID)
    cutoff = datetime(2026, 9, 24, 3, tzinfo=UTC)
    with report_database.begin() as db:
        active = db.get(AttendanceSession, SESSION_A_ID)
        finalized = db.get(AttendanceSession, SESSION_B_ID)
        assert active is not None and finalized is not None
        active.opened_at = cutoff - timedelta(minutes=10)
        assert finalized.closed_at is not None
        if legacy_close_without_time:
            finalized.closed_at = None
        later_close = AttendanceSession(
            practicum_schedule_id=SCHEDULE_B_ID,
            opened_by_user_id=TEACHER_B_ID,
            status="closed",
            opened_at=cutoff - timedelta(minutes=15),
            closed_at=cutoff + timedelta(seconds=1),
            grace_period_minutes=15,
        )
        db.add(later_close)
        db.flush()
        db.add_all(
            [
                AttendanceRecord(
                    session_id=SESSION_A_ID,
                    student_id=STUDENT_B_ID,
                    status="absent",
                    source="manual",
                    recorded_at=active.opened_at + timedelta(minutes=5),
                ),
                SessionStudent(
                    session_id=later_close.id,
                    student_id=STUDENT_C_ID,
                    student_number_snapshot="S-003",
                    full_name_snapshot="Student C",
                ),
            ]
        )
    query = "starts_on=2026-09-01&ends_on=2026-09-30&status=absent&limit=1"
    base = "/api/v1/reports/attendance"
    ordinary = request(f"{base}/records?{query}", admin)
    assert ordinary.status_code == 200, ordinary.text
    assert ordinary.json()["pagination"]["total"] == 3
    assert ordinary.json()["items"][0]["student_id"] == str(STUDENT_B_ID)

    closed_query = f"{query}&closed_through=2026-09-24T10:00:00%2B07:00"
    result = request(f"{base}/records?{closed_query}", admin)
    assert result.status_code == 200, result.text
    assert result.json()["pagination"] == {"total": 1, "limit": 1, "offset": 0}
    assert result.json()["items"][0]["student_id"] == str(STUDENT_D_ID)
    counts = request(f"{base}?{closed_query}", admin)
    assert counts.status_code == 200, counts.text
    assert counts.json()["absent_count"] == 1


def test_teacher_report_is_limited_to_owned_schedules(
    report_database: sessionmaker[Session],
) -> None:
    teacher = principal(RoleCode.TEACHER, TEACHER_A_ID)
    base = "/api/v1/reports/attendance?starts_on=2026-09-01&ends_on=2026-09-30"
    summary = request(base, teacher)
    assert summary.status_code == 200
    assert summary.json()["total_rows"] == 2
    assert summary.json()["present_count"] == 1
    assert summary.json()["not_recorded_count"] == 1

    page = request(
        "/api/v1/reports/attendance/records?starts_on=2026-09-01&ends_on=2026-09-30",
        teacher,
    )
    assert page.status_code == 200
    assert {row["session_id"] for row in page.json()["items"]} == {str(SESSION_A_ID)}

    export = request(
        "/api/v1/reports/attendance/export?"
        "starts_on=2026-09-01&ends_on=2026-09-30&format=csv",
        teacher,
    )
    assert export.status_code == 200
    export_rows = list(csv.reader(StringIO(export.text.lstrip("\ufeff"))))
    nis = export_rows[0].index("NIS/NISN")
    assert [row[nis] for row in export_rows[1:]] == ["S-001", "S-002"]


@pytest.mark.parametrize("report_database", ["sqlite", "postgresql"], indirect=True)
def test_csv_and_xlsx_exports_use_report_fixture_safely(
    report_database: sessionmaker[Session],
) -> None:
    admin = principal(RoleCode.ADMIN, ADMIN_ID)
    common = "starts_on=2026-09-01&ends_on=2026-09-30"
    csv_response = request(
        f"/api/v1/reports/attendance/export?{common}&format=csv", admin
    )
    assert csv_response.status_code == 200, csv_response.text
    assert csv_response.headers["content-type"].startswith("text/csv")
    assert (
        "filename*=UTF-8''rekap-presensi-2026-09-01-sampai-2026-09-30.csv"
        in csv_response.headers["content-disposition"]
    )
    csv_rows = list(csv.reader(StringIO(csv_response.text.lstrip("\ufeff"))))
    assert csv_rows[0] == [
        "NIS/NISN",
        "Nama siswa",
        "Kelas",
        "Sesi dibuka (WIB)",
        "Status",
        "Sumber presensi",
        "Waktu datang (WIB)",
        "Terlambat (menit sejak sesi dibuka)",
        "Praktikum",
        "Laboratorium",
        "Guru pengampu",
        "Terakhir dicatat (WIB)",
        "Catatan",
    ]
    assert str(SESSION_A_ID) not in csv_response.text
    assert len(csv_rows) == 5
    name_column = csv_rows[0].index("Nama siswa")
    assert any(row[name_column].startswith("'=") for row in csv_rows[1:])
    expected_statuses = {
        "S-001": "Hadir",
        "S-002": "Belum tercatat",
        "S-003": "Terlambat",
        "S-004": "Alpha",
    }
    assert {
        row[csv_rows[0].index("NIS/NISN")]: row[csv_rows[0].index("Status")]
        for row in csv_rows[1:]
    } == expected_statuses
    sources = {
        "S-001": "Dicatat petugas",
        "S-002": "Menunggu presensi",
        "S-003": "Dicatat petugas",
        "S-004": "Otomatis saat sesi ditutup",
    }
    assert {row[0]: row[5] for row in csv_rows[1:]} == sources

    xlsx_response = request(
        f"/api/v1/reports/attendance/export?{common}&format=xlsx", admin
    )
    assert xlsx_response.status_code == 200
    assert xlsx_response.headers["content-type"].startswith(
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    sheet = load_workbook(BytesIO(xlsx_response.content)).active
    assert sheet is not None
    assert sheet.freeze_panes == "C2"
    assert sheet.auto_filter.ref == "A1:M5"
    assert sheet["D2"].number_format == "dd/mm/yyyy hh:mm:ss"
    assert sheet["D2"].is_date
    workbook_rows = list(sheet.iter_rows(values_only=True))
    assert list(workbook_rows[0]) == csv_rows[0]
    assert {row[0]: row[5] for row in workbook_rows[1:]} == sources
    assert len(workbook_rows) == 5
    xlsx_name_column = workbook_rows[0].index("Nama siswa")
    assert any(str(row[xlsx_name_column]).startswith("'=") for row in workbook_rows[1:])
    assert {
        row[workbook_rows[0].index("NIS/NISN")]: row[workbook_rows[0].index("Status")]
        for row in workbook_rows[1:]
    } == expected_statuses


@pytest.mark.parametrize("report_database", ["sqlite", "postgresql"], indirect=True)
@pytest.mark.parametrize("export_format", ["csv", "xlsx"])
@pytest.mark.parametrize(
    ("status", "label"), [("absent", "Alpha"), ("excused", "Izin")]
)
def test_filtered_manual_status_uses_display_label_only_in_downloads(
    report_database: sessionmaker[Session], export_format: str, status: str, label: str
) -> None:
    with report_database.begin() as db:
        db.add(
            AttendanceRecord(
                session_id=SESSION_B_ID,
                student_id=STUDENT_D_ID,
                status=status,
                source="manual",
                recorded_at=datetime(2026, 9, 24, 2, 45, tzinfo=UTC),
                note="absent",
            )
        )
    teacher = principal(RoleCode.TEACHER, TEACHER_B_ID)
    base = "/api/v1/reports/attendance"
    filters = f"starts_on=2026-09-01&ends_on=2026-09-30&status={status}"
    records = request(f"{base}/records?{filters}", teacher).json()["items"]
    assert [record["status"] for record in records] == [status]
    download = request(f"{base}/export?{filters}&format={export_format}", teacher)
    assert download.status_code == 200
    header: Sequence[object]
    row: Sequence[object]
    if export_format == "csv":
        header, row = csv.reader(StringIO(download.text.lstrip("\ufeff")))
    else:
        workbook = load_workbook(BytesIO(download.content), read_only=True)
        try:
            sheet = workbook["Presensi"]
            header, row = sheet.iter_rows(values_only=True)
        finally:
            workbook.close()
    assert row[header.index("Status")] == label
    assert row[header.index("Sumber presensi")] == "Dicatat petugas"
    assert row[header.index("Catatan")] == "absent"


@pytest.mark.parametrize(
    ("source", "label"),
    [("face_recognition", "Pengenalan wajah"), ("system", "Otomatis oleh sistem")],
)
def test_export_source_and_leading_zero_in_student_number(
    report_database: sessionmaker[Session], source: str, label: str
) -> None:
    admin = principal(RoleCode.ADMIN, ADMIN_ID)
    data = request(
        "/api/v1/reports/attendance/records?starts_on=2026-09-15&ends_on=2026-09-15",
        admin,
    ).json()["items"][0]
    record = AttendanceReportRow.model_validate(
        {**data, "source": source, "student_number": "0012345"}
    )
    zone = ZoneInfo("Asia/Jakarta")
    csv_row = next(
        csv.DictReader(StringIO(attendance_csv([record], zone).lstrip("\ufeff")))
    )
    assert csv_row["Sumber presensi"] == label
    assert csv_row["NIS/NISN"] == "0012345"
    workbook = load_workbook(BytesIO(attendance_xlsx([record], zone)))
    sheet = workbook["Presensi"]
    assert sheet["F2"].value == label
    assert sheet["A2"].value == "0012345"
    assert sheet["A2"].data_type == "s"


def test_teacher_csv_keeps_separators_and_newlines_inside_notes(
    report_database: sessionmaker[Session],
) -> None:
    note = "Izin; bukti diterima, sudah dicek.\nBaris kedua."
    with report_database.begin() as db:
        record = db.scalar(
            select(AttendanceRecord).where(AttendanceRecord.student_id == STUDENT_A_ID)
        )
        assert record is not None
        record.note = note
    teacher = principal(RoleCode.TEACHER, TEACHER_A_ID)
    path = (
        "/api/v1/reports/attendance/export?starts_on=2026-09-15"
        "&ends_on=2026-09-15&format=csv&csv_delimiter="
    )
    response = request(path + "%3B", teacher)
    assert response.status_code == 200
    rows = list(csv.DictReader(StringIO(response.text.lstrip("\ufeff")), delimiter=";"))
    assert len(rows) == 2
    assert len(rows[0]) == 13
    assert rows[0]["Catatan"] == note
    assert rows[0]["Sumber presensi"] == "Dicatat petugas"
    assert request(path + "invalid", teacher).status_code == 422


def test_xlsx_export_can_write_pasted_page_break_without_losing_rows(
    report_database: sessionmaker[Session],
) -> None:
    admin = principal(RoleCode.ADMIN, ADMIN_ID)
    note = "Catatan êtes\fHalaman 2\nSurat dari TU"
    with report_database.begin() as db:
        record = db.scalar(
            select(AttendanceRecord).where(
                AttendanceRecord.session_id == SESSION_A_ID,
                AttendanceRecord.student_id == STUDENT_A_ID,
            )
        )
        assert record is not None
        record.note = note

    path = "/api/v1/reports/attendance/export?starts_on=2026-09-01&ends_on=2026-09-30"
    csv_response = request(f"{path}&format=csv", admin)
    assert csv_response.status_code == 200, csv_response.text
    csv_rows = list(csv.DictReader(StringIO(csv_response.text.lstrip("\ufeff"))))
    assert len(csv_rows) == 4
    assert (
        next(row["Catatan"] for row in csv_rows if row["NIS/NISN"] == "S-001") == note
    )

    xlsx_response = request(f"{path}&format=xlsx", admin)
    assert xlsx_response.status_code == 200, xlsx_response.text
    workbook = load_workbook(BytesIO(xlsx_response.content), read_only=True)
    try:
        sheet = workbook.active
        assert sheet is not None
        headers, *rows = list(sheet.iter_rows(values_only=True))
        assert len(rows) == 4
        by_number = {row[headers.index("NIS/NISN")]: row for row in rows}
        saved_note = by_number["S-001"][headers.index("Catatan")]
        assert saved_note == note.replace("\f", "\ufffd")
    finally:
        workbook.close()


def test_export_rejects_over_cap_without_scanning_everything(
    report_database: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The 413 guard must trigger from a single capped query.

    With the cap lowered to 3 the fixture's 4 rows exceed it by one.
    The endpoint must answer 413 without creating any export models.
    """
    from presensi_api.api.v1.routers import reports as reports_router

    monkeypatch.setattr(reports_router, "MAX_EXPORT_ROWS", 3)
    admin = principal(RoleCode.ADMIN, ADMIN_ID)
    with patch.object(
        reports_router, "_report_row", wraps=reports_router._report_row
    ) as convert:
        response = request(
            "/api/v1/reports/attendance/export?"
            "starts_on=2026-09-01&ends_on=2026-09-30&format=csv",
            admin,
        )
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "report_export_too_large"
    convert.assert_not_called()


def test_export_at_cap_still_succeeds(
    report_database: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exactly MAX rows is allowed; only MAX+1 is rejected."""
    from presensi_api.api.v1.routers import reports as reports_router

    monkeypatch.setattr(reports_router, "MAX_EXPORT_ROWS", 4)
    admin = principal(RoleCode.ADMIN, ADMIN_ID)
    with patch.object(
        reports_router, "_report_row", wraps=reports_router._report_row
    ) as convert:
        response = request(
            "/api/v1/reports/attendance/export?"
            "starts_on=2026-09-01&ends_on=2026-09-30&format=csv",
            admin,
        )
    assert response.status_code == 200
    assert convert.call_count == 4
    assert len(list(csv.DictReader(StringIO(response.text.lstrip("\ufeff"))))) == 4


def test_report_rows_and_exports_surface_teacher_note(
    report_database: sessionmaker[Session],
) -> None:
    """Manual-mark notes must reach TU rekap: JSON rows + CSV/XLSX (R27)."""
    admin = principal(RoleCode.ADMIN, ADMIN_ID)
    with report_database.begin() as db:
        record = db.scalar(
            select(AttendanceRecord).where(
                AttendanceRecord.session_id == SESSION_A_ID,
                AttendanceRecord.student_id == STUDENT_A_ID,
            )
        )
        assert record is not None
        record.note = "=1+1 catat hadir"
    common = "starts_on=2026-09-01&ends_on=2026-09-30"
    rows = request(f"/api/v1/reports/attendance/records?{common}", admin)
    assert rows.status_code == 200, rows.text
    by_student = {row["student_id"]: row for row in rows.json()["items"]}
    assert by_student[str(STUDENT_A_ID)]["note"] == "=1+1 catat hadir"
    assert by_student[str(STUDENT_B_ID)]["note"] is None

    csv_response = request(
        f"/api/v1/reports/attendance/export?{common}&format=csv", admin
    )
    assert csv_response.status_code == 200, csv_response.text
    csv_rows = list(csv.reader(StringIO(csv_response.text.lstrip("\ufeff"))))
    note_column = csv_rows[0].index("Catatan")
    assert any(row[note_column] == "'=1+1 catat hadir" for row in csv_rows[1:])


def test_report_rows_expose_verified_arrival_time(
    report_database: sessionmaker[Session],
) -> None:
    """occurred_at (jam datang terverifikasi) diteruskan ke baris laporan.

    Manual-mark tanpa jam datang yang diketahui tetap null agar UI tidak
    menampilkan durasi palsu.
    """
    admin = principal(RoleCode.ADMIN, ADMIN_ID)
    with report_database.begin() as db:
        record = db.scalar(
            select(AttendanceRecord).where(
                AttendanceRecord.session_id == SESSION_A_ID,
                AttendanceRecord.student_id == STUDENT_A_ID,
            )
        )
        assert record is not None
        record.occurred_at = datetime(2026, 9, 15, 2, 5, tzinfo=UTC)
    common = "starts_on=2026-09-01&ends_on=2026-09-30"
    rows = request(f"/api/v1/reports/attendance/records?{common}", admin)
    assert rows.status_code == 200, rows.text
    by_student = {row["student_id"]: row for row in rows.json()["items"]}
    assert by_student[str(STUDENT_A_ID)]["occurred_at"] == "2026-09-15T02:05:00Z"
    assert by_student[str(STUDENT_C_ID)]["occurred_at"] is None


@pytest.mark.parametrize("export_format", ["csv", "xlsx"])
@pytest.mark.parametrize(
    ("region", "utc_hour"), [("Jakarta", 17), ("Makassar", 16), ("Jayapura", 15)]
)
def test_export_distinguishes_arrival_and_write_time_and_uses_local_date(
    report_database: sessionmaker[Session],
    export_format: str,
    region: str,
    utc_hour: int,
) -> None:
    admin = principal(RoleCode.ADMIN, ADMIN_ID)
    # Indonesia’s three local date boundaries fall on the previous UTC date.
    first = datetime(2026, 9, 14, utc_hour, tzinfo=UTC)
    next_day = first + timedelta(days=1)
    with report_database.begin() as db:
        included = db.get(AttendanceSession, SESSION_A_ID)
        excluded = db.get(AttendanceSession, SESSION_B_ID)
        assert included is not None and excluded is not None
        included.opened_at = first
        excluded.opened_at = next_day
        excluded.closed_at = next_day + timedelta(hours=1)
        record = db.scalar(
            select(AttendanceRecord).where(
                AttendanceRecord.session_id == SESSION_A_ID,
                AttendanceRecord.student_id == STUDENT_A_ID,
            )
        )
        assert record is not None
        record.occurred_at = first + timedelta(minutes=4)
        record.recorded_at = first + timedelta(minutes=10)

    common = f"starts_on=2026-09-15&ends_on=2026-09-15&timezone_name=Asia%2F{region}"
    records_endpoint = f"/api/v1/reports/attendance/records?{common}"
    response = request(f"{records_endpoint}&limit=1&offset=1", admin)
    assert response.status_code == 200, response.text
    assert response.json()["pagination"] == {"total": 2, "limit": 1, "offset": 1}
    assert response.json()["items"][0]["student_id"] == str(STUDENT_B_ID)

    download = request(
        f"/api/v1/reports/attendance/export?{common}&limit=1&offset=1"
        f"&format={export_format}",
        admin,
    )
    assert download.status_code == 200
    raw: list[list[object]]
    if export_format == "csv":
        raw = [
            list(row) for row in csv.reader(StringIO(download.text.lstrip("\ufeff")))
        ]
        blank = ""
    else:
        with BytesIO(download.content) as data:
            workbook = load_workbook(data, read_only=True)
            sheet = workbook.active
            assert sheet is not None
            # Read-only XLSX omits trailing blank cells from some rows.
            xlsx_header = next(sheet.iter_rows(values_only=True))
            raw = [
                list(row)
                for row in sheet.iter_rows(max_col=len(xlsx_header), values_only=True)
            ]
            workbook.close()
        blank = None
    header, *rows = raw
    by_nis = {row[header.index("NIS/NISN")]: row for row in rows}
    assert set(by_nis) == {"S-001", "S-002"}
    zone = {"Jakarta": "WIB", "Makassar": "WITA", "Jayapura": "WIT"}[region]
    arrived = header.index(f"Waktu datang ({zone})")
    recorded = header.index(f"Terakhir dicatat ({zone})")
    known = by_nis["S-001"]
    missing = by_nis["S-002"]
    local = datetime(2026, 9, 15)
    actual = [
        known[header.index(f"Sesi dibuka ({zone})")],
        known[arrived],
        known[recorded],
    ]
    if export_format == "csv":
        assert actual == [
            "15/09/2026 00:00:00",
            "15/09/2026 00:04:00",
            "15/09/2026 00:10:00",
        ]
    else:
        assert actual == [
            local,
            local + timedelta(minutes=4),
            local + timedelta(minutes=10),
        ]
    assert missing[arrived] == blank
    assert missing[recorded] == blank


def test_report_cutoff_filters_same_day_sessions_before_pagination(
    report_database: sessionmaker[Session],
) -> None:
    admin = principal(RoleCode.ADMIN, ADMIN_ID)
    cutoff = datetime(2026, 9, 15, 2, tzinfo=UTC)
    with report_database.begin() as db:
        earlier = db.get(AttendanceSession, SESSION_A_ID)
        later = db.get(AttendanceSession, SESSION_B_ID)
        assert earlier is not None and later is not None
        earlier.opened_at = cutoff
        later.opened_at = cutoff + timedelta(minutes=1)
        later.closed_at = cutoff + timedelta(hours=1)
    common = "starts_on=2026-09-15&ends_on=2026-09-15&limit=1"
    endpoint = f"/api/v1/reports/attendance/records?{common}"
    unrestricted = request(endpoint, admin)
    assert unrestricted.json()["items"][0]["session_id"] == str(SESSION_B_ID)
    bounded = request(endpoint + "&opened_through=2026-09-15T02%3A00%3A00Z", admin)
    assert bounded.status_code == 200
    assert bounded.json()["pagination"] == {"total": 2, "limit": 1, "offset": 0}
    assert bounded.json()["items"][0]["session_id"] == str(SESSION_A_ID)
    assert (
        request(endpoint + "&opened_through=2026-09-15T02%3A00%3A00", admin).status_code
        == 422
    )


@pytest.mark.parametrize("report_database", ["postgresql"], indirect=True)
def test_report_page_rows_and_total_share_snapshot_during_closed_correction(
    report_database: sessionmaker[Session],
) -> None:
    admin = principal(RoleCode.ADMIN, ADMIN_ID)
    teacher = AuthenticatedUser(
        id=TEACHER_B_ID,
        email="teacher-b@example.test",
        full_name="Teacher B",
        roles=frozenset({RoleCode.TEACHER}),
        extra_permissions=frozenset({Permission.ATTENDANCE_CORRECT_CLOSED}),
    )
    base = "/api/v1/reports/attendance"
    filters = (
        "starts_on=2026-09-24&ends_on=2026-09-24"
        "&timezone_name=Asia%2FJakarta&status=absent"
    )
    received_count = Event()
    continue_read = Event()
    engine = cast(Engine, report_database.kw["bind"])

    def hold_report_result(
        _connection: Connection,
        _cursor: DBAPICursor,
        statement: str,
        _parameters: object,
        _context: ExecutionContext | None,
        _executemany: bool,
    ) -> None:
        if "count(" in statement and "FROM session_students" in statement:
            received_count.set()
            assert continue_read.wait(10)

    event.listen(engine, "after_cursor_execute", hold_report_result)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            in_flight = pool.submit(request, f"{base}/records?{filters}", admin)
            try:
                assert received_count.wait(5), "report query did not execute"
                corrected = request(
                    f"/api/v1/attendance/sessions/{SESSION_B_ID}/manual-marks",
                    teacher,
                    method="POST",
                    json_body={
                        "student_id": str(STUDENT_D_ID),
                        "status": "present",
                        "note": "Corrected after checking the attendance sheet.",
                    },
                )
                assert corrected.status_code == 201, corrected.text
            finally:
                continue_read.set()
            initial = in_flight.result(timeout=5)
    finally:
        event.remove(engine, "after_cursor_execute", hold_report_result)

    assert initial.status_code == 200, initial.text
    snapshot = initial.json()
    assert snapshot["pagination"]["total"] == 1
    assert len(snapshot["items"]) == 1
    assert snapshot["items"][0]["student_id"] == str(STUDENT_D_ID)
    assert snapshot["items"][0]["status"] == "absent"
    # A new report, summary and export do see the committed correction.
    assert (
        request(f"{base}/records?{filters}", admin).json()["pagination"]["total"] == 0
    )
    assert request(f"{base}?{filters}", admin).json()["absent_count"] == 0
    exported = request(f"{base}/export?{filters}&format=csv", admin)
    assert exported.status_code == 200, exported.text
    assert len(list(csv.reader(StringIO(exported.text.lstrip("\ufeff"))))) == 1


@pytest.mark.parametrize("report_database", ["sqlite", "postgresql"], indirect=True)
def test_empty_page_past_range_keeps_filter_total(
    report_database: sessionmaker[Session],
) -> None:
    admin = principal(RoleCode.ADMIN, ADMIN_ID)
    response = request(
        "/api/v1/reports/attendance/records?"
        "starts_on=2026-09-15&ends_on=2026-09-15&limit=1&offset=99",
        admin,
    )
    assert response.status_code == 200, response.text
    assert response.json() == {
        "items": [],
        "pagination": {"total": 2, "limit": 1, "offset": 99},
    }


@pytest.mark.parametrize("report_database", ["postgresql"], indirect=True)
def test_report_page_and_csv_share_order_for_tied_snapshot_numbers(
    report_database: sessionmaker[Session],
) -> None:
    with report_database.begin() as db:
        row = db.get(
            SessionStudent, {"session_id": SESSION_A_ID, "student_id": STUDENT_B_ID}
        )
        assert row is not None
        row.student_number_snapshot = "S-001"
    admin = principal(RoleCode.ADMIN, ADMIN_ID)
    base = "/api/v1/reports/attendance"
    filters = "starts_on=2026-09-15&ends_on=2026-09-15&limit=1"
    expected = [str(STUDENT_A_ID), str(STUDENT_B_ID)]
    for offset, student_id in enumerate(expected):
        response = request(f"{base}/records?{filters}&offset={offset}", admin)
        assert response.status_code == 200, response.text
        assert response.json()["pagination"]["total"] == 2
        assert [row["student_id"] for row in response.json()["items"]] == [student_id]
    exported = request(f"{base}/export?{filters}&offset=10&format=csv", admin)
    assert exported.status_code == 200, exported.text
    rows = list(csv.DictReader(StringIO(exported.text.lstrip("\ufeff"))))
    assert [row["NIS/NISN"] for row in rows] == ["S-001", "S-001"]
    assert [row["Status"] for row in rows] == ["Hadir", "Belum tercatat"]


@pytest.mark.parametrize("report_database", ["postgresql"], indirect=True)
def test_late_duration_matches_roster_report_and_both_exports(
    report_database: sessionmaker[Session],
) -> None:
    teacher = principal(RoleCode.TEACHER, TEACHER_A_ID)
    with report_database.begin() as db:
        active_session = db.get(AttendanceSession, SESSION_A_ID)
        assert active_session is not None
        opened_at = active_session.opened_at
        known = db.scalar(
            select(AttendanceRecord).where(
                AttendanceRecord.session_id == SESSION_A_ID,
                AttendanceRecord.student_id == STUDENT_A_ID,
            )
        )
        assert known is not None
        known.status = "late"
        known.occurred_at = opened_at + timedelta(minutes=17, seconds=59)
        known.recorded_at = opened_at + timedelta(minutes=26)
        db.add(
            AttendanceRecord(
                session_id=SESSION_A_ID,
                student_id=STUDENT_B_ID,
                status="late",
                source="manual",
                recorded_at=opened_at + timedelta(minutes=29),
            )
        )

    roster = request(f"/api/v1/sessions/{SESSION_A_ID}/roster", teacher)
    assert roster.status_code == 200, roster.text
    roster_minutes = {
        row["student_id"]: row.get("minutes_late") for row in roster.json()
    }
    assert roster_minutes == {str(STUDENT_A_ID): 17, str(STUDENT_B_ID): None}

    base = "/api/v1/reports/attendance"
    filters = "starts_on=2026-09-01&ends_on=2026-09-30&status=late"
    page = request(f"{base}/records?{filters}", teacher)
    assert page.status_code == 200, page.text
    assert page.json()["pagination"]["total"] == 2
    assert {
        row["student_id"]: row.get("minutes_late") for row in page.json()["items"]
    } == roster_minutes

    csv_download = request(f"{base}/export?{filters}&format=csv", teacher)
    assert csv_download.status_code == 200, csv_download.text
    csv_rows = list(csv.DictReader(StringIO(csv_download.text.lstrip("\ufeff"))))
    duration = "Terlambat (menit sejak sesi dibuka)"
    assert {row["NIS/NISN"]: row[duration] for row in csv_rows} == {
        "S-001": "17",
        "S-002": "",
    }

    xlsx_download = request(f"{base}/export?{filters}&format=xlsx", teacher)
    assert xlsx_download.status_code == 200, xlsx_download.text
    workbook = load_workbook(BytesIO(xlsx_download.content), read_only=True)
    try:
        sheet = workbook.active
        assert sheet is not None
        xlsx_rows = sheet.iter_rows(values_only=True)
        header = next(xlsx_rows)
        assert {
            row[header.index("NIS/NISN")]: row[header.index(duration)]
            for row in sheet.iter_rows(min_row=2, max_col=len(header), values_only=True)
        } == {"S-001": 17, "S-002": None}
    finally:
        workbook.close()
