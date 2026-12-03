"""One installation mode, never a caller-supplied choice."""

from __future__ import annotations

import os
from typing import Literal, cast

from presensi_api.api.errors import ApiProblem

DeploymentMode = Literal["edge", "central", "web-central"]
ProfileName = Literal["AI_EDGE", "AI_CENTRAL", "AI_WEB_CENTRAL"]


def deployment_mode() -> DeploymentMode:
    mode = os.getenv("PRESENSI_LOCAL_AI_PROFILE", "edge").strip().lower()
    if mode not in {"edge", "central", "web-central"}:
        raise ValueError(
            "PRESENSI_LOCAL_AI_PROFILE must be edge, central or web-central."
        )
    return cast(DeploymentMode, mode)


def deployment_name() -> ProfileName:
    return {
        "edge": "AI_EDGE",
        "central": "AI_CENTRAL",
        "web-central": "AI_WEB_CENTRAL",
    }[deployment_mode()]  # type: ignore[return-value]


def require_web_profile() -> None:
    if deployment_mode() != "web-central":
        raise ApiProblem(409, "profile_inactive", "Profil kamera browser tidak aktif.")


def native_profile_allowed(profile: str) -> bool:
    # Old tests/legacy API-only deployments did not declare a mode. An explicitly
    # configured installation is exclusive; a browser device never has a native token.
    if profile == "WEB_CAPTURE":
        return False
    if os.getenv("PRESENSI_LOCAL_AI_PROFILE") is None:
        return profile in {"AI_EDGE", "STB_GATEWAY"}
    return (deployment_mode() == "edge" and profile == "AI_EDGE") or (
        deployment_mode() == "central" and profile == "STB_GATEWAY"
    )
