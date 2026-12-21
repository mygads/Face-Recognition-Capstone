from __future__ import annotations

import hashlib
import json
import math
import os
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, File, Form, Query, Response, UploadFile, status
from sqlalchemy import case, func, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from presensi_api.api.errors import OPENAPI_ERROR_RESPONSES, ApiProblem
from presensi_api.api.security.request_rate_limit import EnrollmentOperator
from presensi_api.api.security.roles import AuthenticatedUser, RoleCode
from presensi_api.api.security.scope import ensure_student_read, is_admin
from presensi_api.api.v1.schemas.common import ErrorDetail, PageResponse, Pagination
from presensi_api.api.v1.schemas.enrollment import (
    EnrollmentCaptureResultResponse,
    EnrollmentCaptureReviewResponse,
    EnrollmentDuplicateWarning,
    EnrollmentStudentStatusResponse,
    FaceTemplateResponse,
    TemplateEnrollmentRequest,
    TemplateRevocationRequest,
    TemplateRevocationResponse,
)
from presensi_api.biometric_crypto import (
    BiometricCryptographyError,
    FaceTemplateKeyring,
    cosine_similarity,
    require_face_template_keyring,
)
from presensi_api.db.models import (
    AuditLog,
    ClassStudent,
    FaceTemplate,
    SchoolClass,
    Student,
)
from presensi_api.db.session import get_db_session
from presensi_api.enrollment_processing import (
    MAX_CAPTURE_BYTES,
    MAX_TOTAL_CAPTURE_BYTES,
    EnrollmentFrameResult,
    EnrollmentProcessor,
    build_enrollment_processor,
    get_enrollment_processor,
)
from presensi_api.enrollment_review import (
    MAX_REVIEW_TOKEN_LENGTH,
    ReviewFacts,
    ReviewReceipt,
    issue_review_token,
    verify_review_token,
)
from presensi_api.runtime_configuration import configuration_values
from presensi_api.session_lifecycle import as_utc

router = APIRouter(tags=["enrollment", "templates"])
DbSession = Annotated[Session, Depends(get_db_session)]
EnrollmentStatus = Literal["not_enrolled", "enrolled", "needs_reenrollment"]
MIN_ACCEPTED_TEMPLATES = 3
MAX_STORED_TEMPLATES = 5
MAX_CAPTURES = 10
ALLOWED_IMAGE_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
}


def configured_enrollment_processor(
    session: DbSession,
    default_processor: EnrollmentProcessor = Depends(get_enrollment_processor),
) -> EnrollmentProcessor:
    _, quality_settings, _ = configuration_values(session, "enrollment")
    if not quality_settings:
        return default_processor
    return build_enrollment_processor(quality_settings)


@router.get(
    "/enrollments/class-status",
    response_model=list[EnrollmentStudentStatusResponse],
    responses=OPENAPI_ERROR_RESPONSES,
    summary="List enrollment status for a class roster",
)
def list_class_enrollment_status(
    class_id: Annotated[UUID, Query()],
    session: DbSession,
    principal: EnrollmentOperator,
) -> list[EnrollmentStudentStatusResponse]:
    school_class = session.get(SchoolClass, class_id)
    if school_class is None:
        raise ApiProblem(404, "class_not_found", "Kelas tidak ditemukan.")
    from presensi_api.api.security.scope import ensure_class_read as _ecr

    _ecr(session, principal, class_id)

    # Roster membership and enrollment status must come from one snapshot:
    # deactivation can remove the student and revoke their templates together.
    template_rank = func.max(
        case(
            (FaceTemplate.student_id.is_(None), 0),
            (FaceTemplate.revoked_at.is_(None), 2),
            else_=1,
        )
    ).label("template_rank")
    statuses: tuple[EnrollmentStatus, ...] = (
        "not_enrolled",
        "needs_reenrollment",
        "enrolled",
    )
    students = session.execute(
        select(Student.id, Student.student_number, Student.full_name, template_rank)
        .join(ClassStudent, ClassStudent.student_id == Student.id)
        .outerjoin(FaceTemplate, FaceTemplate.student_id == Student.id)
        .where(ClassStudent.class_id == class_id, Student.is_active.is_(True))
        .group_by(Student.id, Student.student_number, Student.full_name)
        .order_by(Student.student_number, Student.id)
    ).all()

    return [
        EnrollmentStudentStatusResponse(
            id=student.id,
            student_number=student.student_number,
            full_name=student.full_name,
            template_status=statuses[student.template_rank],
        )
        for student in students
    ]


