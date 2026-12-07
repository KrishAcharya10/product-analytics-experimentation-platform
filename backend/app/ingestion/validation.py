"""Event validation against the configurable schema registry.

Every incoming event goes through `validate_event`, which returns either a
normalised, PII-minimised record ready for the raw store, or a list of
machine-readable error codes. Invalid events are never silently dropped: the
caller persists them to raw.invalid_events.
"""
from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

SCHEMA_PATH = Path(__file__).with_name("event_schemas.json")

EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
LONG_DIGITS_RE = re.compile(r"\d[\d -]{10,}\d")
EVENT_NAME_RE = r"^[a-z][a-z0-9_]{0,63}$"


@lru_cache
def load_registry(path: str | None = None) -> dict[str, Any]:
    return json.loads(Path(path or SCHEMA_PATH).read_text(encoding="utf-8"))


class EventEnvelope(BaseModel):
    """Structural contract shared by every event, independent of its type."""

    model_config = ConfigDict(extra="allow", str_strip_whitespace=True)

    event_id: uuid.UUID
    event_name: str = Field(pattern=EVENT_NAME_RE)
    schema_version: int = Field(default=1, ge=1, le=100)
    timestamp: datetime
    user_id: str | None = Field(default=None, min_length=1, max_length=128)
    anonymous_id: str | None = Field(default=None, min_length=1, max_length=128)
    session_id: str | None = Field(default=None, min_length=1, max_length=128)
    properties: dict[str, Any] = Field(default_factory=dict)
    context: dict[str, Any] = Field(default_factory=dict)

    @field_validator("timestamp", mode="before")
    @classmethod
    def _epoch_ms(cls, v: Any) -> Any:
        # Accept epoch milliseconds as well as ISO-8601 strings.
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return datetime.fromtimestamp(v / 1000.0, tz=timezone.utc)
        return v


@dataclass
class ValidatedEvent:
    event_id: str
    event_name: str
    schema_version: int
    event_time: datetime
    user_id: str | None
    anonymous_id: str | None
    session_id: str | None
    properties: dict[str, Any]
    context: dict[str, Any]
    is_late: bool
    warnings: list[str] = field(default_factory=list)
    pii_stripped: int = 0


@dataclass
class InvalidEvent:
    event_id: str | None
    event_name: str | None
    error_codes: list[str]
    errors: list[dict[str, Any]]
    payload: dict[str, Any] | None


def scrub_text(value: str) -> str:
    value = EMAIL_RE.sub("[redacted_email]", value)
    return LONG_DIGITS_RE.sub("[redacted_number]", value)


def _check_value(name: str, spec: dict[str, Any], value: Any) -> tuple[Any, str | None]:
    """Return (possibly coerced value, error code or None)."""
    t = spec["type"]
    if t in ("string", "enum"):
        if not isinstance(value, str):
            return value, f"type_error:{name}"
        if t == "enum" and value not in spec["values"]:
            return value, f"enum_error:{name}"
        if spec.get("scrub"):
            value = scrub_text(value)
        if len(value) > spec.get("max_len", 256):
            return value, f"length_error:{name}"
        return value, None
    if t == "boolean":
        return (value, None) if isinstance(value, bool) else (value, f"type_error:{name}")
    if t in ("number", "integer"):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return value, f"type_error:{name}"
        if t == "integer" and not float(value).is_integer():
            return value, f"type_error:{name}"
        if value != value or value in (float("inf"), float("-inf")):  # NaN / inf
            return value, f"type_error:{name}"
        if "min" in spec and value < spec["min"]:
            return value, f"range_error:{name}"
        if "max" in spec and value > spec["max"]:
            return value, f"range_error:{name}"
        return (int(value) if t == "integer" else float(value)), None
    return value, f"schema_error:{name}"


def _scrub_payload(payload: Any) -> Any:
    """Copy of an invalid payload safe to keep for debugging (PII keys dropped, text scrubbed)."""
    deny = set(load_registry()["pii_denylist"])
    if isinstance(payload, dict):
        return {k: _scrub_payload(v) for k, v in payload.items() if k.lower() not in deny}
    if isinstance(payload, list):
        return [_scrub_payload(v) for v in payload[:50]]
    if isinstance(payload, str):
        return scrub_text(payload[:500])
    return payload


