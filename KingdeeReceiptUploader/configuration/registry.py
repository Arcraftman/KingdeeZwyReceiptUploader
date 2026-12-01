"""Company registry loading and validation."""
from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any
from ..source_profile import BUILT_IN_SOURCES, normalize_source_key
from .bank import (
    BANK_KEY_PATTERN,
    _validate_bank_statement_column_set,
    validate_bank_configs,
    validate_bank_exceptions,
    validate_bank_statement_columns,
)
from .common import _reject_unknown_fields
from .errors import CompanyRegistryError
from .models import (
    AccountbookProfile, CompanyJob, CompanyProfile, DatasetProfile,
    TemplateCompanyProfile, WORKFLOW_STAGE_PLAN, workflow_stage_plan,
)
from .paths import resolve_project_path, workspace_relative_path
from .settings import DEFAULT_PIPELINE_PATHS, build_job_settings, deep_merge


MONTH_PATTERN = re.compile(r"\d{4}-(0[1-9]|1[0-2])")


def normalize_month(value: object) -> str:
    month = str(value or "").strip()
    if not MONTH_PATTERN.fullmatch(month):
        raise CompanyRegistryError("月份必须严格使用 YYYY-MM，例如 2026-08")
    return month


def safe_company_filename_part(value: str) -> str:
    result = re.sub(r'[<>:"/\\|?*]+', "_", str(value or "")).strip(" .")
    if not result:
        raise CompanyRegistryError("真实公司名不能生成有效文件名")
    return result


def company_config_filename(company_id: str, company_name: str) -> str:
    normalized_id = str(company_id or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]+", normalized_id):
        raise CompanyRegistryError(f"company_id 不能生成有效文件名：{company_id}")
    return f"company_{normalized_id}_{safe_company_filename_part(company_name)}.json"


