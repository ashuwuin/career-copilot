"""Compact Telegram inline keyboard callback helpers (strictly <= 64 bytes)."""

from __future__ import annotations

from typing import Literal
from uuid import UUID

MAX_CALLBACK_BYTES = 64


def short_uuid(uid: UUID) -> str:
    """First 12 hex chars of a UUID (48 bits) to keep callback_data compact."""
    return uid.hex[:12]


def encode_feedback_callback(
    job_id: UUID, action: Literal["up", "down", "why"]
) -> str:
    data = f"fb:{short_uuid(job_id)}:{action}"
    assert len(data.encode("utf-8")) <= MAX_CALLBACK_BYTES
    return data


def decode_feedback_callback(data: str) -> tuple[str, Literal["up", "down", "why"]] | None:
    parts = data.split(":")
    if len(parts) != 3 or parts[0] != "fb" or parts[2] not in ("up", "down", "why"):
        return None
    return parts[1], parts[2]  # type: ignore[return-value]


def encode_profile_callback(
    profile_id: UUID, action: Literal["confirm", "discard"]
) -> str:
    data = f"prof:{short_uuid(profile_id)}:{action}"
    assert len(data.encode("utf-8")) <= MAX_CALLBACK_BYTES
    return data


def decode_profile_callback(data: str) -> tuple[str, Literal["confirm", "discard"]] | None:
    parts = data.split(":")
    if len(parts) != 3 or parts[0] != "prof" or parts[2] not in ("confirm", "discard"):
        return None
    return parts[1], parts[2]  # type: ignore[return-value]