def validate_event(
    raw: Any,
    *,
    now: datetime,
    max_future_skew_s: int,
    max_event_age_days: int,
    late_threshold_s: int,
    received_at: datetime | None = None,
) -> ValidatedEvent | InvalidEvent:
    registry = load_registry()
    received_at = received_at or now

    if not isinstance(raw, dict):
        return InvalidEvent(None, None, ["not_an_object"], [{"msg": "event must be a JSON object"}], None)

    try:
        env = EventEnvelope.model_validate(raw)
    except ValidationError as exc:
        codes, details = [], []
        for err in exc.errors():
            loc = ".".join(str(p) for p in err["loc"]) or "event"
            codes.append(f"envelope_error:{loc}")
            details.append({"loc": loc, "msg": err["msg"]})
        return InvalidEvent(
            str(raw.get("event_id")) if raw.get("event_id") is not None else None,
            raw.get("event_name") if isinstance(raw.get("event_name"), str) else None,
            sorted(set(codes)), details, _scrub_payload(raw),
        )

    errors: list[str] = []
    warnings: list[str] = []
    pii_stripped = 0
    deny = set(registry["pii_denylist"])

    # --- top-level extras are not part of the contract: drop, flag PII ---
    for extra in (env.model_extra or {}):
        if extra.lower() in deny:
            pii_stripped += 1
            warnings.append(f"pii_stripped:{extra}")
        else:
            warnings.append(f"unknown_field:{extra}")

    # --- timestamp ------------------------------------------------------
    ts = env.timestamp
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
        warnings.append("naive_timestamp_assumed_utc")
    ts = ts.astimezone(timezone.utc)
    if ts > received_at + timedelta(seconds=max_future_skew_s):
        errors.append("future_timestamp")
    if ts < received_at - timedelta(days=max_event_age_days):
        errors.append("timestamp_too_old")
    is_late = (received_at - ts).total_seconds() > late_threshold_s

    # --- schema ---------------------------------------------------------
    spec = registry["events"].get(env.event_name)
    version_spec = None
    if spec is None:
        errors.append("unknown_event")
    else:
        version_spec = spec["versions"].get(str(env.schema_version))
        if version_spec is None:
            errors.append("unsupported_schema_version")

    # --- identity -------------------------------------------------------
    if not env.user_id and not env.anonymous_id:
        errors.append("missing_identity")
    elif spec is not None and spec.get("identity") == "user_required" and not env.user_id:
        errors.append("missing_user_id")

    # --- properties -----------------------------------------------------
    props_out: dict[str, Any] = {}
    if version_spec is not None:
        required, optional = version_spec["required"], version_spec["optional"]
        for name, pspec in required.items():
            if name not in env.properties or env.properties[name] is None:
                errors.append(f"missing_required:{name}")
        for name, value in env.properties.items():
            if name.lower() in deny:
                pii_stripped += 1
                warnings.append(f"pii_stripped:{name}")
                continue
            pspec = required.get(name) or optional.get(name)
            if pspec is None:
                if registry.get("unknown_properties", "strip") == "allow":
                    props_out[name] = value
                warnings.append(f"unknown_property:{name}")
                continue
            if value is None:
                continue  # optional property explicitly null → treated as missing
            coerced, err = _check_value(name, pspec, value)
            if err:
                errors.append(err)
            else:
                props_out[name] = coerced

    # --- context (all optional, PII-minimised) ----------------------------
    ctx_out: dict[str, Any] = {}
    for name, value in env.context.items():
        if name.lower() in deny:
            pii_stripped += 1
            warnings.append(f"pii_stripped:context.{name}")
            continue
        cspec = registry["context"].get(name)
        if cspec is None:
            warnings.append(f"unknown_context:{name}")
            continue
        if value is None:
            continue
        coerced, err = _check_value(name, cspec, value)
        if err:
            warnings.append(f"context_{err}")
        else:
            ctx_out[name] = coerced

    if errors:
        return InvalidEvent(str(env.event_id), env.event_name, sorted(set(errors)),
                            [{"code": c} for c in sorted(set(errors))], _scrub_payload(raw))

    return ValidatedEvent(
        event_id=str(env.event_id), event_name=env.event_name, schema_version=env.schema_version,
        event_time=ts, user_id=env.user_id, anonymous_id=env.anonymous_id, session_id=env.session_id,
        properties=props_out, context=ctx_out, is_late=is_late, warnings=warnings, pii_stripped=pii_stripped,
    )