@router.post(
    "/enrollments",
    response_model=FaceTemplateResponse,
    status_code=status.HTTP_201_CREATED,
    responses=OPENAPI_ERROR_RESPONSES,
    summary="Reject metadata-only enrollment requests",
    description="Templates can be created only by submitting multiple captures.",
)
def create_enrollment(
    request: TemplateEnrollmentRequest, principal: EnrollmentOperator
) -> FaceTemplateResponse:
    del request, principal
    raise ApiProblem(
        422,
        "captures_required",
        "Face templates must be created from multiple processed captures.",
    )


@router.post(
    "/enrollments/captures/review",
    response_model=EnrollmentCaptureReviewResponse,
    responses=OPENAPI_ERROR_RESPONSES,
    summary="Review multiple enrollment captures without saving templates",
    description=(
        "Checks image quality and potential duplicates without saving images "
        "or templates. A short-lived receipt binds the review to this "
        "operator, student, model and exact capture set."
    ),
)
async def review_enrollment_captures(
    student_id: Annotated[UUID, Form()],
    captures: Annotated[list[UploadFile], File(min_length=3, max_length=MAX_CAPTURES)],
    principal: EnrollmentOperator,
    session: DbSession,
    response: Response,
    additional: Annotated[bool, Form()] = False,
    processor: EnrollmentProcessor = Depends(configured_enrollment_processor),
) -> EnrollmentCaptureReviewResponse:
    _authorize_enrollment(session, principal, student_id)
    uploaded_frames = await _read_enrollment_captures(captures)
    processed = _process_enrollment_captures(processor, uploaded_frames)
    keyring = require_face_template_keyring()
    reviewed = _check_enrollment_mode(
        session, student_id, processed, keyring, additional
    )
    duplicate_count = _compare_enrollment(session, keyring, student_id, processed)
    facts = reviewed.review_facts(duplicate_count)
    token, expires_at = issue_review_token(
        principal.id, student_id, uploaded_frames, facts
    )
    response.headers["Cache-Control"] = "private, no-store"
    return EnrollmentCaptureReviewResponse(
        student_id=student_id,
        review_token=token,
        expires_at=expires_at,
        accepted_frames=facts.accepted_frames,
        rejected_frames=facts.rejected_frames,
        template_count=facts.template_count,
        duplicate_warnings=_duplicate_warnings(duplicate_count),
        frame_issues=reviewed.frame_issues,
    )


@router.post(
    "/enrollments/captures",
    response_model=EnrollmentCaptureResultResponse,
    status_code=status.HTTP_201_CREATED,
    responses=OPENAPI_ERROR_RESPONSES,
    summary="Confirm reviewed enrollment captures (deprecated alias)",
    description="Requires a review receipt and explicit confirmation. Use /confirm.",
    deprecated=True,
)
@router.post(
    "/enrollments/captures/confirm",
    response_model=EnrollmentCaptureResultResponse,
    status_code=status.HTTP_201_CREATED,
    responses=OPENAPI_ERROR_RESPONSES,
    summary="Confirm reviewed captures and store encrypted templates",
    description=(
        "Requires explicit confirmation and exactly the reviewed captures. "
        "Rechecks authorization, image quality, and the current duplicate "
        "warning before saving. Uploaded images are discarded."
    ),
)
async def confirm_enrollment_captures(
    student_id: Annotated[UUID, Form()],
    captures: Annotated[list[UploadFile], File(min_length=3, max_length=MAX_CAPTURES)],
    principal: EnrollmentOperator,
    session: DbSession,
    review_token: Annotated[
        str | None, Form(max_length=MAX_REVIEW_TOKEN_LENGTH)
    ] = None,
    confirmed: Annotated[bool, Form()] = False,
    additional: Annotated[bool, Form()] = False,
    processor: EnrollmentProcessor = Depends(configured_enrollment_processor),
) -> EnrollmentCaptureResultResponse:
    if not confirmed or not review_token:
        raise ApiProblem(
            422,
            "enrollment_confirmation_required",
            "Tinjau capture dan konfirmasi identitas sebelum menyimpan template.",
        )
    _authorize_enrollment(session, principal, student_id)
    uploaded_frames = await _read_enrollment_captures(captures)
    receipt = verify_review_token(
        review_token, principal.id, student_id, uploaded_frames
    )

    # Upload reads finish before locking; no await while the student lock
    # protects the duplicate-confirm check and the transaction below.
    _authorize_enrollment(session, principal, student_id, lock_student=True)
    receipt.assert_fresh()
    previous = _previous_confirmation(session, principal, student_id, receipt)
    if previous is not None:
        return previous

    processed = _process_enrollment_captures(processor, uploaded_frames)
    keyring = require_face_template_keyring()
    reviewed = _check_enrollment_mode(
        session, student_id, processed, keyring, additional
    )
    _lock_enrollment_model(session, processed)
    duplicate_count = _compare_enrollment(session, keyring, student_id, processed)
    facts = reviewed.review_facts(duplicate_count)
    receipt.assert_matches(facts)
    _authorize_enrollment(session, principal, student_id)
    receipt.assert_fresh()
    return _persist_enrollment(
        session,
        principal,
        student_id,
        receipt.batch_id,
        keyring,
        reviewed,
        duplicate_count,
    )


