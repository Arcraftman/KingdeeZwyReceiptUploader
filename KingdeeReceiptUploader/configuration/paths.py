"""Validated company-workspace paths."""
from __future__ import annotations

from pathlib import Path

from .errors import CompanyRegistryError


def workspace_relative_path(login_account: str, accountbook_key: str, source_company_key: str, month: str) -> Path:
    parts = tuple(str(value or "").strip() for value in (login_account, accountbook_key, source_company_key, month))
    if any(not part or Path(part).name != part or part in {".", ".."} for part in parts):
        raise CompanyRegistryError(f"工作区标识不能包含路径字符：{parts}")
    login, accountbook, source_company, period = parts
    root = Path("runtime") / "workspaces" / login / accountbook
    if source_company != accountbook:
        root /= f"from_{source_company}"
    return root / period


def resolve_project_path(project_root: Path, value: str) -> Path:
    candidate = Path(value)
    return candidate.resolve() if candidate.is_absolute() else (project_root / candidate).resolve()
