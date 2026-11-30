import re
from datetime import UTC, date, datetime, time, timedelta
from typing import Annotated, Any
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy import Integer, and_, case, cast, extract, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.sql import ColumnElement

from presensi_api.api.errors import OPENAPI_ERROR_RESPONSES, ApiProblem
from presensi_api.api.security.dependencies import require_permissions
from presensi_api.api.security.roles import AuthenticatedUser, Permission, RoleCode
from presensi_api.api.security.scope import (
    delegated_schedule_management,
    ensure_schedule_manage,
    laborant_lab_ids,
    teacher_class_ids,
)
from presensi_api.api.v1.schemas.common import DeleteResult, PageResponse, Pagination
from presensi_api.api.v1.schemas.schedules import (
    ScheduleCreateRequest,
    ScheduleDuplicateRequest,
    ScheduleDuplicateResponse,
    ScheduleResponse,
    ScheduleTeacherResponse,
    ScheduleUpdateRequest,
)
from presensi_api.db.models import (
    AttendanceSession,
    AuditLog,
    ClassLaboratory,
    Laboratory,
    PracticumSchedule,
    Role,
    SchoolClass,
    TeacherClassAssignment,
    User,
    UserRole,
)
from presensi_api.db.search import like_contains
from presensi_api.db.session import get_db_session
from presensi_api.display_notify import (
    notify_display_changed,
    pg_notify_display_changed,
)

router = APIRouter(prefix="/schedules", tags=["schedules"])
_MEETING_SUBJECT = re.compile(r"^\s*Pertemuan\s+(\d+)\s*-\s*(.+?)\s*$", re.IGNORECASE)
MAX_DUPLICATE_WEEKS = 52


def _timestamp(value: datetime) -> datetime:
    # SQLite drops tzinfo when materializing DateTime(timezone=True).
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _response(session: Session, schedule: PracticumSchedule) -> ScheduleResponse:
    school_class = session.get(SchoolClass, schedule.class_id)
    laboratory = session.get(Laboratory, schedule.laboratory_id)
    teacher = session.get(User, schedule.teacher_user_id)
    assert school_class is not None and laboratory is not None and teacher is not None
    return ScheduleResponse(
        id=schedule.id,
        class_id=schedule.class_id,
        laboratory_id=schedule.laboratory_id,
        teacher_user_id=schedule.teacher_user_id,
        subject=schedule.subject,
        weekday=schedule.weekday,
        start_time=schedule.start_time,
        end_time=schedule.end_time,
        timezone_name=schedule.timezone_name,
        effective_from=schedule.effective_from,
        effective_through=schedule.effective_through,
        is_active=schedule.is_active,
        class_name=school_class.name,
        laboratory_name=laboratory.name,
        teacher_name=teacher.full_name,
        created_at=_timestamp(schedule.created_at),
        updated_at=_timestamp(schedule.updated_at),
    )


def _meeting_subject(subject: str) -> tuple[int, str]:
    match = _MEETING_SUBJECT.fullmatch(subject)
    if match is None:
        return 1, subject.strip()
    return int(match.group(1)), match.group(2).strip()


def _next_weekday_on_or_after(start: date, weekday: int) -> date:
    return start + timedelta(days=(weekday - start.weekday()) % 7)


def _first_allowed_duplicate_date(schedule: PracticumSchedule, today: date) -> date:
    anchor = _next_weekday_on_or_after(
        max(today, schedule.effective_from), schedule.weekday
    )
    source_has_anchor_occurrence = (
        schedule.effective_through is None or schedule.effective_through >= anchor
    )
    return anchor + timedelta(days=7) if source_has_anchor_occurrence else anchor


def _next_meeting_number(
    session: Session, schedule: PracticumSchedule, base_subject: str
) -> int:
    related = session.scalars(
        select(PracticumSchedule).where(
            PracticumSchedule.class_id == schedule.class_id,
            PracticumSchedule.laboratory_id == schedule.laboratory_id,
            PracticumSchedule.teacher_user_id == schedule.teacher_user_id,
            PracticumSchedule.weekday == schedule.weekday,
            PracticumSchedule.start_time == schedule.start_time,
            PracticumSchedule.end_time == schedule.end_time,
            PracticumSchedule.timezone_name == schedule.timezone_name,
            PracticumSchedule.effective_from >= schedule.effective_from,
        )
    ).all()
    next_number = 2
    for candidate in related:
        candidate_match = _MEETING_SUBJECT.fullmatch(candidate.subject)
        if candidate_match is None or candidate_match.group(2).strip() != base_subject:
            continue
        next_number = max(next_number, int(candidate_match.group(1)) + 1)
    return next_number