def _authorize_enrollment(
    session: Session,
    principal: AuthenticatedUser,
    student_id: UUID,
    *,
    lock_student: bool = False,
) -> None:
    query = select(Student.is_active).where(Student.id == student_id)
    if lock_student:
        query = query.with_for_update()
    if not session.scalar(query):
        raise ApiProblem(404, "student_not_found", "Siswa aktif tidak ditemukan.")
    ensure_student_read(session, principal, student_id)


async def _read_enrollment_captures(captures: list[UploadFile]) -> list[bytes]:
    uploaded_frames: list[bytes] = []
    total_bytes = 0
    for capture in captures:
        suffix = os.path.splitext(capture.filename or "")[1].lower()
        content_type = (capture.content_type or "").split(";", 1)[0].strip().lower()
        if suffix not in ALLOWED_IMAGE_TYPES or (
            ALLOWED_IMAGE_TYPES[suffix] != content_type
        ):
            raise ApiProblem(
                415,
                "unsupported_capture_type",
                "Gunakan gambar JPEG, PNG, atau WebP dengan ekstensi yang sesuai.",
            )
        data = await capture.read(MAX_CAPTURE_BYTES + 1)
        if not data or len(data) > MAX_CAPTURE_BYTES:
            raise ApiProblem(
                413, "capture_too_large", "Ukuran tiap capture maksimal 3 MB."
            )
        total_bytes += len(data)
        if total_bytes > MAX_TOTAL_CAPTURE_BYTES:
            raise ApiProblem(
                413, "enrollment_upload_too_large", "Total capture melebihi 15 MB."
            )
        uploaded_frames.append(data)
    return uploaded_frames


@dataclass(frozen=True)
class _ProcessedCaptures:
    model_name: str
    model_version: str
    accepted_frames: int
    rejected_frames: int
    chosen: list[EnrollmentFrameResult]
    frame_issues: list[ErrorDetail]
    photo_numbers: tuple[int, ...]
    existing_batch: str = ""

    def review_facts(self, duplicate_count: int) -> ReviewFacts:
        if self.existing_batch and duplicate_count:
            raise ApiProblem(
                409,
                "additional_conflict",
                "Acuan mirip siswa lain. Periksa identitas bersama petugas.",
            )
        return ReviewFacts(
            model_name=self.model_name,
            model_version=self.model_version,
            accepted_frames=self.accepted_frames,
            rejected_frames=self.rejected_frames,
            template_count=len(self.chosen),
            has_duplicate_warning=bool(duplicate_count),
            existing_batch=self.existing_batch,
            selected_photos=tuple(sorted(self.photo_numbers)),
        )


