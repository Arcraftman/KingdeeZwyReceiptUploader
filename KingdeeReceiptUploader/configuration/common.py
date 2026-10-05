"""Shared strict-schema validation helpers."""
from __future__ import annotations

from typing import Any

from .errors import CompanyRegistryError


def _reject_unknown_fields(value: dict[str, Any], allowed: set[str], label: str) -> None:
    unknown = sorted(set(value) - allowed)
    if unknown:
        raise CompanyRegistryError(f"{label} 包含不支持的字段：{', '.join(unknown)}")
