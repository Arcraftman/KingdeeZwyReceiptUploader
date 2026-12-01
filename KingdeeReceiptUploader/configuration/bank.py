"""Validation of bank keys, split settings and statement columns."""
from __future__ import annotations

import re
from typing import Any

from .common import _reject_unknown_fields
from .errors import CompanyRegistryError


BANK_KEY_PATTERN = re.compile(r"[a-z][a-z0-9_-]*")


def validate_bank_exceptions(value: object, label: str) -> list[str]:
    """Validate the exact counterparty names excluded for one company month."""
    if not isinstance(value, list):
        raise CompanyRegistryError(f"{label} 必须是名称数组")
    normalized: list[str] = []
    seen: set[str] = set()
    for index, raw_name in enumerate(value, 1):
        if not isinstance(raw_name, str) or not raw_name.strip():
            raise CompanyRegistryError(f"{label}[{index}] 必须是非空名称")
        name = raw_name.strip()
        if name in seen:
            raise CompanyRegistryError(f"{label} 包含重复名称：{name}")
        seen.add(name)
        normalized.append(name)
    return normalized


def _validate_bank_statement_column_set(value: object, label: str) -> dict[str, str | None]:
    if not isinstance(value, dict):
        raise CompanyRegistryError(f"{label} 必须是对象")
    required_columns = {
        "index_column",
        "bank_debit_column",
        "bank_credit_column",
        "counterparty_name_column",
        "remark_column",
    }
    actual_columns = set(value)
    if actual_columns != required_columns:
        missing = sorted(required_columns - actual_columns)
        extra = sorted(actual_columns - required_columns)
        details: list[str] = []
        if missing:
            details.append("缺少 " + ", ".join(missing))
        if extra:
            details.append("多出 " + ", ".join(extra))
        raise CompanyRegistryError(
            f"{label} 必须精确包含五个列配置：{'；'.join(details)}"
        )
    normalized: dict[str, str | None] = {}
    for column_key in (
        "index_column",
        "bank_debit_column",
        "bank_credit_column",
        "counterparty_name_column",
        "remark_column",
    ):
        column_value = value[column_key]
        if column_value is None:
            normalized[column_key] = None
        elif isinstance(column_value, str) and column_value.strip():
            normalized[column_key] = column_value.strip()
        else:
            raise CompanyRegistryError(
                f"{label}.{column_key} 必须是非空文本或 null"
            )
    return normalized


def validate_bank_configs(value: object, label: str) -> dict[str, dict[str, Any]]:
    if not isinstance(value, dict):
        raise CompanyRegistryError(f"{label} 必须是对象")
    normalized: dict[str, dict[str, Any]] = {}
    for raw_bank_key, raw_bank_config in value.items():
        bank_key = str(raw_bank_key)
        if not BANK_KEY_PATTERN.fullmatch(bank_key):
            raise CompanyRegistryError(
                f"{label} 的银行 key 只能使用英文小写、数字、下划线或连字符：{bank_key}"
            )
        if not isinstance(raw_bank_config, dict):
            raise CompanyRegistryError(f"{label}.{bank_key} 必须是对象")
        _reject_unknown_fields(
            raw_bank_config,
            {"enabled", "bank_account_number", "split"},
            f"{label}.{bank_key}",
        )
        if set(raw_bank_config) != {
            "enabled",
            "bank_account_number",
            "split",
        }:
            raise CompanyRegistryError(
                f"{label}.{bank_key} 必须同时包含 enabled、bank_account_number 和 split"
            )
        enabled = raw_bank_config["enabled"]
        if not isinstance(enabled, bool):
            raise CompanyRegistryError(f"{label}.{bank_key}.enabled 必须是 JSON 布尔值 true 或 false")
        bank_account_number = raw_bank_config["bank_account_number"]
        if not isinstance(bank_account_number, str) or not re.fullmatch(
            r"[0-9]+", bank_account_number.strip()
        ):
            raise CompanyRegistryError(
                f"{label}.{bank_key}.bank_account_number 必须是非空数字文本"
            )
        split = raw_bank_config["split"]
        if not isinstance(split, dict):
            raise CompanyRegistryError(f"{label}.{bank_key}.split 必须是对象")
        split_fields = {
            "parts_per_page",
            "filename_index_length",
            "filename_index_prefix",
        }
        if set(split) != split_fields:
            raise CompanyRegistryError(
                f"{label}.{bank_key}.split 必须精确包含 parts_per_page、filename_index_length、filename_index_prefix"
            )
        parts_per_page = split["parts_per_page"]
        if isinstance(parts_per_page, bool) or not isinstance(parts_per_page, int) or not 1 <= parts_per_page <= 10:
            raise CompanyRegistryError(
                f"{label}.{bank_key}.split.parts_per_page 必须是 1 到 10 的整数"
            )
        index_length = split["filename_index_length"]
        if isinstance(index_length, bool) or not isinstance(index_length, int) or not 6 <= index_length <= 50:
            raise CompanyRegistryError(
                f"{label}.{bank_key}.split.filename_index_length 必须是 6 到 50 的整数"
            )
        index_prefix = split["filename_index_prefix"]
        if not isinstance(index_prefix, str) or not re.fullmatch(r"[A-Za-z0-9]+", index_prefix):
            raise CompanyRegistryError(
                f"{label}.{bank_key}.split.filename_index_prefix 必须是大小写敏感的英文字母或数字"
            )
        if len(index_prefix) > index_length:
            raise CompanyRegistryError(
                f"{label}.{bank_key}.split.filename_index_prefix 不能长于 filename_index_length"
            )
        normalized[bank_key] = {
            "enabled": enabled,
            "bank_account_number": bank_account_number.strip(),
            "split": {
                "parts_per_page": parts_per_page,
                "filename_index_length": index_length,
                "filename_index_prefix": index_prefix,
            },
        }
    return normalized


def validate_bank_statement_columns(
    value: object,
    label: str,
    bank_configs: dict[str, dict[str, Any]],
) -> dict[str, dict[str, str | None]]:
    if not isinstance(value, dict):
        raise CompanyRegistryError(f"{label} 必须是按 bank key 配置的对象")
    if set(value) != set(bank_configs):
        missing = sorted(set(bank_configs) - set(value))
        extra = sorted(set(value) - set(bank_configs))
        raise CompanyRegistryError(
            f"{label} 必须与 banks 使用完全相同的 bank key；缺少={missing}，多出={extra}"
        )
    normalized: dict[str, dict[str, str | None]] = {}
    for bank_key, bank_config in bank_configs.items():
        columns = _validate_bank_statement_column_set(value[bank_key], f"{label}.{bank_key}")
        if bank_config["enabled"]:
            missing_columns = [key for key, column in columns.items() if column is None]
            if missing_columns:
                raise CompanyRegistryError(
                    f"{label}.{bank_key} 在银行 enabled=true 时必须填写：{', '.join(missing_columns)}"
                )
        normalized[bank_key] = columns
    return normalized