def _teacher_role_id(session: Session) -> UUID | None:
    return session.scalar(select(Role.id).where(Role.code == RoleCode.TEACHER.value))


def _validate_references(
    session: Session,
    *,
    class_id: UUID,
    laboratory_id: UUID,
    teacher_user_id: UUID,
    principal: AuthenticatedUser,
    effective_on: date | None = None,
    preserve_existing_assignment: bool = False,
) -> None:
    school_class = session.get(SchoolClass, class_id)
    if school_class is None or not school_class.is_active:
        raise ApiProblem(422, "invalid_schedule_class", "Pilih kelas yang aktif.")

    laboratory = session.get(Laboratory, laboratory_id)
    if laboratory is None or not laboratory.is_active:
        raise ApiProblem(
            422, "invalid_schedule_laboratory", "Pilih laboratorium yang aktif."
        )

    teacher = session.get(User, teacher_user_id)
    teacher_role_id = _teacher_role_id(session)
    has_teacher_role = (
        teacher is not None
        and teacher_role_id is not None
        and session.scalar(
            select(UserRole.user_id).where(
                UserRole.user_id == teacher_user_id,
                UserRole.role_id == teacher_role_id,
            )
        )
        is not None
    )
    if teacher is None or not teacher.is_active or not has_teacher_role:
        raise ApiProblem(
            422, "invalid_schedule_teacher", "Pilih guru dengan akun aktif."
        )

    if delegated_schedule_management(principal):
        if laboratory_id not in laborant_lab_ids(session, principal.id):
            raise ApiProblem(
                403,
                "schedule_laboratory_scope",
                "Laboratorium belum ditugaskan ke akun ini.",
            )
        if not preserve_existing_assignment:
            if session.get(ClassLaboratory, (class_id, laboratory_id)) is None:
                raise ApiProblem(
                    422,
                    "schedule_class_laboratory",
                    "Hubungkan kelas ke laboratorium ini sebelum membuat jadwal.",
                )
            if class_id not in teacher_class_ids(
                session, teacher_user_id, effective_on
            ):
                raise ApiProblem(
                    422,
                    "schedule_teacher_assignment",
                    "Tugaskan guru aktif ke kelas ini pada tanggal jadwal "
                    "terlebih dahulu.",
                )
    elif RoleCode.ADMIN not in principal.roles and teacher_user_id != principal.id:
        raise ApiProblem(
            403,
            "schedule_teacher_scope",
            "Guru hanya dapat mengelola jadwalnya sendiri.",
        )
    if RoleCode.TEACHER in principal.roles and RoleCode.ADMIN not in principal.roles:
        from presensi_api.api.security.scope import teacher_class_ids as _vrtc

        _assigned = _vrtc(session, principal.id)
        if _assigned and class_id not in _assigned:
            raise ApiProblem(
                403,
                "schedule_class_scope",
                "Kelas belum ditugaskan ke akun guru ini.",
            )


def _validate_timezone(timezone_name: str) -> None:
    try:
        ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ApiProblem(422, "invalid_timezone", "Zona waktu tidak dikenal.") from exc


