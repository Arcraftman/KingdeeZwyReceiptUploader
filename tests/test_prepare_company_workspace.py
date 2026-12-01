from __future__ import annotations

import json
import sys
from pathlib import Path

from KingdeeReceiptUploader.commands import prepare_company_workspace


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def test_workspace_always_contains_all_builtin_sources(tmp_path: Path, monkeypatch) -> None:
    company_id = "123"
    company_name = "测试公司"
    company_key = "company_123"
    config_name = f"company_{company_id}_{company_name}.json"
    data_root = f"runtime/data/inbox/company_{company_id}_{company_name}"
    company_config = tmp_path / "config" / "companies" / config_name
    write_json(
        tmp_path / "runtime" / "registry" / "accountbooks.json",
        {
            "version": 2,
            "accountbooks": [
                {
                    "key": company_key,
                    "name": company_name,
                    "company_id": company_id,
                    "login_account": "account_1",
                    "session_file": "runtime/http_sessions/test.json",
                    "enabled": True,
                },
                {
                    "key": "company_456",
                    "name": "目标账套公司",
                    "company_id": "456",
                    "login_account": "account_2",
                    "session_file": "runtime/http_sessions/target.json",
                    "enabled": True,
                }
            ],
        },
    )
    write_json(
        tmp_path / "config" / "template_companies.json",
        {
            "version": 2,
            "template_companies": [
                {"key": "weiyu", "name": "基础模板", "directory": "weiyu", "enabled": True}
            ],
        },
    )
    write_json(tmp_path / "templates" / company_key / "index.json", {"version": 1, "templates": []})
    write_json(
        company_config,
        {
            "version": 3,
            "company_key": company_key,
            "company_id": company_id,
            "company_name": company_name,
            "template_company": company_key,
        },
    )
    september_project = tmp_path / data_root / "2026-09" / "project.json"
    write_json(
        september_project,
        {
            "version": 8,
            "month": "2026-09",
            "dataset": {
                "company_key": company_key,
                "company_id": company_id,
                "company_name": company_name,
            },
            "target": {
                "accountbook_key": company_key,
                "company_id": company_id,
                "company_name": company_name,
            },
            "input": {
                "usage_filename": "usage_confirmation.xlsx",
                "usage_column": "E",
            },
            "defaults": {
                "analysis_validation": "strict",
            },
            "sources": {
                "sales": {"enabled": True, "stage": "prepare"},
                "purchase": {"enabled": False, "stage": "ocr"},
                "bank": {
                    "enabled": False,
                    "stage": "ocr",
                    "banks": {}, "statement_columns": {},
                    "exceptions": [],
                },
                "misc": {"enabled": False, "stage": "ocr"},
            },
        },
    )

    monkeypatch.setattr(prepare_company_workspace, "project_root", lambda: tmp_path)
    monkeypatch.setattr(
        sys,
        "argv",
        ["prepare_company_workspace.py", "--config", str(company_config), "--month", "2026-09"],
    )
    assert prepare_company_workspace.main() == 0

    month_root = tmp_path / data_root / "2026-09"
    workspace_root = tmp_path / "runtime" / "workspaces" / "account_1" / company_key / "2026-09"
    for source in prepare_company_workspace.BUILT_IN_SOURCES:
        assert (month_root / "input" / source).is_dir()
        assert not (workspace_root / "generated" / "maps" / source).exists()
        assert (workspace_root / "generated" / "receipts" / source).is_dir()
        assert (workspace_root / "generated" / "ocr" / source).is_dir()
        assert (workspace_root / "state" / source).is_dir()
        assert (workspace_root / "logs" / source).is_dir()

    assert not (month_root / "input" / "bank" / "bank_split.json").exists()

    project = json.loads((month_root / "project.json").read_text(encoding="utf-8"))
    assert project["version"] == 8
    assert project["dataset"] == {
        "company_key": company_key,
        "company_id": company_id,
        "company_name": company_name,
    }
    assert project["target"]["accountbook_key"] == company_key
    assert set(project["sources"]) == set(prepare_company_workspace.BUILT_IN_SOURCES)
    assert project["sources"]["sales"]["enabled"] is True
    assert project["sources"]["sales"]["stage"] == "prepare"
    assert "execution_enabled_sources" not in project

    marker = month_root / "input" / "sales" / "existing.pdf"
    marker.write_bytes(b"existing user input")
    assert prepare_company_workspace.main() == 0
    assert marker.read_bytes() == b"existing user input"

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "prepare_company_workspace.py",
            "--config",
            str(company_config),
            "--month",
            "2026-10",
        ],
    )
    october_project = tmp_path / data_root / "2026-10" / "project.json"
    write_json(
        october_project,
        {
            "version": 8,
            "month": "2026-10",
            "dataset": {
                "company_key": company_key,
                "company_id": company_id,
                "company_name": company_name,
            },
            "target": {
                "accountbook_key": "company_456",
                "company_id": "456",
                "company_name": "目标账套公司",
            },
            "input": {
                "usage_filename": "usage_confirmation.xlsx",
                "usage_column": "E",
            },
            "defaults": {"analysis_validation": "strict", "upload_to_dataset_enabled": False},
            "sources": {
                "sales": {"enabled": False, "stage": "ocr"},
                "purchase": {"enabled": True, "stage": "prepare"},
                "bank": {
                    "enabled": False,
                    "stage": "ocr",
                    "banks": {}, "statement_columns": {},
                    "exceptions": [],
                },
                "misc": {"enabled": False, "stage": "ocr"},
            },
        },
    )
    assert prepare_company_workspace.main() == 0
    october = json.loads(october_project.read_text(encoding="utf-8"))
    assert october["sources"]["purchase"]["stage"] == "prepare"
    assert october["sources"]["purchase"]["enabled"] is True
    assert october["target"]["accountbook_key"] == "company_456"
    assert not (
        tmp_path / data_root / "2026-10" / "input" / "bank" / "bank_split.json"
    ).exists()
    assert "workspace_directory" not in october
    assert (
        tmp_path / "runtime" / "workspaces" / "account_2" / "company_456" / f"from_{company_key}" / "2026-10"
    ).is_dir()
    unchanged_company = json.loads(company_config.read_text(encoding="utf-8"))
    assert not {"month", "defaults", "sources"} & set(unchanged_company)

    invalid = json.loads(october_project.read_text(encoding="utf-8"))
    invalid["sources"]["sales"]["enabled"] = "false"
    write_json(october_project, invalid)
    assert prepare_company_workspace.main() == 2