# Only known, actionable diagnostics leave the processor. Never return raw
# image bytes, landmarks, vectors, arbitrary exception text or model scores.
_FRAME_GUIDANCE = {
    "reference_unmatched": "Foto kurang cocok dengan acuan lama dan tidak disimpan.",
    "duplicate_capture": "Gambar berulang. Pastikan kamera bergerak dan ambil ulang.",
    "no_face": (
        "Wajah tidak terdeteksi. Hadap kamera dan pastikan wajah terlihat jelas."
    ),
    "multiple_faces": (
        "Lebih dari satu wajah terlihat. Sisakan satu orang di depan kamera."
    ),
    "face_too_small": "Wajah terlalu kecil. Dekatkan wajah ke kamera.",
    "frame_blurry": (
        "Gambar kurang tajam. Tahan posisi, bersihkan lensa, dan periksa fokus."
    ),
    "lighting_out_of_range": (
        "Pencahayaan tidak sesuai. Gunakan cahaya merata dari depan."
    ),
    "lighting_too_dark": "Wajah terlalu gelap. Tambah cahaya dari depan.",
    "lighting_too_bright": "Wajah terlalu terang. Kurangi cahaya langsung pada wajah.",
    "face_crop_empty": "Wajah keluar dari area gambar. Posisikan wajah di tengah.",
    "unsupported_image": "Format gambar tidak didukung. Muat ulang kamera.",
    "image_dimensions": "Resolusi gambar tidak didukung. Coba kamera lain.",
    "image_decode_failed": "Gambar tidak dapat dibaca. Muat ulang kamera.",
    "quality_unavailable": "Kualitas tidak dapat diperiksa. Ambil ulang gambar.",
    "quality_rejected": (
        "Kualitas belum memenuhi syarat. Perbaiki posisi, cahaya, dan fokus."
    ),
}


def _frame_issue(index: int, code: str) -> ErrorDetail:
    safe_code = code if code in _FRAME_GUIDANCE else "quality_rejected"
    return ErrorDetail(
        field=f"Foto {index}", code=safe_code, message=_FRAME_GUIDANCE[safe_code]
    )


def _rejected_frame_issues(
    index: int, result: EnrollmentFrameResult
) -> list[ErrorDetail]:
    raw = result.quality_metadata.get("reason_codes")
    codes = raw.split(",") if isinstance(raw, str) else []
    codes = list(dict.fromkeys(code for code in codes if code in _FRAME_GUIDANCE))
    return [
        _frame_issue(index, code)
        for code in (codes or [result.reason or "quality_rejected"])
    ]


def _process_enrollment_captures(
    processor: EnrollmentProcessor, uploaded_frames: list[bytes]
) -> _ProcessedCaptures:
    # Preserve original upload numbers while counting identical bytes only once.
    unique_frames: list[tuple[int, bytes]] = []
    seen: set[bytes] = set()
    issues: list[ErrorDetail] = []
    for index, data in enumerate(uploaded_frames, 1):
        if data in seen:
            issues.append(_frame_issue(index, "duplicate_capture"))
        else:
            seen.add(data)
            unique_frames.append((index, data))
    if len(unique_frames) < MIN_ACCEPTED_TEMPLATES:
        raise ApiProblem(
            422,
            "insufficient_distinct_captures",
            "Minimal tiga gambar berbeda diperlukan. Periksa preview lalu ambil ulang.",
            details=issues,
        )
    results: list[tuple[int, EnrollmentFrameResult]] = []
    for index, data in unique_frames:
        try:
            result = processor.process(data, model_version="configured")
        except Exception as exc:
            raise ApiProblem(
                422,
                "capture_processing_failed",
                "Salah satu capture tidak dapat diproses.",
            ) from exc
        if result.accepted:
            results.append((index, result))
        else:
            issues.extend(_rejected_frame_issues(index, result))
    accepted = [result for _, result in results]
    issues.sort(key=lambda item: int(item.field.split()[-1]))
    if len(accepted) < MIN_ACCEPTED_TEMPLATES:
        raise ApiProblem(
            422,
            "insufficient_quality_captures",
            "Minimal tiga capture harus lolos pemeriksaan kualitas dan deteksi wajah. "
            f"{len(accepted)} dari {len(uploaded_frames)} foto lolos.",
            details=issues,
        )
    model_pairs = {(result.model_name, result.model_version) for result in accepted}
    if len(model_pairs) != 1:
        raise ApiProblem(
            503,
            "enrollment_model_mismatch",
            "Model recognition berubah selama pemrosesan enrollment.",
        )
    model_name, model_version = next(iter(model_pairs))
    ranked = sorted(results, key=lambda item: item[1].quality_score, reverse=True)[
        :MAX_STORED_TEMPLATES
    ]
    chosen = [result for _, result in ranked]
    if any(result.embedding is None for result in chosen):
        raise ApiProblem(
            503,
            "enrollment_embedding_missing",
            "Embedding hasil capture tidak lengkap.",
        )
    return _ProcessedCaptures(
        model_name,
        model_version,
        len(accepted),
        len(uploaded_frames) - len(accepted),
        chosen,
        issues,
        tuple(index for index, _ in ranked),
    )