def _check_conflict(
    session: Session,
    *,
    schedule_id: UUID | None,
    class_id: UUID,
    laboratory_id: UUID,
    teacher_user_id: UUID,
    weekday: int,
    start_time: time,
    end_time: time,
    effective_from: date,
    effective_through: date | None,
    is_active: bool,
) -> None:
    if not is_active:
        return

    filters = [
        PracticumSchedule.is_active.is_(True),
        PracticumSchedule.weekday == weekday,
        PracticumSchedule.start_time < end_time,
        PracticumSchedule.end_time > start_time,
        or_(
            PracticumSchedule.effective_through.is_(None),
            PracticumSchedule.effective_through >= effective_from,
        ),
        or_(
            PracticumSchedule.class_id == class_id,
            PracticumSchedule.laboratory_id == laboratory_id,
            PracticumSchedule.teacher_user_id == teacher_user_id,
        ),
    ]
    if effective_through is not None:
        filters.append(PracticumSchedule.effective_from <= effective_through)
    query = select(
        PracticumSchedule.effective_from, PracticumSchedule.effective_through
    ).where(*filters)
    if schedule_id is not None:
        query = query.where(PracticumSchedule.id != schedule_id)
    for other_start, other_end in session.execute(query):
        common_start = max(effective_from, other_start)
        common_end = other_end
        if effective_through is not None and (
            common_end is None or effective_through < common_end
        ):
            common_end = effective_through
        # Overlapping calendar ranges may share only dates on which neither
        # weekly schedule meets. Find the first eligible weekday by offset.
        days_until_meeting = (weekday - common_start.weekday()) % 7
        if (
            common_end is not None
            and days_until_meeting > (common_end - common_start).days
        ):
            continue
        raise ApiProblem(
            409,
            "schedule_conflict",
            "Jadwal bertabrakan untuk kelas, laboratorium, atau guru "
            "pada waktu yang sama.",
        )


@router.get(
    "/teachers",
    response_model=list[ScheduleTeacherResponse],
    responses=OPENAPI_ERROR_RESPONSES,
    summary="List active teachers available for schedules",
)
def list_schedule_teachers(
    principal: Annotated[
        AuthenticatedUser, Depends(require_permissions(Permission.SCHEDULE_READ))
    ],
    session: Annotated[Session, Depends(get_db_session)],
    class_id: UUID | None = None,
    laboratory_id: UUID | None = None,
    effective_on: date | None = None,
) -> list[ScheduleTeacherResponse]:
    if RoleCode.ADMIN not in principal.roles and RoleCode.TEACHER in principal.roles:
        me = session.get(User, principal.id)
        return [
            ScheduleTeacherResponse(
                id=principal.id,
                full_name=principal.full_name,
                opening_mode=me.opening_mode if me else None,
            )
        ]
    teacher_role_id = _teacher_role_id(session)
    if teacher_role_id is None:
        return []
    query = (
        select(User)
        .join(UserRole, UserRole.user_id == User.id)
        .where(UserRole.role_id == teacher_role_id, User.is_active.is_(True))
    )
    if RoleCode.ADMIN not in principal.roles:
        if (
            not delegated_schedule_management(principal)
            or class_id is None
            or laboratory_id is None
            or laboratory_id not in laborant_lab_ids(session, principal.id)
            or session.get(ClassLaboratory, (class_id, laboratory_id)) is None
        ):
            return []
        school_class = session.get(SchoolClass, class_id)
        laboratory = session.get(Laboratory, laboratory_id)
        if (
            not school_class
            or not school_class.is_active
            or not laboratory
            or not laboratory.is_active
        ):
            return []
        active_on = effective_on or datetime.now(ZoneInfo("Asia/Jakarta")).date()
        query = query.join(
            TeacherClassAssignment, TeacherClassAssignment.user_id == User.id
        ).where(
            TeacherClassAssignment.class_id == class_id,
            or_(
                TeacherClassAssignment.starts_on.is_(None),
                TeacherClassAssignment.starts_on <= active_on,
            ),
            or_(
                TeacherClassAssignment.ends_on.is_(None),
                TeacherClassAssignment.ends_on >= active_on,
            ),
        )
    teachers = session.scalars(query.order_by(User.full_name, User.id)).all()
    return [
        ScheduleTeacherResponse(
            id=teacher.id,
            full_name=teacher.full_name,
            opening_mode=teacher.opening_mode,
        )
        for teacher in teachers
    ]


def _has_occurrence_in_date_window(
    starts_on: date | None, ends_on: date | None
) -> ColumnElement[bool]:
    effective_start = PracticumSchedule.effective_from
    effective_end = PracticumSchedule.effective_through
    start = (
        effective_start
        if starts_on is None
        else case((effective_start < starts_on, starts_on), else_=effective_start)
    )
    end = (
        effective_end
        if ends_on is None
        else case(
            (or_(effective_end.is_(None), effective_end > ends_on), ends_on),
            else_=effective_end,
        )
    )
    # SQL dow uses Sunday=0; schedules store Monday=0. Dates have no
    # timezone, so the epoch delta is the calendar distance in 86400s days.
    first_day = (cast(extract("dow", start), Integer) + 6) % 7
    until_meeting = (cast(PracticumSchedule.weekday, Integer) - first_day + 7) % 7
    return or_(
        end.is_(None),
        until_meeting * 86400 <= extract("epoch", end) - extract("epoch", start),
    )


