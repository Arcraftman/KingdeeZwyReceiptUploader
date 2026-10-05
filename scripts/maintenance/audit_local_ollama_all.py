"""Resumable local-only template comparison for every current OCR artifact."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path


def write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def excluded_bank_cases(root: Path) -> dict[str, str]:
    """Identify OCR left by bank receipts that business rules excluded."""
    report_path = root / "maps" / "bank" / "bank_map.report.json"
    if not report_path.is_file():
        return {}
    report = json.loads(report_path.read_text(encoding="utf-8"))
    excluded = {}
    for bank_key, bank in report.get("banks", {}).items():
        for row in bank.get("remarkExceptionStatements", []):
            if row.get("downstreamEligible") is False and row.get("index"):
                excluded[f"{bank_key}__{row['index']}"] = (
                    "remark_exception:" + str(row.get("matchedRemarkException") or row.get("remark") or "")
                )
        for row in bank.get("skippedInternalTransferStatements", []):
            if row.get("downstreamEligible") is False and row.get("index"):
                excluded[f"{bank_key}__{row['index']}"] = "internal_transfer_skipped"
    return excluded


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--generated-root", type=Path, required=True)
    parser.add_argument("--template-root", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--sources", default="sales,purchase,bank")
    args = parser.parse_args()
    root = args.generated_root.resolve()
    output = args.output_dir.resolve()
    selected_sources = [item.strip() for item in args.sources.split(",") if item.strip()]
    cases = []
    for source in selected_sources:
        for metadata in sorted((root / "ocr" / source).rglob("ocr.json")):
            cases.append((source, metadata))
    bank_exclusions = excluded_bank_cases(root)
    bank_reference_path = root / "ocr" / "bank" / "template_analysis.json"
    bank_reference = (json.loads(bank_reference_path.read_text(encoding="utf-8"))
                      if bank_reference_path.is_file() else {})
    started = time.time()
    last_summary = output / "summary.json"
    count = 0
    for source, metadata in cases:
        if args.limit and count >= args.limit:
            break
        count += 1
        relative = metadata.relative_to(root / "ocr" / source)
        case_name = "__".join(relative.parts[:-1])
        report_path = output / "cases" / source / f"{case_name}.json"
        if report_path.is_file():
            try:
                old = json.loads(report_path.read_text(encoding="utf-8"))
                accepted = (old.get("status") == "excluded_by_bank_rule" or
                            (old.get("matchesReference") is True and
                             (old.get("status") == "success" or
                              (not old.get("referenceTemplatePath") and old.get("status") == "blocked"))))
                if accepted and old.get("testMode") == "native_compact":
                    print(f"[{count}/{len(cases)}] reuse {source} {case_name}", flush=True)
                    continue
            except (OSError, ValueError):
                pass
        excluded_reason = bank_exclusions.get(case_name) if source == "bank" else None
        reference_entry = bank_reference.get(relative.parts[-2], {}) if source == "bank" else {}
        if excluded_reason and not reference_entry.get("templatePath"):
            write_json(report_path, {
                "source": source, "case": case_name,
                "testMode": "native_compact", "status": "excluded_by_bank_rule",
                "excludedReason": excluded_reason, "llmAttempted": False,
                "referenceTemplatePath": "", "matchesReference": None,
            })
            print(f"[{count}/{len(cases)}] excluded {source} {case_name}: {excluded_reason}", flush=True)
        else:
            command = [
            sys.executable, "-m", "scripts.maintenance.test_local_ollama_template",
            "--ocr-json", str(metadata),
            "--template-root", str(args.template_root.resolve()),
            "--reference-analysis", str(root / "ocr" / source / "template_analysis.json"),
            "--source-map", str(root / "maps" / source / f"{source}_map.json"),
            "--output", str(report_path),
            "--compact",
            ]
            print(f"[{count}/{len(cases)}] local qwen3 {source} {case_name}", flush=True)
            try:
                result = subprocess.run(command, capture_output=True, text=True,
                                        encoding="utf-8", errors="replace", timeout=960)
                if not report_path.is_file():
                    write_json(report_path, {"source": source, "case": case_name,
                                             "status": "process_error", "exitCode": result.returncode,
                                             "error": result.stderr[-1800:]})
            except subprocess.TimeoutExpired:
                write_json(report_path, {"source": source, "case": case_name,
                                         "status": "timeout", "error": "single request exceeded 960 seconds"})
        reports = []
        for path in (output / "cases").rglob("*.json"):
            try:
                reports.append(json.loads(path.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                continue
        reports = [row for row in reports if row.get("testMode") == "native_compact"]
        matched = sum(row.get("matchesReference") is True and
                      (row.get("status") == "success" or
                       (not row.get("referenceTemplatePath") and row.get("status") == "blocked"))
                      for row in reports)
        mismatched = sum(row.get("matchesReference") is False for row in reports)
        excluded = sum(row.get("status") == "excluded_by_bank_rule" for row in reports)
        needs_review = len(reports) - matched - mismatched - excluded
        summary = {
            "totalOcr": len(cases), "processed": len(reports),
            "matched": matched, "mismatched": mismatched,
            "excludedByBankRule": excluded, "needsReview": needs_review,
            "elapsedSeconds": round(time.time() - started, 1),
            "lastSource": source, "lastCase": case_name,
            "complete": len(reports) >= len(cases) and needs_review == 0,
        }
        write_json(last_summary, summary)
        print(json.dumps(summary, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
