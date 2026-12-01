from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Mapping


MONTH_PATTERN = re.compile(r"\d{4}-(0[1-9]|1[0-2])")
INPUT_KEYS = {
    "usage_confirmation_enabled",
    "usage_filename",
    "usage_column",
    "usage_confirmation_layout",
    "research_income_layout", "research_income_filename",
    "research_income_matching_enabled",
    "auxiliary_create_missing",
}


class MonthConfigError(ValueError):
    pass


@dataclass(frozen=True)
class MonthConfig:
    """Validated month input settings embedded in project.json/run.json."""

    company: str
    month: str
    usage_filename: str = "usage_confirmation.xlsx"
    usage_column: str = "E"
    usage_confirmation_layout: dict | None = None
    usage_confirmation_enabled: bool | None = None
    research_income_layout: dict | None = None
    research_income_filename: str = "research_income.xls"
    research_income_matching_enabled: bool = False
    auxiliary_create_missing: bool = True

    @classmethod
    def from_mapping(
        cls,
        company: str,
        month: str,
        value: Mapping[str, Any] | None,
    ) -> "MonthConfig":
        company_key = str(company or "").strip()
        normalized_month = str(month or "").strip()
        if not company_key:
            raise MonthConfigError("月份输入配置缺少资料公司")
        if not MONTH_PATTERN.fullmatch(normalized_month):
            raise MonthConfigError("月份必须严格使用 YYYY-MM")
        if not isinstance(value, Mapping):
            raise MonthConfigError("project.input 必须是对象")
        unexpected = sorted(set(value) - INPUT_KEYS)
        if unexpected:
            raise MonthConfigError("project.input 包含不支持的字段：" + ", ".join(unexpected))
        fields = {
            "usage_filename": str(value.get("usage_filename") or "").strip(),
            "usage_column": str(value.get("usage_column") or "").strip(),
            "research_income_filename": str(value.get("research_income_filename", "research_income.xls")).strip(),
        }
        missing = [key for key, field_value in fields.items() if not field_value]
        if missing:
            raise MonthConfigError("project.input 缺少字段：" + ", ".join(missing))
        if "usage_confirmation_enabled" in value:
            setting = value["usage_confirmation_enabled"]
            if not isinstance(setting, bool):
                raise MonthConfigError("project.input.usage_confirmation_enabled 必须是布尔值")
            fields["usage_confirmation_enabled"] = setting
        for key, default in (("research_income_matching_enabled", False), ("auxiliary_create_missing", True)):
            setting = value.get(key, default)
            if not isinstance(setting, bool):
                raise MonthConfigError(f"project.input.{key} 必须是布尔值")
            fields[key] = setting
        from .usage_layout import validate_usage_layout
        fields["usage_confirmation_layout"] = validate_usage_layout(value.get("usage_confirmation_layout"))
        from .research_income import validate_research_layout
        fields["research_income_layout"] = validate_research_layout(value.get("research_income_layout"))
        return cls(company=company_key, month=normalized_month, **fields)