@router.get(
    "",
    response_model=PageResponse[ScheduleResponse],
    responses=OPENAPI_ERROR_RESPONSES,
    summary="List practicum schedules",
)
def list_schedules(
    principal: Annotated[
        AuthenticatedUser, Depends(require_permissions(Permission.SCHEDULE_READ))
    ],
    session: Annotated[Session, Depends(get_db_session)],
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    search: Annotated[str | None, Query(min_length=1, max_length=120)] = None,
    weekday: Annotated[int | None, Query(ge=0, le=6)] = None,
    starts_on: date | None = None,
    ends_on: date | None = None,
    is_active: bool | None = None,
    class_id: UUID | None = None,
    laboratory_id: UUID | None = None,
) -> PageResponse[ScheduleResponse]:
    if starts_on is not None and ends_on is not None and starts_on > ends_on:
        raise ApiProblem(
            422,
            "invalid_schedule_date_range",
            "Tanggal mulai filter tidak boleh setelah tanggal akhir.",
        )
    filters: list[Any] = []
    if RoleCode.ADMIN not in principal.roles:
        if RoleCode.TEACHER in principal.roles:
            from presensi_api.api.security.scope import teacher_class_ids as _stc

            _sc = _stc(session, principal.id)
            if _sc:
                filters.append(
                    (PracticumSchedule.class_id.in_(_sc))
                    | (PracticumSchedule.teacher_user_id == principal.id)
                )
            else:
                filters.append(PracticumSchedule.teacher_user_id == principal.id)
        elif RoleCode.LABORANT in principal.roles:
            from presensi_api.api.security.scope import laborant_lab_ids as _sll

            _sl = _sll(session, principal.id)
            if _sl:
                filters.append(PracticumSchedule.laboratory_id.in_(_sl))
            else:
                filters.append(PracticumSchedule.id.is_(None))
    if weekday is not None:
        filters.append(PracticumSchedule.weekday == weekday)
    if ends_on is not None:
        filters.append(PracticumSchedule.effective_from <= ends_on)
    if starts_on is not None:
        filters.append(
            or_(
                PracticumSchedule.effective_through.is_(None),
                PracticumSchedule.effective_through >= starts_on,
            )
        )
    if starts_on is not None or ends_on is not None:
        filters.append(_has_occurrence_in_date_window(starts_on, ends_on))
    if is_active is not None:
        filters.append(PracticumSchedule.is_active.is_(is_active))
    if class_id is not None:
        filters.append(PracticumSchedule.class_id == class_id)
    if laboratory_id is not None:
        filters.append(PracticumSchedule.laboratory_id == laboratory_id)
    query = select(PracticumSchedule).join(SchoolClass).join(Laboratory)
    if search:
        pattern = like_contains(search)
        filters.append(
            or_(
                PracticumSchedule.subject.ilike(pattern, escape="\\"),
                SchoolClass.name.ilike(pattern, escape="\\"),
                SchoolClass.code.ilike(pattern, escape="\\"),
                Laboratory.name.ilike(pattern, escape="\\"),
                Laboratory.code.ilike(pattern, escape="\\"),
            )
        )
    if filters:
        query = query.where(and_(*filters))
    total = session.scalar(select(func.count()).select_from(query.subquery())) or 0
    schedules = session.scalars(
        query.order_by(
            PracticumSchedule.weekday,
            PracticumSchedule.start_time,
            PracticumSchedule.id,
        )
        .limit(limit)
        .offset(offset)
    ).all()
    return PageResponse(
        items=[_response(session, item) for item in schedules],
        pagination=Pagination(total=total, limit=limit, offset=offset),
    )


