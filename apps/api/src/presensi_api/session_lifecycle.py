from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from presensi_api.db.models import (
    AttendanceSession,
    AuditLog,
    ClassStudent,
    Laboratory,
    PracticumSchedule,
    SchoolClass,
    SessionStudent,
    Student,
    User,
)


def as_utc(value: datetime) -> datetime:
    """Normalize a database timestamp, including SQLite's naive test values."""
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def elapsed_attendance_minutes(
    opened_at: datetime, occurred_at: datetime | None
) -> int | None:
    """Whole elapsed minutes from session open, not the grace rule's cutoff."""
    if occurred_at is None:
        return None
    opened = as_utc(opened_at).astimezone(UTC)
    arrival = as_utc(occurred_at).astimezone(UTC)
    return max(0, int((arrival - opened).total_seconds() // 60))


#: Session statuses that count as "running" for duplicate-open guards,
#: automatic closing, device galleries, and recognition acceptance.
RUNNING_SESSION_STATUSES = ("active", "manual_override")


def scheduled_end_at(schedule: PracticumSchedule, opened_at: datetime) -> datetime:
    timezone = ZoneInfo(schedule.timezone_name)
    local_opened_at = as_utc(opened_at).astimezone(timezone)
    return datetime.combine(
        local_opened_at.date(), schedule.end_time, tzinfo=timezone
    ).astimezone(UTC)


def scheduled_start_at(schedule: PracticumSchedule, reference_at: datetime) -> datetime:
    timezone = ZoneInfo(schedule.timezone_name)
    local_reference = as_utc(reference_at).astimezone(timezone)
    return datetime.combine(
        local_reference.date(), schedule.start_time, tzinfo=timezone
    ).astimezone(UTC)


def session_can_open_today(
    schedule: PracticumSchedule, now: datetime
) -> tuple[bool, str | None]:
    local_now = as_utc(now).astimezone(ZoneInfo(schedule.timezone_name))
    if local_now.weekday() != schedule.weekday:
        return False, "Jadwal ini tidak berlaku pada hari ini."
    if local_now.date() < schedule.effective_from or (
        schedule.effective_through is not None
        and local_now.date() > schedule.effective_through
    ):
        return False, "Jadwal tidak berlaku pada tanggal ini."
    if local_now.time().replace(tzinfo=None) >= schedule.end_time:
        return False, "Waktu jadwal sudah berakhir."
    return True, None


def close_expired_sessions(
    session: Session,
    *,
    now: datetime | None = None,
    session_id: UUID | None = None,
) -> int:
    """Close running sessions at their recurring schedule's local end time."""
    current_time = as_utc(now or datetime.now(UTC))
    query = select(AttendanceSession).where(
        AttendanceSession.status.in_(RUNNING_SESSION_STATUSES)
    )
    if session_id is not None:
        query = query.where(AttendanceSession.id == session_id)
    # Fetch the schedule in the same round trip: this sweep runs on every
    # recognition event and worker tick, so per-session lazy loads (N+1)
    # would multiply database traffic under classroom concurrency.
    rows = session.execute(
        query.join(
            PracticumSchedule,
            PracticumSchedule.id == AttendanceSession.practicum_schedule_id,
        ).add_columns(PracticumSchedule)
    ).all()
    closed_count = 0
    for attendance_session, schedule in rows:
        try:
            session_end = scheduled_end_at(schedule, attendance_session.opened_at)
        except (ZoneInfoNotFoundError, ValueError, TypeError):
            continue
        if session_end <= current_time:
            # Sesi yang dibuka setelah jam berakhir (mis. mode manual) tetap
            # kedaluwarsa saat itu juga, tetapi closed_at tidak boleh mundur
            # sebelum opened_at (CHECK ck_attendance_sessions_..._after_open).
            opened_utc = as_utc(attendance_session.opened_at)
            closed_at = session_end if session_end > opened_utc else opened_utc
            # Capture the running status before the compare-and-swap: the
            # UPDATE below synchronizes the in-session object, so reading
            # attendance_session.status afterwards would report "closed".
            previous_status = attendance_session.status
            result = session.execute(
                update(AttendanceSession)
                .where(
                    AttendanceSession.id == attendance_session.id,
                    AttendanceSession.status.in_(RUNNING_SESSION_STATUSES),
                )
                .values(status="closed", closed_at=closed_at)
                .returning(AttendanceSession.id)
            )
            if result.scalar_one_or_none() is None:
                continue
            session.add(
                AuditLog(
                    actor_user_id=None,
                    action="attendance_session.closed_automatically",
                    entity_type="attendance_session",
                    entity_id=attendance_session.id,
                    before_state={"status": previous_status},
                    after_state={
                        "status": "closed",
                        "close_reason": "schedule_end_time",
                    },
                )
            )
            closed_count += 1
    if closed_count:
        session.commit()
    return closed_count


def _due_occurrence(
    schedule: PracticumSchedule, current_time: datetime, before: int, after: int
) -> tuple[date, ZoneInfo] | None:
    try:
        timezone = ZoneInfo(schedule.timezone_name)
        local_now = current_time.astimezone(timezone)
        occurrence_date = local_now.date()
        if (
            local_now.weekday() != schedule.weekday
            or occurrence_date < schedule.effective_from
            or (
                schedule.effective_through is not None
                and occurrence_date > schedule.effective_through
            )
        ):
            return None
        start = scheduled_start_at(schedule, current_time)
        end = scheduled_end_at(schedule, current_time)
    except (ZoneInfoNotFoundError, ValueError, TypeError):
        return None
    if (
        start - timedelta(minutes=before)
        <= current_time
        <= start + timedelta(minutes=after)
        and current_time < end
    ):
        return occurrence_date, timezone
    return None


def auto_open_due_sessions(
    session: Session,
    *,
    policy: dict[str, object],
    now: datetime | None = None,
) -> int:
    """Open due schedules for teachers in automatic mode once per local date.

    The global ``mode`` policy value is no longer enforced here; each teacher's
    own ``users.opening_mode`` decides whether their schedules auto-open. The
    ``mode`` key is still read for backward compatibility but ignored.
    """
    before = policy.get("auto_open_minutes_before", 0)
    after = policy.get("auto_open_minutes_after", 15)
    grace = policy.get("default_grace_period_minutes", 15)
    if (
        type(before) is not int
        or not 0 <= before <= 15
        or type(after) is not int
        or not 0 <= after <= 15
        or type(grace) is not int
        or not 0 <= grace <= 1440
    ):
        return 0

    current_time = as_utc(now or datetime.now(UTC))
    auto_schedules = (
        select(PracticumSchedule)
        .join(SchoolClass, SchoolClass.id == PracticumSchedule.class_id)
        .join(Laboratory, Laboratory.id == PracticumSchedule.laboratory_id)
        .join(User, User.id == PracticumSchedule.teacher_user_id)
        .where(
            PracticumSchedule.is_active.is_(True),
            SchoolClass.is_active.is_(True),
            Laboratory.is_active.is_(True),
            User.is_active.is_(True),
            User.opening_mode == "automatic",
        )
    )
    schedules = session.scalars(auto_schedules).all()
    active_schedule_ids = set(
        session.scalars(
            select(AttendanceSession.practicum_schedule_id).where(
                AttendanceSession.status.in_(RUNNING_SESSION_STATUSES)
            )
        ).all()
    )
    created_count = 0
    for schedule in schedules:
        if schedule.id in active_schedule_ids:
            continue
        occurrence = _due_occurrence(schedule, current_time, before, after)
        if occurrence is None:
            continue

        # Do not block the whole worker on a pending archive/edit in one lab.
        # Only due candidates are locked, and a locked schedule is reconsidered
        # on the next tick. Refresh after locking to discard stale scan values.
        current_schedule = session.scalar(
            auto_schedules.where(PracticumSchedule.id == schedule.id)
            .with_for_update(read=True, of=PracticumSchedule, skip_locked=True)
            .execution_options(populate_existing=True)
        )
        if current_schedule is None:
            continue
        schedule = current_schedule
        occurrence = _due_occurrence(schedule, current_time, before, after)
        if occurrence is None:
            continue
        occurrence_date, timezone = occurrence
        # Ending a session is terminal for the worker, even when the automatic
        # window is still open. Do not let a session from a prior week suppress
        # this occurrence, and leave explicit/manual reopening to its own path.
        day_start = datetime.combine(
            occurrence_date, time.min, tzinfo=timezone
        ).astimezone(UTC)
        day_end = datetime.combine(
            occurrence_date + timedelta(days=1), time.min, tzinfo=timezone
        ).astimezone(UTC)
        prior_session_id = session.scalar(
            select(AttendanceSession.id)
            .where(
                AttendanceSession.practicum_schedule_id == schedule.id,
                AttendanceSession.opened_at >= day_start,
                AttendanceSession.opened_at < day_end,
            )
            .limit(1)
        )
        if prior_session_id is not None:
            continue
        roster = session.execute(
            select(Student.id, Student.student_number, Student.full_name)
            .join(ClassStudent, ClassStudent.student_id == Student.id)
            .where(
                ClassStudent.class_id == schedule.class_id,
                Student.is_active.is_(True),
            )
            .order_by(Student.student_number, Student.id)
        ).all()
        if not roster:
            continue
        try:
            with session.begin_nested():
                attendance_session = AttendanceSession(
                    practicum_schedule_id=schedule.id,
                    opened_by_user_id=None,
                    status="active",
                    opened_at=current_time,
                    grace_period_minutes=grace,
                )
                session.add(attendance_session)
                session.flush()
                for student_id, student_number, full_name in roster:
                    session.add(
                        SessionStudent(
                            session_id=attendance_session.id,
                            student_id=student_id,
                            student_number_snapshot=student_number,
                            full_name_snapshot=full_name,
                            snapshot_taken_at=current_time,
                        )
                    )
                session.add(
                    AuditLog(
                        actor_user_id=None,
                        action="attendance_session.opened_automatically",
                        entity_type="attendance_session",
                        entity_id=attendance_session.id,
                        after_state={
                            "status": "active",
                            "practicum_schedule_id": str(schedule.id),
                            "grace_period_minutes": grace,
                            "roster_count": len(roster),
                            "open_window_before_minutes": before,
                            "open_window_after_minutes": after,
                        },
                    )
                )
                session.flush()
            active_schedule_ids.add(schedule.id)
            created_count += 1
        except IntegrityError:
            # Another API worker may have opened this schedule at the same time.
            continue
    if created_count:
        session.commit()
    return created_count