def _check_enrollment_mode(
    session: Session,
    student_id: UUID,
    processed: _ProcessedCaptures,
    keyring: FaceTemplateKeyring,
    additional: bool,
) -> _ProcessedCaptures:
    rows = session.scalars(
        select(FaceTemplate).where(
            FaceTemplate.student_id == student_id,
            FaceTemplate.model_name == processed.model_name,
            FaceTemplate.model_version == processed.model_version,
            FaceTemplate.revoked_at.is_(None),
        )
    ).all()
    if not additional:
        if rows:
            raise ApiProblem(
                409,
                "templates_already_enrolled",
                "Template aktif sudah ada. Gunakan tambah acuan atau daftar ulang.",
            )
        return processed
    batches = {row.enrollment_batch_id for row in rows}
    if len(batches) != 1:
        raise ApiProblem(
            409,
            "additional_batch_limit",
            "Tambahan hanya tersedia jika ada tepat satu kelompok acuan aktif.",
        )
    threshold = _duplicate_threshold()
    if threshold <= 0:
        raise ApiProblem(
            409,
            "additional_unavailable",
            "Konfigurasi pemeriksaan identitas belum siap.",
        )
    candidates = [f.embedding for f in processed.chosen if f.embedding is not None]
    if not candidates or len(candidates) != len(processed.chosen):
        raise ApiProblem(
            409, "additional_unavailable", "Acuan baru tidak dapat diperiksa."
        )
    matched: set[int] = set()
    for row in rows:
        if (
            row.embedding_ciphertext is None
            or row.embedding_dimension is None
            or row.encryption_key_id is None
        ):
            raise ApiProblem(
                409, "additional_unavailable", "Acuan lama tidak dapat diperiksa."
            )
        try:
            old = keyring.decrypt(
                row.embedding_ciphertext,
                dimension=row.embedding_dimension,
                key_id=row.encryption_key_id,
                template_id=row.id,
                student_id=student_id,
                model_name=row.model_name,
                model_version=row.model_version,
            )
            for i, candidate in enumerate(candidates):
                score = cosine_similarity(candidate, old)
                if math.isfinite(score) and score >= threshold:
                    matched.add(i)
        except (BiometricCryptographyError, ValueError) as exc:
            raise ApiProblem(
                503, "face_template_unavailable", "Acuan lama tidak dapat diperiksa."
            ) from exc
    missed = set(range(len(candidates))) - matched
    if len(matched) < MIN_ACCEPTED_TEMPLATES or len(missed) > 1:
        raise ApiProblem(
            409,
            "additional_identity_mismatch",
            "Belum cukup foto yang cocok dengan acuan lama. Foto baru tidak disimpan. "
            "Periksa nama siswa, sejajarkan kamera dengan mata, lalu lihat lurus "
            "ke lensa dengan cahaya dari depan. Acuan lama tetap aktif.",
        )
    # Keep the original set intact for the cross-student conflict check,
    # including the outlier. Only verified photos may reach persistence.
    issues = processed.frame_issues + [
        _frame_issue(processed.photo_numbers[i], "reference_unmatched") for i in missed
    ]
    return replace(
        processed,
        existing_batch=str(next(iter(batches))),
        chosen=[processed.chosen[i] for i in sorted(matched)],
        photo_numbers=tuple(processed.photo_numbers[i] for i in sorted(matched)),
        frame_issues=sorted(issues, key=lambda item: int(item.field.split()[-1])),
        accepted_frames=processed.accepted_frames - len(missed),
        rejected_frames=processed.rejected_frames + len(missed),
    )


def _lock_enrollment_model(session: Session, processed: _ProcessedCaptures) -> None:
    if session.get_bind().dialect.name != "postgresql":
        return
    # The production database is PostgreSQL. Serialize writes for the same
    # model before the global comparison so two simultaneous confirmations
    # cannot both review a view of the gallery missing the other new batch.
    model_identity = json.dumps(
        (processed.model_name, processed.model_version),
        separators=(",", ":"),
    ).encode()
    lock_digest = hashlib.sha256(
        b"presensi:enrollment-model:" + model_identity
    ).digest()
    lock_id = int.from_bytes(lock_digest[:8], "big", signed=True)
    session.execute(select(func.pg_advisory_xact_lock(lock_id)))


