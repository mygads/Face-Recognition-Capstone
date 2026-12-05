"""Scoped, non-recording preview. No public identity lookup or attendance writes."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from presensi_api.api.errors import ApiProblem
from presensi_api.api.security.roles import AuthenticatedUser, RoleCode
from presensi_api.api.security.scope import class_ids_in_laborant_scope
from presensi_api.browser_capture_service import MAX_TEMPLATES, MODEL_NAME
from presensi_api.db.models import ClassStudent, FaceTemplate, SchoolClass, Student
from presensi_api.session_lifecycle import as_utc


@dataclass(frozen=True)
class PreviewGallery:
    revision: str
    templates: tuple[FaceTemplate, ...]
    classes: tuple[UUID, ...]


def scoped_preview_gallery(
    db: Session, actor: AuthenticatedUser, version: str
) -> PreviewGallery:
    classes = select(SchoolClass.id).where(SchoolClass.is_active.is_(True))
    if RoleCode.ADMIN not in actor.roles:
        classes = classes.where(
            SchoolClass.id.in_(class_ids_in_laborant_scope(db, actor))
        )
    class_ids = tuple(sorted(db.scalars(classes).all(), key=str))
    members = select(ClassStudent.student_id).where(
        ClassStudent.class_id.in_(class_ids)
    )
    rows = tuple(
        db.scalars(
            select(FaceTemplate)
            .join(Student, Student.id == FaceTemplate.student_id)
            .where(
                FaceTemplate.student_id.in_(members),
                Student.is_active.is_(True),
                FaceTemplate.revoked_at.is_(None),
                FaceTemplate.model_name == MODEL_NAME,
                FaceTemplate.model_version == version,
            )
            .order_by(FaceTemplate.id)
            .limit(MAX_TEMPLATES + 1)
        ).all()
    )
    if len(rows) > MAX_TEMPLATES:
        raise ApiProblem(
            409, "preview_gallery_too_large", "Galeri preview melebihi kapasitas."
        )
    if len({row.student_id for row in rows}) < 2:
        raise ApiProblem(
            409,
            "preview_gallery_insufficient",
            "Minimal dua identitas terdaftar diperlukan dalam cakupan Anda.",
        )
    digest = hashlib.sha256(f"identity-preview:{actor.id}:{version}".encode())
    for class_id in class_ids:
        digest.update(f":{class_id}".encode())
    for row in rows:
        digest.update(
            f":{row.id}:{row.student_id}:{as_utc(row.updated_at).isoformat()}".encode()
        )
    return PreviewGallery(digest.hexdigest(), rows, class_ids)


def preview_class_names(
    db: Session, gallery: PreviewGallery, student_id: UUID
) -> list[str]:
    return list(
        db.scalars(
            select(SchoolClass.name)
            .join(ClassStudent, ClassStudent.class_id == SchoolClass.id)
            .where(
                ClassStudent.student_id == student_id,
                SchoolClass.id.in_(gallery.classes),
                SchoolClass.is_active.is_(True),
            )
            .distinct()
            .order_by(SchoolClass.name)
        ).all()
    )
