from fastapi import APIRouter

from presensi_api.api.v1.routers import (
    accounts,
    ai_configuration,
    attendance,
    audit,
    auth,
    browser_capture,
    device_runtime,
    enrollment_templates,
    health,
    kiosks,
    laboratories_devices,
    public_display,
    reports,
    schedules,
    session_dashboard,
    sessions,
    student_imports,
    students_classes,
    system_status,
)

api_v1_router = APIRouter(prefix="/api/v1")
api_v1_router.include_router(health.router)
api_v1_router.include_router(browser_capture.router)
api_v1_router.include_router(system_status.router)
api_v1_router.include_router(ai_configuration.router)
api_v1_router.include_router(auth.router)
api_v1_router.include_router(accounts.router)
api_v1_router.include_router(students_classes.router)
api_v1_router.include_router(student_imports.router)
api_v1_router.include_router(laboratories_devices.router)
api_v1_router.include_router(device_runtime.router)
api_v1_router.include_router(schedules.router)
api_v1_router.include_router(sessions.router)
api_v1_router.include_router(public_display.router)
api_v1_router.include_router(session_dashboard.router)
api_v1_router.include_router(enrollment_templates.router)
api_v1_router.include_router(attendance.router)
api_v1_router.include_router(reports.router)
api_v1_router.include_router(kiosks.router)
api_v1_router.include_router(audit.router)