@router.get(
    "/{schedule_id}",
    response_model=ScheduleResponse,
    responses=OPENAPI_ERROR_RESPONSES,
    summary="Get a practicum schedule",
)
def get_schedule(
    schedule_id: UUID,
    principal: Annotated[
        AuthenticatedUser, Depends(require_permissions(Permission.SCHEDULE_READ))
    ],
    session: Annotated[Session, Depends(get_db_session)],
) -> ScheduleResponse:
    schedule = session.get(PracticumSchedule, schedule_id)
    if schedule is None:
        raise ApiProblem(404, "schedule_not_found", "Jadwal tidak ditemukan.")
    from presensi_api.api.security.scope import ensure_schedule_read as _esr

    _esr(session, principal, schedule)
    return _response(session, schedule)


@router.post(
    "",
    response_model=ScheduleResponse,
    status_code=status.HTTP_201_CREATED,
    responses=OPENAPI_ERROR_RESPONSES,
    summary="Create a practicum schedule",
)
def create_schedule(
    request: ScheduleCreateRequest,
    principal: Annotated[
        AuthenticatedUser, Depends(require_permissions(Permission.SCHEDULE_MANAGE))
    ],
    session: Annotated[Session, Depends(get_db_session)],
) -> ScheduleResponse:
    _validate_timezone(request.timezone_name)
    _validate_references(
        session,
        class_id=request.class_id,
        laboratory_id=request.laboratory_id,
        teacher_user_id=request.teacher_user_id,
        principal=principal,
        effective_on=request.effective_from,
    )
    _check_conflict(
        session,
        schedule_id=None,
        class_id=request.class_id,
        laboratory_id=request.laboratory_id,
        teacher_user_id=request.teacher_user_id,
        weekday=request.weekday,
        start_time=request.start_time,
        end_time=request.end_time,
        effective_from=request.effective_from,
        effective_through=request.effective_through,
        is_active=True,
    )
    schedule = PracticumSchedule(**request.model_dump())
    session.add(schedule)
    session.commit()
    session.refresh(schedule)
    return _response(session, schedule)


