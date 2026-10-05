from __future__ import annotations

import argparse
import json
import shutil
import sys
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path
from typing import Any
from KingdeeReceiptUploader.pipeline_state import exclusive_job_lock
from KingdeeReceiptUploader.upload_journal import exclusive_lock


from KingdeeReceiptUploader.project_runtime import project_root

from KingdeeReceiptUploader.configuration import (  # noqa: E402
    dataset_from_company,
    load_accountbooks,
    load_company_jobs,
    load_company_profile,
    normalize_month,
    resolve_target_accountbook,
    workspace_relative_path,
)

SOURCES = ("sales", "purchase", "bank", "misc")


def write_json(path: Path, value: object) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Clear local upload checkpoints for a company and month")
    parser.add_argument("company_config_name", help="Config filename under config/companies; .json is optional")
    parser.add_argument("month", help="Accounting month in YYYY-MM format")
    parser.add_argument("--source", choices=(*SOURCES, "all"), default="all", help="Clear only the selected source; defaults to all sources")
    return parser.parse_args(argv)


def read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SystemExit(f"Cannot read configuration: {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise SystemExit(f"Configuration must be a JSON object: {path}")
    return value


def clear_receipt_markers(receipt_root: Path, sources: tuple[str, ...]) -> tuple[set[str], int, int]:
    receipt_ids: set[str] = set()
    scanned = 0
    changed = 0
    for source in sources:
        for path in sorted((receipt_root / source).rglob("receipt_*/receipt.json")):
            payload = read_json(path)
            receipt_id = str(payload.get("receiptId", "")).strip()
            if receipt_id:
                receipt_ids.add(receipt_id)
            scanned += 1
            had_marker = payload.pop("uploaded", None) is not None
            had_upload = payload.pop("upload", None) is not None
            had_upload_result = payload.pop("uploadResult", None) is not None
            if had_marker or had_upload or had_upload_result:
                write_json(path, payload)
                changed += 1
    return receipt_ids, scanned, changed


def reset_audit(receipt_ids: set[str], audit_path: Path) -> tuple[Path | None, int]:
    if not audit_path.is_file():
        return None, 0
    timestamp = datetime.now().strftime("%Y%m%d%H%M%S%f")
    backup_path = audit_path.with_name(f"run.before-upload-reset.{timestamp}.jsonl")
    shutil.copy2(audit_path, backup_path)
    kept: list[str] = []
    removed = 0
    for line in audit_path.read_text(encoding="utf-8-sig").splitlines():
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            kept.append(line)
            continue
        if isinstance(item, dict) and str(item.get("receiptId", "")) in receipt_ids:
            removed += 1
        else:
            kept.append(line)
    temporary = audit_path.with_suffix(audit_path.suffix + ".tmp")
    content = "\n".join(kept)
    temporary.write_text(content + ("\n" if content else ""), encoding="utf-8")
    temporary.replace(audit_path)
    return backup_path, removed


def reset_workspace_uploads(workspace: Path, sources: tuple[str, ...], company_id: str) -> dict[str, Any]:
    """Reset a confirmed-deleted batch, retaining journals as recovery evidence."""
    receipt_root = workspace / "generated" / "receipts"
    journal_root = workspace / "processing" / "uploads"
    with ExitStack() as locks:
        for source in sorted(sources):
            locks.enter_context(exclusive_job_lock(workspace / "state" / source / "job.lock"))
        ids = set()
        for source in sources:
            for path in (receipt_root / source).rglob("receipt_*/receipt.json"):
                payload = read_json(path)
                if payload.get("receiptId"):
                    ids.add(str(payload["receiptId"]))
        journals = []
        # Lock all existing journal slots before reading or mutating any state.
        for path in sorted(set(journal_root.glob("*.lock")) | {
            p.with_suffix(".lock") for p in journal_root.glob("*.json")
        }):
            locks.enter_context(exclusive_lock(path))
        for path in sorted(journal_root.glob("*.json")):
            data = read_json(path)
            if data.get("receipt_id") not in ids:
                continue
            if f"/{company_id}/" not in str(data.get("tenant", "")):
                raise ValueError(f"Upload journal target mismatch: {path}")
            journals.append(path)
        backup = None
        if journals:
            backup = workspace / "processing" / "upload-reset-backups" / datetime.now().strftime("%Y%m%d-%H%M%S%f")
            backup.mkdir(parents=True)
            for path in journals:
                shutil.copy2(path, backup / path.name)
            for path in journals:
                path.unlink()
        _, scanned, changed = clear_receipt_markers(receipt_root, sources)
        audit_backup, removed = reset_audit(ids, workspace / "logs" / "run.jsonl")
        return {
            "scanned_receipts": scanned, "cleared_receipt_markers": changed,
            "removed_audit_records": removed,
            "audit_backup": str(audit_backup) if audit_backup else "",
            "cleared_upload_journals": len(journals),
            "upload_journal_backup": str(backup) if backup else "",
        }


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    selector = str(args.company_config_name).strip()
    if Path(selector).name != selector:
        raise SystemExit("Company config must be a filename without directories")
    config_name = selector[:-5] if selector.lower().endswith(".json") else selector
    config_path = project_root() / "config" / "companies" / f"{config_name}.json"
    try:
        company = load_company_profile(config_path)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    dataset_profile = dataset_from_company(company)
    dataset = dataset_profile.key
    try:
        month = normalize_month(args.month)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    try:
        project_path = project_root() / dataset_profile.data_root / month / "project.json"
        jobs = load_company_jobs(project_path, company)
        target_keys = {job.accountbook for job in jobs}
        if len(target_keys) != 1:
            raise ValueError(f"Multiple target accountbooks in the same month: {sorted(target_keys)}")
        accountbook = resolve_target_accountbook(
            jobs[0],
            load_accountbooks(project_root() / "runtime" / "registry" / "accountbooks.json"),
        )
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    login_account = accountbook.login_account or "default"
    workspace_root = project_root() / workspace_relative_path(login_account, accountbook.key, dataset, month)
    receipt_root = workspace_root / "generated" / "receipts"
    audit_path = workspace_root / "logs" / "run.jsonl"
    selected_sources = SOURCES if args.source == "all" else (args.source,)
    reset_result = reset_workspace_uploads(workspace_root, selected_sources, str(accountbook.company_id))

    print(json.dumps({
        "status": "ok",
        "company_key": company.key,
        "target_accountbook": accountbook.key,
        "target_company_name": accountbook.name,
        "source_company_key": dataset,
        "month": month,
        "source": args.source,
        "login_account": login_account,
        "workspace_root": str(workspace_root),
        "receipt_root": str(receipt_root),
        **reset_result,
        "message": f"{args.source} local upload state cleared; the next confirm uses the current remote voucher number.",
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