def _compare_enrollment(
    session: Session,
    keyring: FaceTemplateKeyring,
    student_id: UUID,
    processed: _ProcessedCaptures,
) -> int:
    return _count_duplicate_lookalikes(
        session,
        keyring,
        student_id=student_id,
        model_name=processed.model_name,
        model_version=processed.model_version,
        new_embeddings=tuple(
            result.embedding
            for result in processed.chosen
            if result.embedding is not None
        ),
    )


def _duplicate_warnings(duplicate_count: int) -> list[EnrollmentDuplicateWarning]:
    if duplicate_count:
        return [EnrollmentDuplicateWarning(code="potential_duplicate")]
    return []


def _previous_confirmation(
    session: Session,
    principal: AuthenticatedUser,
    student_id: UUID,
    receipt: ReviewReceipt,
) -> EnrollmentCaptureResultResponse | None:
    audit = session.get(AuditLog, receipt.batch_id)
    if audit is None:
        return None
    after = audit.after_state
    if (
        audit.action != "face_template.enrolled"
        or audit.entity_id != receipt.batch_id
        or audit.actor_user_id != principal.id
        or after is None
        or after.get("student_id") != str(student_id)
        or after.get("explicitly_confirmed") is not True
    ):
        raise ApiProblem(409, "enrollment_conflict", "Enrollment tidak dapat disimpan.")
    count = after.get("template_count")
    accepted = after.get("accepted_frames")
    rejected = after.get("rejected_frames")
    warnings = after.get("duplicate_warning_count")
    active = session.scalar(
        select(func.count())
        .select_from(FaceTemplate)
        .where(
            FaceTemplate.student_id == student_id,
            FaceTemplate.enrollment_batch_id == receipt.batch_id,
            FaceTemplate.revoked_at.is_(None),
        )
    )
    if not (
        isinstance(count, int)
        and count == active
        and 3 <= count <= 5
        and isinstance(accepted, int)
        and isinstance(rejected, int)
        and isinstance(warnings, int)
    ):
        raise ApiProblem(
            409,
            "enrollment_review_changed",
            "Batch ini sudah tidak aktif. Tinjau ulang capture sebelum menyimpan.",
        )
    return EnrollmentCaptureResultResponse(
        student_id=student_id,
        enrollment_batch_id=receipt.batch_id,
        template_status="enrolled",
        accepted_frames=accepted,
        rejected_frames=rejected,
        template_count=count,
        duplicate_warnings=_duplicate_warnings(warnings),
    )


def _persist_enrollment(
    session: Session,
    principal: AuthenticatedUser,
    student_id: UUID,
    batch_id: UUID,
    keyring: FaceTemplateKeyring,
    processed: _ProcessedCaptures,
    duplicate_warning_count: int,
) -> EnrollmentCaptureResultResponse:
    for result in processed.chosen:
        assert result.embedding is not None
        template_id = uuid4()
        encrypted = keyring.encrypt(
            result.embedding,
            template_id=template_id,
            student_id=student_id,
            model_name=processed.model_name,
            model_version=processed.model_version,
        )
        session.add(
            FaceTemplate(
                id=template_id,
                student_id=student_id,
                enrollment_batch_id=batch_id,
                model_name=processed.model_name,
                model_version=processed.model_version,
                embedding_ciphertext=encrypted.ciphertext,
                encryption_key_id=encrypted.key_id,
                embedding_dimension=encrypted.dimension,
                quality_metadata=dict(result.quality_metadata),
                created_by_user_id=principal.id,
            )
        )
    session.add(
        AuditLog(
            # An existing durable primary key also acts as the one-time
            # confirmation claim, atomically committed with all templates.
            id=batch_id,
            actor_user_id=principal.id,
            action="face_template.enrolled",
            entity_type="face_template_batch",
            entity_id=batch_id,
            after_state={
                "student_id": str(student_id),
                "model_name": processed.model_name,
                "model_version": processed.model_version,
                "template_count": len(processed.chosen),
                "accepted_frames": processed.accepted_frames,
                "rejected_frames": processed.rejected_frames,
                "duplicate_warning_count": duplicate_warning_count,
                "explicitly_confirmed": True,
            },
        )
    )
    try:
        session.commit()
    except SQLAlchemyError as exc:
        # A connection failure around COMMIT may lose the acknowledgment
        # after PostgreSQL committed. Rollback cannot determine the outcome.
        with suppress(SQLAlchemyError):
            session.rollback()
        if isinstance(exc, IntegrityError):
            raise ApiProblem(
                409, "enrollment_conflict", "Enrollment tidak dapat disimpan."
            ) from exc
        raise ApiProblem(
            503,
            "enrollment_commit_unconfirmed",
            "Status simpan belum dapat dipastikan.",
        ) from exc
    return EnrollmentCaptureResultResponse(
        student_id=student_id,
        enrollment_batch_id=batch_id,
        template_status="enrolled",
        accepted_frames=processed.accepted_frames,
        rejected_frames=processed.rejected_frames,
        template_count=len(processed.chosen),
        duplicate_warnings=_duplicate_warnings(duplicate_warning_count),
    )