@router.post(
    "/{schedule_id}/duplicates",
    response_model=ScheduleDuplicateResponse,
    status_code=status.HTTP_201_CREATED,
    responses=OPENAPI_ERROR_RESPONSES,
    summary="Create numbered weekly schedule meetings",
)
def duplicate_schedule_weekly(
    schedule_id: UUID,
    request: ScheduleDuplicateRequest,
    principal: Annotated[
        AuthenticatedUser, Depends(require_permissions(Permission.SCHEDULE_MANAGE))
    ],
    session: Annotated[Session, Depends(get_db_session)],
) -> ScheduleDuplicateResponse:
    schedule = session.get(PracticumSchedule, schedule_id)
    if schedule is None:
        raise ApiProblem(404, "schedule_not_found", "Jadwal tidak ditemukan.")
    ensure_schedule_manage(session, principal, schedule)
    if not schedule.is_active:
        raise ApiProblem(
            422,
            "inactive_schedule_cannot_duplicate",
            "Aktifkan jadwal terlebih dahulu sebelum membuat pertemuan berikutnya.",
        )
    _validate_timezone(schedule.timezone_name)
    if request.start_date.weekday() != schedule.weekday:
        raise ApiProblem(
            422,
            "duplicate_weekday_mismatch",
            "Pilih tanggal dengan hari yang sama seperti jadwal ini.",
        )

    today = datetime.now(ZoneInfo(schedule.timezone_name)).date()
    earliest = _first_allowed_duplicate_date(schedule, today)
    if request.start_date < earliest:
        raise ApiProblem(
            422,
            "duplicate_start_too_soon",
            "Pertemuan berikutnya paling cepat dapat dimulai pada "
            f"{earliest.isoformat()}.",
        )

    if request.additional_weeks is not None:
        duplicate_count = request.additional_weeks
    else:
        assert request.through_date is not None
        duplicate_count = (request.through_date - request.start_date).days // 7 + 1
    if duplicate_count > MAX_DUPLICATE_WEEKS:
        raise ApiProblem(
            422,
            "duplicate_range_too_long",
            f"Maksimal {MAX_DUPLICATE_WEEKS} pertemuan tambahan dalam satu rangkaian.",
        )

    current_number, base_subject = _meeting_subject(schedule.subject)
    next_number = max(
        current_number + 1,
        _next_meeting_number(session, schedule, base_subject),
    )
    duplicate_dates = [
        request.start_date + timedelta(days=7 * index)
        for index in range(duplicate_count)
    ]
    duplicate_subjects = [
        f"Pertemuan {next_number + index} - {base_subject}"
        for index in range(duplicate_count)
    ]
    if any(len(subject) > 120 for subject in duplicate_subjects):
        raise ApiProblem(
            422,
            "duplicate_subject_too_long",
            "Nama jadwal terlalu panjang untuk ditambahkan nomor pertemuan. "
            "Persingkat nama jadwal sumber.",
        )

    _validate_references(
        session,
        class_id=schedule.class_id,
        laboratory_id=schedule.laboratory_id,
        teacher_user_id=schedule.teacher_user_id,
        principal=principal,
        effective_on=duplicate_dates[0],
    )
    if delegated_schedule_management(principal) and len(duplicate_dates) > 1:
        if schedule.class_id not in teacher_class_ids(
            session, schedule.teacher_user_id, duplicate_dates[-1]
        ):
            raise ApiProblem(
                422,
                "schedule_teacher_assignment",
                "Periode penugasan guru harus mencakup seluruh tanggal duplikasi.",
            )
    for index, meeting_date in enumerate(duplicate_dates):
        try:
            _check_conflict(
                session,
                schedule_id=schedule.id,
                class_id=schedule.class_id,
                laboratory_id=schedule.laboratory_id,
                teacher_user_id=schedule.teacher_user_id,
                weekday=schedule.weekday,
                start_time=schedule.start_time,
                end_time=schedule.end_time,
                effective_from=meeting_date,
                effective_through=meeting_date,
                is_active=True,
            )
        except ApiProblem as exc:
            if exc.code != "schedule_conflict":
                raise
            raise ApiProblem(
                409,
                "schedule_conflict",
                f"{duplicate_subjects[index]} pada {meeting_date.isoformat()} "
                f"bertabrakan. {exc.message}",
            ) from exc

    if (
        schedule.effective_through is None
        or schedule.effective_through >= request.start_date
    ):
        schedule.effective_through = request.start_date - timedelta(days=1)
    duplicates = [
        PracticumSchedule(
            class_id=schedule.class_id,
            laboratory_id=schedule.laboratory_id,
            teacher_user_id=schedule.teacher_user_id,
            subject=subject,
            weekday=schedule.weekday,
            start_time=schedule.start_time,
            end_time=schedule.end_time,
            timezone_name=schedule.timezone_name,
            effective_from=meeting_date,
            effective_through=meeting_date,
            is_active=True,
        )
        for subject, meeting_date in zip(
            duplicate_subjects, duplicate_dates, strict=True
        )
    ]
    session.add_all(duplicates)
    session.commit()
    session.refresh(schedule)
    for duplicate in duplicates:
        session.refresh(duplicate)
    return ScheduleDuplicateResponse(
        source=_response(session, schedule),
        duplicates=[_response(session, duplicate) for duplicate in duplicates],
    )