def _read_object(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CompanyRegistryError(f"无法读取配置 {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise CompanyRegistryError(f"配置必须是 JSON 对象：{path}")
    return value


def _required_text(value: Any, label: str) -> str:
    result = str(value or "").strip()
    if not result:
        raise CompanyRegistryError(f"缺少 {label}")
    return result


def _strict_bool(value: Any, label: str, *, default: bool = True) -> bool:
    if value is None:
        return default
    if not isinstance(value, bool):
        raise CompanyRegistryError(f"{label} 必须是 JSON 布尔值 true 或 false")
    return value


def load_accountbooks(path: Path) -> dict[str, AccountbookProfile]:
    payload = _read_object(path)
    if payload.get("version") != 2:
        raise CompanyRegistryError(f"账套注册表版本必须为 2：{path}")
    _reject_unknown_fields(payload, {"version", "accountbooks"}, "accountbooks.json")
    rows = payload.get("accountbooks")
    if not isinstance(rows, list):
        raise CompanyRegistryError("accountbooks.json.accountbooks 必须是数组")
    result: dict[str, AccountbookProfile] = {}
    identities: set[tuple[str, str]] = set()
    for index, row in enumerate(rows, start=1):
        if not isinstance(row, dict):
            raise CompanyRegistryError(f"accountbooks[{index}] 必须是对象")
        _reject_unknown_fields(
            row,
            {"key", "name", "company_id", "login_account", "enabled", "session_file"},
            f"accountbooks[{index}]",
        )
        key = _required_text(row.get("key"), f"accountbooks[{index}].key")
        name = _required_text(row.get("name"), f"accountbooks[{index}].name")
        login_account = str(row.get("login_account") or "default").strip()
        identity = (login_account, name)
        if key in result or identity in identities:
            raise CompanyRegistryError(f"账套 key 或账号内公司名称重复：{key}/{login_account}/{name}")
        result[key] = AccountbookProfile(
            key=key,
            name=name,
            session_file=_required_text(row.get("session_file"), f"{key}.session_file"),
            login_account=login_account,
            company_id=_required_text(row.get("company_id"), f"{key}.company_id"),
            enabled=_strict_bool(row.get("enabled"), f"{key}.enabled"),
        )
        identities.add(identity)
    if not result:
        raise CompanyRegistryError("账套注册表为空")
    return result


def dataset_from_company(company: CompanyProfile) -> DatasetProfile:
    return DatasetProfile(
        key=company.key,
        entity_name=company.name,
        data_root=company.data_root,
    )


def resolve_company_template(root: Path, key: str, name: str) -> TemplateCompanyProfile:
    """Resolve one company's template directly from templates/<company_key>."""
    normalized = _required_text(key, "template_company").lower()
    if not normalized.startswith("company_") or any(
        character not in "abcdefghijklmnopqrstuvwxyz0123456789_-"
        for character in normalized
    ):
        raise CompanyRegistryError(f"template_company 必须使用 company_<company_id>：{key}")
    templates_root = (root / "templates").resolve()
    template_root = (templates_root / normalized).resolve()
    try:
        template_root.relative_to(templates_root)
    except ValueError as exc:
        raise CompanyRegistryError(f"模板目录越过 templates：{normalized}") from exc
    if not template_root.is_dir():
        raise CompanyRegistryError(f"公司模板目录不存在：{template_root}")
    if not (template_root / "index.json").is_file():
        raise CompanyRegistryError(f"公司模板缺少 index.json：{template_root}")
    return TemplateCompanyProfile(
        key=normalized,
        name=_required_text(name, "company_name"),
        directory=normalized,
    )


def load_template_companies(path: Path) -> dict[str, TemplateCompanyProfile]:
    payload = _read_object(path)
    if payload.get("version") != 2:
        raise CompanyRegistryError(f"模板注册表版本必须为 2：{path}")
    _reject_unknown_fields(
        payload,
        {"version", "default_base_template", "template_companies"},
        "template_companies.json",
    )
    rows = payload.get("template_companies")
    if not isinstance(rows, list):
        raise CompanyRegistryError("template_companies.json.template_companies 必须是数组")
    result: dict[str, TemplateCompanyProfile] = {}
    for index, row in enumerate(rows, start=1):
        if not isinstance(row, dict):
            raise CompanyRegistryError(f"template_companies[{index}] 必须是对象")
        _reject_unknown_fields(
            row,
            {"key", "name", "directory", "enabled"},
            f"template_companies[{index}]",
        )
        key = _required_text(row.get("key"), f"template_companies[{index}].key")
        if key in result:
            raise CompanyRegistryError(f"模板公司 key 重复：{key}")
        directory = _required_text(row.get("directory"), f"{key}.directory")
        candidate = Path(directory)
        if candidate.is_absolute() or ".." in candidate.parts:
            raise CompanyRegistryError(f"模板公司目录必须是 templates 下的相对路径：{directory}")
        result[key] = TemplateCompanyProfile(
            key=key,
            name=_required_text(row.get("name"), f"{key}.name"),
            directory=directory,
            enabled=_strict_bool(row.get("enabled"), f"{key}.enabled"),
        )
    if not result:
        raise CompanyRegistryError("模板公司注册表为空")
    return result


def load_company_profile(path: Path) -> CompanyProfile:
    payload = _read_object(path)
    _reject_unknown_fields(
        payload,
        {"version", "company_key", "company_id", "company_name", "template_company"},
        f"公司配置 {path.name}",
    )
    company_id = _required_text(payload.get("company_id"), "company_id")
    company_name = _required_text(payload.get("company_name"), "company_name")
    expected_name = company_config_filename(company_id, company_name)
    if path.name != expected_name:
        raise CompanyRegistryError(f"公司配置文件名不符合统一规则：应为 {expected_name}")
    if payload.get("version") != 3:
        raise CompanyRegistryError(f"公司配置版本必须为 3：{path}")
    company_key = _required_text(payload.get("company_key"), "company_key")
    expected_key = f"company_{company_id.lower()}"
    if company_key != expected_key:
        raise CompanyRegistryError(f"company_key 必须统一为 {expected_key}：{path}")
    return CompanyProfile(
        key=company_key,
        company_id=company_id,
        name=company_name,
        template_company=_required_text(payload.get("template_company"), "template_company"),
        data_root=(Path("runtime") / "data" / "inbox" / path.stem).as_posix(),
    )


def load_company_jobs(path: Path, company: CompanyProfile) -> list[CompanyJob]:
    """Load one company's one-month project.json as the only run configuration."""
    payload = _read_object(path)
    if payload.get("version") != 8:
        raise CompanyRegistryError(f"月份配置版本必须为 8：{path}")
    _reject_unknown_fields(
        payload,
        {"version", "month", "dataset", "target", "input", "defaults", "sources"},
        "project.json",
    )
    dataset = payload.get("dataset")
    if not isinstance(dataset, dict):
        raise CompanyRegistryError("project.dataset 必须是显式资料公司对象")
    _reject_unknown_fields(dataset, {"company_key", "company_id", "company_name"}, "project.dataset")
    dataset_company_key = _required_text(dataset.get("company_key"), "project.dataset.company_key")
    dataset_company_id = _required_text(dataset.get("company_id"), "project.dataset.company_id")
    dataset_company_name = _required_text(dataset.get("company_name"), "project.dataset.company_name")
    month = normalize_month(_required_text(payload.get("month"), "project.month"))
    if (
        dataset_company_key != company.key
        or dataset_company_id != company.company_id
        or dataset_company_name != company.name
    ):
        raise CompanyRegistryError(
            f"project.dataset 与资料公司配置身份不一致：{path}"
        )
    target = payload.get("target")
    if not isinstance(target, dict):
        raise CompanyRegistryError("project.target 必须是显式目标账套对象")
    _reject_unknown_fields(target, {"accountbook_key", "company_id", "company_name"}, "project.target")
    target_accountbook = _required_text(target.get("accountbook_key"), "project.target.accountbook_key")
    target_company_id = _required_text(target.get("company_id"), "project.target.company_id")
    target_company_name = _required_text(target.get("company_name"), "project.target.company_name")
    input_config = payload.get("input")
    if not isinstance(input_config, dict):
        raise CompanyRegistryError("project.input 必须是对象")
    _reject_unknown_fields(
        input_config,
        {"usage_confirmation_enabled", "usage_filename", "usage_column", "usage_confirmation_layout", "research_income_layout", "research_income_filename", "research_income_matching_enabled", "auxiliary_create_missing"},
        "project.input",
    )
    normalized_input = {
        "usage_filename": _required_text(input_config.get("usage_filename"), "project.input.usage_filename"),
        "usage_column": _required_text(input_config.get("usage_column"), "project.input.usage_column"),
        "research_income_filename": _required_text(input_config.get("research_income_filename", "research_income.xls"), "project.input.research_income_filename"),
        "research_income_matching_enabled": _strict_bool(input_config.get("research_income_matching_enabled"), "project.input.research_income_matching_enabled", default=False),
        "auxiliary_create_missing": _strict_bool(input_config.get("auxiliary_create_missing"), "project.input.auxiliary_create_missing", default=True),
    }
    from KingdeeReceiptUploader.research_income import validate_research_layout
    normalized_input["research_income_layout"] = validate_research_layout(input_config.get("research_income_layout"))
    from KingdeeReceiptUploader.usage_layout import validate_usage_layout
    if "usage_confirmation_layout" in input_config:
        normalized_input["usage_confirmation_layout"] = validate_usage_layout(input_config["usage_confirmation_layout"])
    if "usage_confirmation_enabled" in input_config:
        normalized_input["usage_confirmation_enabled"] = _strict_bool(
            input_config["usage_confirmation_enabled"], "project.input.usage_confirmation_enabled", default=True,
        )
    defaults = payload.get("defaults")
    if not isinstance(defaults, dict):
        raise CompanyRegistryError("project.defaults 必须是对象")
    shared_configurable_fields = {
        "analysis_validation",
        "ocr_workers",
        "llm_workers",
        "purpose",
        "only_mapped_invoices",
    }
    default_configurable_fields = {
        *shared_configurable_fields,
        "upload_to_dataset_enabled",
    }
    _reject_unknown_fields(defaults, default_configurable_fields, "project.defaults")
    for label in ("upload_to_dataset_enabled", "only_mapped_invoices"):
        if label in defaults:
            _strict_bool(defaults[label], f"project.defaults.{label}", default=False)
    upload_to_dataset_enabled = _strict_bool(
        defaults.get("upload_to_dataset_enabled"),
        "project.defaults.upload_to_dataset_enabled",
        default=False,
    )
    if upload_to_dataset_enabled:
        target_accountbook = dataset_company_key
        target_company_id = dataset_company_id
        target_company_name = dataset_company_name

    def effective_source_settings(
        row: dict[str, Any], label: str, source: str
    ) -> dict[str, Any]:
        source_fields = {
            "enabled",
            "stage",
            *shared_configurable_fields,
        }
        if source == "bank":
            source_fields.add("banks")
            source_fields.add("exceptions")
            source_fields.add("remark_exception")
            source_fields.add("statement_columns")
        if source == "purchase":
            source_fields.add("usage_confirmation_enabled")
        _reject_unknown_fields(row, source_fields, label)
        for boolean_key in ("only_mapped_invoices",):
            if boolean_key in row:
                _strict_bool(row[boolean_key], f"{label}.{boolean_key}", default=False)
        result: dict[str, Any] = {}
        for key in (
            "analysis_validation",
            "ocr_workers",
            "llm_workers",
            "only_mapped_invoices",
        ):
            if key in defaults:
                result[key] = copy.deepcopy(defaults[key])
            if key in row:
                result[key] = copy.deepcopy(row[key])
        workflow_stage = _required_text(row.get("stage"), f"{label}.stage").lower()
        workflow_stage_plan(workflow_stage)
        if workflow_stage in {"match", "verify"} and source != "bank":
            raise CompanyRegistryError("match/verify阶段仅用于bank")
        result["workflow_stage"] = workflow_stage
        if source == "purchase":
            result["usage_confirmation_enabled"] = _strict_bool(
                input_config.get("usage_confirmation_enabled", row.get("usage_confirmation_enabled")),
                f"{label}.usage_confirmation_enabled",
                default=True,
            )
        if source == "bank":
            if "banks" not in row:
                raise CompanyRegistryError(
                    "sources.bank 缺少统一多银行配置 banks"
                )
            if "statement_columns" not in row:
                raise CompanyRegistryError(
                    "sources.bank 缺少独立银行流水列配置 statement_columns"
                )
            bank_configs = validate_bank_configs(
                row["banks"], "sources.bank.banks"
            )
            statement_columns = validate_bank_statement_columns(
                row["statement_columns"],
                "sources.bank.statement_columns",
                bank_configs,
            )
            result["banks"] = {
                bank_key: {**bank_config, "statement_columns": statement_columns[bank_key]}
                for bank_key, bank_config in bank_configs.items()
            }
            result["statement_columns"] = statement_columns
            result["remark_exception"] = validate_bank_exceptions(row.get("remark_exception", []), "sources.bank.remark_exception")
        return result

    sources = payload.get("sources")
    if not isinstance(sources, dict):
        raise CompanyRegistryError("project.sources 必须是对象")
    if set(sources) != set(BUILT_IN_SOURCES):
        raise CompanyRegistryError("project.sources 必须固定包含 sales、purchase、bank、misc")
    result: list[CompanyJob] = []
    for source in BUILT_IN_SOURCES:
        row = sources[source]
        if not isinstance(row, dict):
            raise CompanyRegistryError(f"sources.{source} 必须是对象")
        missing_core = sorted(
            {"enabled", "stage"} - set(row)
        )
        if missing_core:
            raise CompanyRegistryError(
                f"sources.{source} 缺少精确运行字段：{', '.join(missing_core)}"
            )
        job_enabled = row["enabled"]
        if not isinstance(job_enabled, bool):
            raise CompanyRegistryError(f"sources.{source}.enabled 必须是 JSON 布尔值 true 或 false")
        if source == "bank" and job_enabled and not any(
            isinstance(bank, dict) and bank.get("enabled") is True
            for bank in (row.get("banks") or {}).values()
        ):
            raise CompanyRegistryError(
                "sources.bank.enabled=true 时 banks 必须至少启用一家银行"
            )
        workflow_stage = _required_text(row.get("stage"), f"sources.{source}.stage").lower()
        workflow_stage_plan(workflow_stage)
        overrides = effective_source_settings(row, f"sources.{source}", source)
        result.append(CompanyJob(
            accountbook=target_accountbook,
            prior_target_accountbook=(
                _required_text(target.get("accountbook_key"), "project.target.accountbook_key")
                if upload_to_dataset_enabled else ""
            ),
            dataset=dataset_company_key,
            month=month,
            template_company=company.template_company,
            stage=workflow_stage,
            source=source,
            purpose=str(row.get("purpose", defaults.get("purpose", "production"))),
            upload_to_dataset_enabled=upload_to_dataset_enabled,
            enabled=job_enabled,
            overrides=overrides,
            target_company_id=target_company_id,
            target_company_name=target_company_name,
            input_config=normalized_input,
        ))
    return result


def resolve_target_accountbook(
    job: CompanyJob,
    accountbooks: dict[str, AccountbookProfile],
) -> AccountbookProfile:
    """Resolve and verify the explicit target declared by a month project."""
    accountbook = accountbooks.get(job.accountbook)
    if accountbook is None or not accountbook.enabled:
        raise CompanyRegistryError(f"目标账套不存在或未启用：{job.accountbook}")
    if not job.target_company_id or not job.target_company_name:
        raise CompanyRegistryError("月份任务缺少显式 target.company_id 或 target.company_name")
    if not accountbook.company_id:
        raise CompanyRegistryError(f"目标账套缺少 company_id：{accountbook.key}")
    if accountbook.company_id != job.target_company_id:
        raise CompanyRegistryError(
            f"目标账套 company_id 不一致：project={job.target_company_id}，accountbooks={accountbook.company_id}"
        )
    if accountbook.name != job.target_company_name:
        raise CompanyRegistryError(
            f"目标账套公司名不一致：project={job.target_company_name}，accountbooks={accountbook.name}"
        )
    return accountbook


def load_pipeline_defaults(path: Path) -> dict[str, Any]:
    payload = _read_object(path)
    if payload.get("version") != 2:
        raise CompanyRegistryError(f"流水线技术配置版本必须为 2：{path}")
    _reject_unknown_fields(payload, {"version", "ocr_workers", "llm_workers", "llm"}, "pipeline.defaults.json")
    for key in ("ocr_workers", "llm_workers"):
        value = payload.get(key)
        if not isinstance(value, int) or isinstance(value, bool) or value < 1:
            raise CompanyRegistryError(f"pipeline.defaults.json.{key} 必须是正整数")
    llm = payload.get("llm")
    if not isinstance(llm, dict):
        raise CompanyRegistryError("pipeline.defaults.json.llm 必须是对象")
    _reject_unknown_fields(
        llm,
        {"provider_name", "model", "endpoint", "api_key_env", "enable_thinking", "timeout_seconds"},
        "pipeline.defaults.json.llm",
    )
    for key in ("provider_name", "model", "endpoint", "api_key_env"):
        _required_text(llm.get(key), f"pipeline.defaults.json.llm.{key}")
    _strict_bool(llm.get("enable_thinking"), "pipeline.defaults.json.llm.enable_thinking", default=False)
    timeout = llm.get("timeout_seconds")
    if not isinstance(timeout, int) or isinstance(timeout, bool) or timeout < 1:
        raise CompanyRegistryError("pipeline.defaults.json.llm.timeout_seconds 必须是正整数")
    return copy.deepcopy(payload)


def validate_accountbook_session(project_root: Path, accountbook: AccountbookProfile) -> Path:
    session_path = resolve_project_path(project_root, accountbook.session_file)
    payload = _read_object(session_path)
    actual = str(payload.get("company_name") or "").strip()
    if actual != accountbook.name:
        raise CompanyRegistryError(f"账套会话不匹配：配置={accountbook.name}，会话={actual or '未标明公司'}，文件={session_path}")
    actual_company_id = str(payload.get("company_id") or "").strip()
    if actual_company_id != accountbook.company_id:
        raise CompanyRegistryError(
            f"账套会话 company_id 不匹配：配置={accountbook.company_id}，"
            f"会话={actual_company_id or '未标明'}，请重新登录：{session_path}"
        )
    if not str(payload.get("dbid") or "").strip():
        raise CompanyRegistryError(f"账套会话缺少锁定 DBID，请重新登录：{session_path}")
    if not isinstance(payload.get("cookies"), list) or not payload.get("access_token"):
        raise CompanyRegistryError(f"账套会话缺少 Cookie 或 access_token：{session_path}")
    return session_path


__all__ = [
    "CompanyRegistryError",
    "MONTH_PATTERN",
    "BANK_KEY_PATTERN",
    "validate_bank_exceptions",
    "validate_bank_configs",
    "validate_bank_statement_columns",
    "normalize_month",
    "safe_company_filename_part",
    "company_config_filename",
    "workspace_relative_path",
    "AccountbookProfile",
    "DatasetProfile",
    "TemplateCompanyProfile",
    "CompanyProfile",
    "CompanyJob",
    "WORKFLOW_STAGE_PLAN",
    "workflow_stage_plan",
    "load_accountbooks",
    "dataset_from_company",
    "resolve_company_template",
    "load_template_companies",
    "load_company_profile",
    "load_company_jobs",
    "resolve_target_accountbook",
    "deep_merge",
    "DEFAULT_PIPELINE_PATHS",
    "load_pipeline_defaults",
    "build_job_settings",
    "resolve_project_path",
    "validate_accountbook_session",
]