@router.post(
    "/face-templates/{template_id}/revoke",
    response_model=TemplateRevocationResponse,
    responses=OPENAPI_ERROR_RESPONSES,
    summary="Revoke all active templates in an enrollment batch",
)
def revoke_face_template_batch(
    template_id: UUID,
    principal: EnrollmentOperator,
    session: DbSession,
    request: TemplateRevocationRequest | None = None,
) -> TemplateRevocationResponse:
    selected = session.get(FaceTemplate, template_id)
    if selected is None:
        raise ApiProblem(404, "face_template_not_found", "Template tidak ditemukan.")
    ensure_student_read(session, principal, selected.student_id)
    # Serialize with confirmation/retry for this same student, then see the
    # latest state if another request revoked the batch while we waited.
    session.execute(
        select(Student.id).where(Student.id == selected.student_id).with_for_update()
    )
    session.refresh(selected)
    if selected.revoked_at is not None:
        raise ApiProblem(
            409, "face_template_already_revoked", "Template sudah dicabut."
        )
    now = datetime.now(UTC)
    batch_templates = session.scalars(
        select(FaceTemplate).where(
            FaceTemplate.student_id == selected.student_id,
            FaceTemplate.enrollment_batch_id == selected.enrollment_batch_id,
            FaceTemplate.revoked_at.is_(None),
        )
    ).all()
    for template in batch_templates:
        template.revoked_at = now
        template.revoked_by_user_id = principal.id
        # A revoked biometric vector is no longer needed for recognition.
        template.embedding_ciphertext = None
        template.encryption_key_id = None
        template.embedding_dimension = None
    after_state = {"revoked_at": now.isoformat()}
    if request is not None:
        after_state["reason"] = request.reason
    session.add(
        AuditLog(
            actor_user_id=principal.id,
            action="face_template.revoked",
            entity_type="face_template_batch",
            entity_id=selected.enrollment_batch_id,
            before_state={
                "student_id": str(selected.student_id),
                "template_count": len(batch_templates),
            },
            after_state=after_state,
        )
    )
    session.commit()
    return TemplateRevocationResponse(
        student_id=selected.student_id,
        enrollment_batch_id=selected.enrollment_batch_id,
        revoked_templates=len(batch_templates),
        revoked_at=now,
    )