@router.patch(
    "/{schedule_id}",
    response_model=ScheduleResponse,
    responses=OPENAPI_ERROR_RESPONSES,
    summary="Update a practicum schedule",
)
def update_schedule(
    schedule_id: UUID,
    request: ScheduleUpdateRequest,
    principal: Annotated[
        AuthenticatedUser, Depends(require_permissions(Permission.SCHEDULE_MANAGE))
    ],
    session: Annotated[Session, Depends(get_db_session)],
) -> ScheduleResponse:
    schedule = session.get(PracticumSchedule, schedule_id)
    if schedule is None:
        raise ApiProblem(404, "schedule_not_found", "Jadwal tidak ditemukan.")
    ensure_schedule_manage(session, principal, schedule)
    changes = request.model_dump(exclude_unset=True)
    candidate = {
        field: getattr(schedule, field) for field in ScheduleCreateRequest.model_fields
    }
    candidate["is_active"] = schedule.is_active
    candidate.update(changes)
    if candidate["start_time"] >= candidate["end_time"]:
        raise ApiProblem(
            422, "invalid_schedule_time", "Waktu selesai harus setelah waktu mulai."
        )
    if (
        candidate["effective_through"] is not None
        and candidate["effective_through"] < candidate["effective_from"]
    ):
        raise ApiProblem(
            422,
            "invalid_schedule_window",
            "Tanggal akhir tidak boleh sebelum tanggal mulai.",
        )
    _validate_timezone(candidate["timezone_name"])
    _validate_references(
        session,
        class_id=candidate["class_id"],
        laboratory_id=candidate["laboratory_id"],
        teacher_user_id=candidate["teacher_user_id"],
        principal=principal,
        effective_on=candidate["effective_from"],
        preserve_existing_assignment=all(
            candidate[field] == getattr(schedule, field)
            for field in (
                "class_id",
                "laboratory_id",
                "teacher_user_id",
                "effective_from",
                "effective_through",
            )
        ),
    )
    _check_conflict(
        session,
        schedule_id=schedule_id,
        class_id=candidate["class_id"],
        laboratory_id=candidate["laboratory_id"],
        teacher_user_id=candidate["teacher_user_id"],
        weekday=candidate["weekday"],
        start_time=candidate["start_time"],
        end_time=candidate["end_time"],
        effective_from=candidate["effective_from"],
        effective_through=candidate["effective_through"],
        is_active=candidate["is_active"],
    )
    previous_laboratory_id = schedule.laboratory_id
    for field, value in changes.items():
        setattr(schedule, field, value)
    moved_labs: tuple[UUID, ...] = ()
    if previous_laboratory_id != schedule.laboratory_id:
        moved_labs = (previous_laboratory_id, schedule.laboratory_id)
    for laboratory_id in moved_labs:
        pg_notify_display_changed(session, laboratory_id)
    session.commit()
    for laboratory_id in moved_labs:
        notify_display_changed(laboratory_id)
    session.refresh(schedule)
    return _response(session, schedule)


@router.delete(
    "/{schedule_id}",
    response_model=DeleteResult,
    responses=OPENAPI_ERROR_RESPONSES,
    summary=(
        "Archive a schedule with attendance history or permanently "
        "delete an unused schedule"
    ),
)
def delete_schedule(
    schedule_id: UUID,
    principal: Annotated[
        AuthenticatedUser, Depends(require_permissions(Permission.SCHEDULE_MANAGE))
    ],
    session: Annotated[Session, Depends(get_db_session)],
) -> DeleteResult:
    schedule = session.scalar(
        select(PracticumSchedule)
        .where(PracticumSchedule.id == schedule_id)
        .with_for_update()
    )
    if schedule is None:
        raise ApiProblem(404, "schedule_not_found", "Jadwal tidak ditemukan.")
    ensure_schedule_manage(session, principal, schedule)

    sessions = session.scalars(
        select(AttendanceSession).where(
            AttendanceSession.practicum_schedule_id == schedule_id
        )
    ).all()
    if any(item.status in {"active", "manual_override"} for item in sessions):
        raise ApiProblem(
            409,
            "schedule_has_active_session",
            "Jadwal masih memiliki sesi presensi aktif. "
            "Tutup sesi sebelum menghapus jadwal.",
        )

    if sessions:
        was_active = schedule.is_active
        schedule.is_active = False
        session.add(
            AuditLog(
                actor_user_id=principal.id,
                action="schedule.archived",
                entity_type="practicum_schedule",
                entity_id=schedule.id,
                before_state={"is_active": was_active},
                after_state={
                    "is_active": False,
                    "attendance_session_count": len(sessions),
                },
            )
        )
        session.commit()
        return DeleteResult(
            action="archived",
            message="Jadwal diarsipkan agar riwayat sesi dan presensi tetap tersimpan.",
        )

    session.add(
        AuditLog(
            actor_user_id=principal.id,
            action="schedule.deleted",
            entity_type="practicum_schedule",
            entity_id=schedule.id,
            after_state={"action": "deleted", "reason": "no_attendance_sessions"},
        )
    )
    session.delete(schedule)
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        # A concurrent session insert may land after the reference check.
        raise ApiProblem(
            409,
            "schedule_in_use",
            "Jadwal memiliki sesi terkait. Muat ulang, lalu jadwal akan diarsipkan.",
        ) from exc
    return DeleteResult(action="deleted", message="Jadwal dihapus permanen.")