@router.get(
    "/face-templates",
    response_model=PageResponse[FaceTemplateResponse],
    responses=OPENAPI_ERROR_RESPONSES,
    summary="List face template metadata without biometric vectors",
)
def list_face_templates(
    session: DbSession,
    principal: EnrollmentOperator,
    student_id: UUID | None = None,
    include_revoked: bool = False,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> PageResponse[FaceTemplateResponse]:
    from presensi_api.api.security.scope import (
        class_ids_in_laborant_scope as _tcs_lab,
    )
    from presensi_api.api.security.scope import (
        ensure_student_read as _esr3,
    )
    from presensi_api.api.security.scope import (
        teacher_class_ids as _tcs,
    )
    from presensi_api.db.models import ClassStudent as _CS

    if not is_admin(principal):
        scope_classes: set[UUID] = set()
        if RoleCode.TEACHER in principal.roles:
            scope_classes |= _tcs(session, principal.id)
        if RoleCode.LABORANT in principal.roles:
            scope_classes |= _tcs_lab(session, principal)
        if scope_classes:
            in_scope = select(_CS.student_id).where(_CS.class_id.in_(scope_classes))
        else:
            in_scope = select(_CS.student_id).where(_CS.class_id.is_(None))
        query = select(FaceTemplate).where(FaceTemplate.student_id.in_(in_scope))
        count_query = (
            select(func.count())
            .select_from(FaceTemplate)
            .where(FaceTemplate.student_id.in_(in_scope))
        )
    else:
        query = select(FaceTemplate)
        count_query = select(func.count()).select_from(FaceTemplate)
    if student_id is not None:
        _esr3(session, principal, student_id)
        query = query.where(FaceTemplate.student_id == student_id)
        count_query = count_query.where(FaceTemplate.student_id == student_id)
    if not include_revoked:
        query = query.where(FaceTemplate.revoked_at.is_(None))
        count_query = count_query.where(FaceTemplate.revoked_at.is_(None))
    total = session.scalar(count_query) or 0
    # This metadata route does not need to load encrypted descriptors.
    rows = session.execute(
        query.with_only_columns(
            FaceTemplate.id,
            FaceTemplate.student_id,
            FaceTemplate.enrollment_batch_id,
            FaceTemplate.model_name,
            FaceTemplate.model_version,
            FaceTemplate.quality_metadata,
            FaceTemplate.created_at,
            FaceTemplate.revoked_at,
        )
        .order_by(FaceTemplate.created_at.desc(), FaceTemplate.id)
        .limit(limit)
        .offset(offset)
    ).all()
    items = [
        FaceTemplateResponse(
            id=item.id,
            student_id=item.student_id,
            enrollment_batch_id=item.enrollment_batch_id,
            model_name=item.model_name,
            model_version=item.model_version,
            quality_metadata={
                key: value
                for key, value in item.quality_metadata.items()
                if isinstance(value, (str, int, float, bool)) or value is None
            },
            created_at=as_utc(item.created_at),
            revoked_at=as_utc(item.revoked_at) if item.revoked_at else None,
        )
        for item in rows
    ]
    return PageResponse(
        items=items, pagination=Pagination(total=total, limit=limit, offset=offset)
    )


def _count_duplicate_lookalikes(
    session: Session,
    keyring: FaceTemplateKeyring,
    *,
    student_id: UUID,
    model_name: str,
    model_version: str,
    new_embeddings: tuple[tuple[float, ...], ...],
) -> int:
    """Keep the global comparison, but only return the capped audit count."""
    threshold = _duplicate_threshold()
    templates = session.scalars(
        select(FaceTemplate)
        .join(Student, Student.id == FaceTemplate.student_id)
        .where(
            FaceTemplate.student_id != student_id,
            FaceTemplate.model_name == model_name,
            FaceTemplate.model_version == model_version,
            FaceTemplate.revoked_at.is_(None),
            FaceTemplate.embedding_ciphertext.is_not(None),
            Student.is_active.is_(True),
        )
    ).all()
    max_by_student: dict[UUID, float] = {}
    for template in templates:
        if (
            template.embedding_ciphertext is None
            or template.encryption_key_id is None
            or template.embedding_dimension is None
        ):
            continue
        try:
            existing = keyring.decrypt(
                template.embedding_ciphertext,
                dimension=template.embedding_dimension,
                key_id=template.encryption_key_id,
                template_id=template.id,
                student_id=template.student_id,
                model_name=template.model_name,
                model_version=template.model_version,
            )
        except BiometricCryptographyError as exc:
            raise ApiProblem(
                503,
                "face_template_unavailable",
                "Existing templates could not be compared safely.",
            ) from exc
        similarity = max(
            cosine_similarity(candidate, existing) for candidate in new_embeddings
        )
        current = max_by_student.get(template.student_id)
        if current is None or similarity > current:
            max_by_student[template.student_id] = similarity
    return min(5, sum(score >= threshold for score in max_by_student.values()))


def _duplicate_threshold() -> float:
    raw_threshold = os.getenv("PRESENSI_ENROLLMENT_DUPLICATE_WARNING_THRESHOLD", "0.85")
    try:
        threshold = float(raw_threshold)
    except ValueError as exc:
        raise ApiProblem(
            503, "duplicate_threshold_invalid", "Duplicate review threshold is invalid."
        ) from exc
    if not math.isfinite(threshold) or not -1 <= threshold <= 1:
        raise ApiProblem(
            503, "duplicate_threshold_invalid", "Duplicate review threshold is invalid."
        )

    return threshold
