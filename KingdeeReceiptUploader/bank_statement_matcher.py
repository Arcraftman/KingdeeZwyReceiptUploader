"""Match per-bank statement rows to OCR'd receipt PDFs by configured index."""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import re
from typing import Any, Mapping

from openpyxl.utils.cell import column_index_from_string

from .xlsx_cache import load_read_only_workbook
from .bank.serial_matching import separate_same_serials as _separate_same_serials


def _statement_path(directory: Path, bank_key: str) -> Path:
    paths = [directory / f"{bank_key}{suffix}" for suffix in (".xlsx", ".xls")]
    existing = [p for p in paths if p.is_file()]
    if len(existing) > 1:
        raise BankStatementMatchError(f"银行流水同时存在xls和xlsx，须保留一个输入版本：{bank_key}")
    return existing[0] if existing else paths[0]


class BankStatementMatchError(RuntimeError):
    pass


from .bank.rules import employee_payment_kind, internal_transfer_account, is_person_name, remark_exception_match


def _statement_date(values: Any) -> str:
    dates = set()
    for value in values:
        if isinstance(value, (date, datetime)):
            dates.add(value.strftime("%Y-%m-%d"))
        elif isinstance(value, str) and re.fullmatch(r"20[0-9]{2}[-/.][0-9]{1,2}[-/.][0-9]{1,2}(?:[ T].*)?", value.strip()):
            parts = re.split(r"[-/. T]", value.strip())
            try:
                dates.add(date(*map(int, parts[:3])).isoformat())
            except ValueError:
                pass
    return next(iter(dates)) if len(dates) == 1 else ""


def _statement_receipt(statement: Mapping[str, Any], root: Path, bank_key: str) -> dict[str, Any]:
    directory = root / "statement_evidence" / bank_key / statement["index"]
    directory.mkdir(parents=True, exist_ok=True)
    text = "\n".join(["证据来源：银行原始流水Excel（无PDF）",
        f"记账日期：{statement.get('statementDate', '')}",
        f"交易对方：{statement['counterpartyName']}",
        f"摘要：{statement['remark']}",
        f"金额：{statement['transactionAmount']}",
        f"资金方向：{statement['flowDirection']}"])
    (directory / "ocr.txt").write_text(text, encoding="utf-8")
    (directory / "ocr.json").write_text(json.dumps({"engine": "bank-statement", "status": "success",
        "fields": {"allowedTemplateBlocks": ["银行"]}, "statement": statement["statement"]}, ensure_ascii=False), encoding="utf-8")
    return {"pdf": "", "evidenceSource": "bank_statement", "ocrText": str((directory / "ocr.txt").resolve()),
            "ocrMetadata": str((directory / "ocr.json").resolve())}


def _transfer_skip_reason(row: Mapping[str, Any], config_company: str) -> str:
    remark = str(row.get("remark") or "").strip()
    is_self = bool(config_company) and row.get("counterpartyName") == config_company
    if "内部转账" not in remark and not is_self:
        return ""
    if not internal_transfer_account(row):
        return "内部转账备注须包含内部转账及其后的唯一科目编码"
    try:
        credit = Decimal(str(row.get("bankCreditAmount") or 0))
    except InvalidOperation:
        return "内部转账必须银行贷方有有效金额"
    if not credit.is_finite() or credit <= 0 or row.get("flowDirection") != "inflow" or row.get("directionError"):
        return "内部转账必须银行贷方有金额且方向唯一为流入"
    return ""


def _person_name_marker(
    row: Mapping[str, Any], bank_account_number: str
) -> dict[str, Any]:
    marker = {
        key: value
        for key, value in row.items()
        if key not in {"supplierName", "customerName", "customName"}
    }
    marker.update(
        {
            "bankAccountNumber": bank_account_number,
            "counterpartyType": "person",
            "itemClass": "人员",
            "markerOnly": True,
            "downstreamEligible": False,
            "markerReason": "person_name",
        }
    )
    return marker


def _atomic_write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def _json_value(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return str(value)


def _index_text(value: Any) -> str:
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _matches_index(value: str, length: int, prefix: str) -> bool:
    return (
        len(value) == length
        and value.startswith(prefix)
        and re.fullmatch(r"[A-Za-z0-9]+", value) is not None
    )


def _parse_amount(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        amount = value
    elif isinstance(value, (int, float)):
        amount = Decimal(str(value))
    else:
        text = str(value).strip()
        if not text:
            return None
        compact_identifier = re.sub(r"\s+", "", text)
        if re.fullmatch(r"\d{15,}", compact_identifier):
            return None
        text = (
            text.replace(",", "")
            .replace("，", "")
            .replace("￥", "")
            .replace("¥", "")
            .replace("元", "")
            .strip()
        )
        negative = text.startswith("(") and text.endswith(")")
        if negative:
            text = text[1:-1].strip()
        try:
            amount = Decimal(text)
        except InvalidOperation:
            return None
        if negative:
            amount = -amount
    return amount if amount.is_finite() else None


def _amount_text(value: Decimal | None) -> str | None:
    if value is None:
        return None
    return format(value.quantize(Decimal("0.01")), "f")


def extract_invoice_like_numbers(value: object) -> list[str]:
    """Extract numeric references only when the whole inactive cell is numeric text."""
    text = str(value or "").strip()
    if not text:
        return []
    remainder = re.sub(r"\d{8,20}|[\s,，;；、]+", "", text)
    if remainder:
        return []
    seen: set[str] = set()
    result: list[str] = []
    for match in re.finditer(r"(?<!\d)\d{8,20}(?!\d)", text):
        number = match.group(0)
        if number not in seen:
            seen.add(number)
            result.append(number)
    return result


def _flow_fields(debit_raw: Any, credit_raw: Any) -> dict[str, Any]:
    bank_debit = _parse_amount(debit_raw)
    bank_credit = _parse_amount(credit_raw)
    debit_active = bank_debit is not None and bank_debit != 0
    credit_active = bank_credit is not None and bank_credit != 0
    if debit_active and not credit_active:
        direction = "outflow"
        our_debit = None
        our_credit = bank_debit
        direction_error = ""
    elif credit_active and not debit_active:
        direction = "inflow"
        our_debit = bank_credit
        our_credit = None
        direction_error = ""
    else:
        direction = "ambiguous"
        our_debit = None
        our_credit = None
        direction_error = "银行借方与贷方必须恰好一方包含非零金额"
    transaction_amount = our_debit if our_debit is not None else our_credit
    amount_source = (
        "bank_statement.ourDebitAmount"
        if our_debit is not None
        else "bank_statement.ourCreditAmount"
        if our_credit is not None
        else ""
    )
    return {
        "flowDirection": direction,
        "bankDebitRaw": _json_value(debit_raw),
        "bankDebitAmount": _amount_text(bank_debit),
        "bankCreditRaw": _json_value(credit_raw),
        "bankCreditAmount": _amount_text(bank_credit),
        "ourDebitAmount": _amount_text(our_debit),
        "ourCreditAmount": _amount_text(our_credit),
        "transactionAmount": _amount_text(transaction_amount),
        "statementAmount": _amount_text(transaction_amount),
        "amountSource": amount_source,
        "amountValidated": transaction_amount is not None and not direction_error,
        "directionError": direction_error,
        "invoiceNumbers": (
            extract_invoice_like_numbers(debit_raw) if direction == "inflow" else []
        ),
    }


def _required_columns(bank_key: str, bank_config: Mapping[str, Any]) -> tuple[str, str, str, str, str]:
    raw_columns = bank_config.get("statement_columns")
    if not isinstance(raw_columns, Mapping):
        raise BankStatementMatchError(
            f"project.json sources.bank.banks.{bank_key}.statement_columns 必须是对象"
        )
    labels = (
        "index_column",
        "bank_debit_column",
        "bank_credit_column",
        "counterparty_name_column",
        "remark_column",
    )
    values: list[str] = []
    for label in labels:
        value = str(raw_columns.get(label) or "").strip().upper()
        if not value:
            raise BankStatementMatchError(
                f"project.json sources.bank.banks.{bank_key}.statement_columns.{label} 尚未配置"
            )
        try:
            column_index_from_string(value)
        except ValueError as exc:
            raise BankStatementMatchError(
                f"{bank_key}.{label} 不是有效 Excel 列：{value}"
            ) from exc
        values.append(value)
    return values[0], values[1], values[2], values[3], values[4]


def _read_statement_rows(
    statement_path: Path,
    bank_key: str,
    bank_config: Mapping[str, Any],
    config_company: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, str]]:
    if not statement_path.is_file():
        raise BankStatementMatchError(f"配置中的银行流水 Excel 不存在：{statement_path}")
    index_column, debit_column, credit_column, counterparty_column, remark_column = _required_columns(bank_key, bank_config)
    index_col = column_index_from_string(index_column)
    debit_col = column_index_from_string(debit_column)
    credit_col = column_index_from_string(credit_column)
    counterparty_col = column_index_from_string(counterparty_column)
    remark_col = column_index_from_string(remark_column)
    max_col = max(index_col, debit_col, credit_col, counterparty_col, remark_col)
    split_config = bank_config.get("split")
    if not isinstance(split_config, Mapping):
        raise BankStatementMatchError(f"{bank_key}.split 必须是对象")
    configured_length = int(split_config["filename_index_length"])
    configured_prefix = str(split_config["filename_index_prefix"])
    rows: list[dict[str, Any]] = []
    ignored: list[dict[str, Any]] = []
    workbook = load_read_only_workbook(statement_path)
    try:
        for worksheet in workbook.worksheets:
            for row_number, values in enumerate(
                worksheet.iter_rows(min_col=1, max_col=max_col, values_only=True),
                start=1,
            ):
                raw_index = values[index_col - 1]
                index = _index_text(raw_index)
                if not index:
                    continue
                if not _matches_index(index, configured_length, configured_prefix):
                    ignored.append({
                        "sheet": worksheet.title,
                        "row": row_number,
                        "value": _json_value(raw_index),
                        "reason": "流水号不符合配置，跳过本次匹配；不能猜测或伪造流水号",
                        "bankDebitRaw": _json_value(values[debit_col - 1]),
                        "bankCreditRaw": _json_value(values[credit_col - 1]),
                    })
                    continue
                flow = _flow_fields(values[debit_col - 1], values[credit_col - 1])
                counterparty_name = str(values[counterparty_col - 1] or "").strip()
                remark = str(values[remark_col - 1] or "").strip()
                if flow["flowDirection"] == "outflow":
                    counterparty_type = "supplier"
                    item_class = "供应商"
                elif flow["flowDirection"] == "inflow":
                    counterparty_type = "customer"
                    item_class = "客户"
                else:
                    counterparty_type = ""
                    item_class = ""
                rows.append({
                    "index": index,
                    "configCompany": config_company,
                    "counterpartyName": counterparty_name,
                    "counterpartyType": counterparty_type,
                    "itemClass": item_class,
                    "counterpartyTypeHint": counterparty_type,
                    "itemClassHint": item_class,
                    "counterpartyRoleSource": "statement_direction_hint",
                    "remark": remark,
                    "statementDate": _statement_date(values),
                    **({"supplierName": counterparty_name} if counterparty_type == "supplier" else {}),
                    **({"customerName": counterparty_name, "customName": counterparty_name} if counterparty_type == "customer" else {}),
                    "statement": {
                        "xlsx": str(statement_path.resolve()),
                        "sheet": worksheet.title,
                        "row": row_number,
                        "indexColumn": index_column,
                        "bankDebitColumn": debit_column,
                        "bankCreditColumn": credit_column,
                        "counterpartyNameColumn": counterparty_column,
                        "remarkColumn": remark_column,
                    },
                    **flow,
                })
    finally:
        workbook.close()
    if not rows:
        raise BankStatementMatchError(
            f"{statement_path.name} 的 {index_column} 列没有符合 {configured_prefix} / {configured_length} 位规则的流水索引"
        )
    return rows, ignored, {
        "index_column": index_column,
        "bank_debit_column": debit_column,
        "bank_credit_column": credit_column,
        "counterparty_name_column": counterparty_column,
        "remark_column": remark_column,
    }


def _read_receipts(
    ocr_report: Mapping[str, Any],
    bank_key: str,
    bank_config: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    output_directory = Path(str(ocr_report.get("outputDirectory") or ""))
    artifacts = ocr_report.get("artifacts")
    if not output_directory.is_dir() or not isinstance(artifacts, list):
        raise BankStatementMatchError("银行 OCR 报告缺少有效 outputDirectory 或 artifacts")
    split_config = bank_config["split"]
    configured_length = int(split_config["filename_index_length"])
    configured_prefix = str(split_config["filename_index_prefix"])
    recognized: list[dict[str, Any]] = []
    bank_exceptions: list[dict[str, Any]] = []
    for artifact in artifacts:
        if not isinstance(artifact, Mapping) or str(artifact.get("bankKey")) != bank_key:
            continue
        source_pdf = Path(str(artifact.get("sourcePdf") or ""))
        artifact_relative = Path(str(artifact.get("artifactDirectory") or ""))
        index = source_pdf.stem
        index = re.sub(r"__part\d+_\d+$", "", index)
        record = {
            "index": index if _matches_index(index, configured_length, configured_prefix) else "",
            "receipt": {
                "pdf": str(source_pdf.resolve()),
                "ocrText": str((output_directory / artifact_relative / "ocr.txt").resolve()),
                "ocrMetadata": str(Path(str(artifact.get("metadata") or "")).resolve()),
            },
        }
        if record["index"]:
            recognized.append(record)
        else:
            bank_exceptions.append(record)
    return recognized, bank_exceptions


def collect_person_name_exclusions(
    bank_configs: Mapping[str, Mapping[str, Any]],
    input_directory: Path,
) -> dict[str, set[str]]:
    """Compatibility API: counterparties are no longer excluded by name."""
    return {key: set() for key in bank_configs}


def read_bank_statement_rows(
    bank_configs: Mapping[str, Mapping[str, Any]],
    input_directory: Path,
    config_company: str = "",
) -> dict[str, list[dict[str, Any]]]:
    """Read normalized statement rows once for pre-OCR exception filtering."""
    result: dict[str, list[dict[str, Any]]] = {}
    for bank_key, bank_config in sorted(bank_configs.items()):
        rows, _, _ = _read_statement_rows(
            _statement_path(input_directory, bank_key),
            bank_key,
            bank_config,
            config_company,
        )
        result[bank_key] = rows
    return result


def match_bank_statements(
    bank_configs: Mapping[str, Mapping[str, Any]],
    input_directory: Path,
    ocr_report: Mapping[str, Any],
    map_path: Path,
    report_path: Path,
    config_company: str = "",
    excluded_statement_indices: Mapping[str, set[str]] | None = None,
    allow_without_pdf: bool = False,
    remark_exception: list[str] | None = None,
) -> dict[str, Any]:
    if not isinstance(bank_configs, Mapping) or not bank_configs:
        raise BankStatementMatchError("project.json sources.bank.banks 必须至少配置一家银行")
    bank_map: dict[str, Any] = {
        "version": 1,
        "source": "project.json.sources.bank.banks",
        "configCompany": config_company,
        "banks": {},
    }
    bank_reports: dict[str, Any] = {}
    total_statement_rows = 0
    total_recognized_receipts = 0
    total_bank_exception_receipts = 0
    total_matches = 0
    total_unmatched_statements = 0
    total_unmatched_receipts = 0
    total_skipped_person_names = 0
    total_direction_errors = 0
    total_duplicates = 0
    total_exception_filtered = 0
    total_skipped_transfers = 0
    normalized_exception_exclusions = {
        str(bank_key): {str(index) for index in indexes}
        for bank_key, indexes in (excluded_statement_indices or {}).items()
    }

    for bank_key, bank_config in sorted(bank_configs.items()):
        bank_account_number = str(bank_config.get("bank_account_number") or "").strip()
        if not re.fullmatch(r"[0-9]+", bank_account_number):
            raise BankStatementMatchError(
                f"project.json sources.bank.banks.{bank_key}.bank_account_number 尚未正确配置"
            )
        statement_path = _statement_path(input_directory, bank_key)
        all_statement_rows, ignored_rows, normalized_columns = _read_statement_rows(
            statement_path, bank_key, bank_config, config_company
        )
        exception_indexes = normalized_exception_exclusions.get(bank_key, set())
        exception_filtered_statements = [
            row for row in all_statement_rows if str(row.get("index")) in exception_indexes
        ]
        skipped_person_name_statements = []
        statement_rows = [
            row
            for row in all_statement_rows
            if str(row.get("index")) not in exception_indexes
        ]
        receipts, bank_exception_receipts = _read_receipts(
            ocr_report, bank_key, bank_config
        )
        skipped_remarks = [
            {**row, "matchedRemarkException": keyword, "downstreamEligible": False}
            for row in statement_rows
            if (keyword := remark_exception_match(row.get("remark"), remark_exception or []))
        ]
        remark_indexes = {row["index"] for row in skipped_remarks}
        statement_rows = [row for row in statement_rows if row["index"] not in remark_indexes]
        remark_receipts = [row for row in receipts if row["index"] in remark_indexes]
        receipts = [row for row in receipts if row["index"] not in remark_indexes]
        skipped_transfers = [
            {**row, "skipReason": reason, "downstreamEligible": False}
            for row in statement_rows
            if (reason := _transfer_skip_reason(row, config_company))
        ]
        skipped_indexes = {row["index"] for row in skipped_transfers}
        same_serial_exclusions = [
            {**row, "skipReason": "同流水号包含已排除的内部转账，本次一起跳过；保留原流水待单独核对", "downstreamEligible": False}
            for row in statement_rows
            if row["index"] in skipped_indexes and not _transfer_skip_reason(row, config_company)
        ]
        statement_rows = [row for row in statement_rows if row["index"] not in skipped_indexes]
        skipped_receipts = [row for row in receipts if row["index"] in skipped_indexes]
        receipts = [row for row in receipts if row["index"] not in skipped_indexes]
        statements_by_index: dict[str, list[dict[str, Any]]] = defaultdict(list)
        receipts_by_index: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in statement_rows:
            statements_by_index[row["index"]].append(row)
        for receipt in receipts:
            receipts_by_index[receipt["index"]].append(receipt)

        matches: dict[str, Any] = {}
        unmatched_statements: list[dict[str, Any]] = []
        unmatched_receipt_rows: list[dict[str, Any]] = list(bank_exception_receipts)
        duplicates: list[dict[str, Any]] = []
        direction_errors: list[dict[str, Any]] = []
        statements_by_index, receipts_by_index = _separate_same_serials(statements_by_index, receipts_by_index)
        for index in sorted(set(statements_by_index) | set(receipts_by_index)):
            statement_candidates = statements_by_index.get(index, [])
            receipt_candidates = receipts_by_index.get(index, [])
            if len(statement_candidates) > 1 or len(receipt_candidates) > 1:
                duplicates.append({
                    "index": index,
                    "statementRows": [item["statement"] for item in statement_candidates],
                    "receipts": [item["receipt"] for item in receipt_candidates],
                })
                continue
            if not statement_candidates:
                unmatched_receipt_rows.extend(receipt_candidates)
                continue
            if not receipt_candidates and not allow_without_pdf:
                unmatched_statements.extend([
                    {
                        **item,
                        "bankAccountNumber": bank_account_number,
                        "markerOnly": True,
                        "downstreamEligible": False,
                    }
                    for item in statement_candidates
                ])
                continue
            statement = statement_candidates[0]
            if statement["directionError"]:
                direction_errors.append({
                    "index": index,
                    "error": statement["directionError"],
                    "statement": statement["statement"],
                    "downstreamEligible": False,
                })
                continue
            entry = {
                "index": index,
                "flowDirection": statement["flowDirection"],
                "transactionSerial": statement.get("transactionSerial", index),
                "configCompany": config_company,
                "bankAccountNumber": bank_account_number,
                "counterpartyName": statement["counterpartyName"],
                "counterpartyType": statement["counterpartyType"],
                "itemClass": statement["itemClass"],
                "counterpartyTypeHint": statement["counterpartyTypeHint"],
                "itemClassHint": statement["itemClassHint"],
                "counterpartyRoleSource": statement["counterpartyRoleSource"],
                "remark": statement["remark"],
                **({"supplierName": statement["supplierName"]} if statement.get("supplierName") else {}),
                **({"customerName": statement["customerName"], "customName": statement["customName"]} if statement.get("customerName") else {}),
                "bankDebitRaw": statement["bankDebitRaw"],
                "bankDebitAmount": statement["bankDebitAmount"],
                "bankCreditRaw": statement["bankCreditRaw"],
                "bankCreditAmount": statement["bankCreditAmount"],
                "ourDebitAmount": statement["ourDebitAmount"],
                "ourCreditAmount": statement["ourCreditAmount"],
                "transactionAmount": statement["transactionAmount"],
                "statementAmount": statement["statementAmount"],
                "amountSource": statement["amountSource"],
                "amountValidated": statement["amountValidated"],
                "invoiceNumbers": statement["invoiceNumbers"],
                "statement": statement["statement"],
                "receipt": receipt_candidates[0]["receipt"] if receipt_candidates else _statement_receipt(statement, map_path.parent, bank_key),
                "statementDate": statement.get("statementDate", ""),
            }
            matches[index] = entry

        bank_map["banks"][bank_key] = {
            "bankAccountNumber": bank_account_number,
            "statementFile": str(statement_path.resolve()),
            "statementColumns": normalized_columns,
            "entries": matches,
        }
        bank_summary = {
            "remarkExceptionCount": len(skipped_remarks),
            "withoutPdfCount": sum(not entry["receipt"].get("pdf") for entry in matches.values()),
            "skippedInternalTransferCount": len(skipped_transfers),
            "statementRowCount": len(all_statement_rows),
            "eligibleStatementRowCount": len(statement_rows),
            "exceptionFilteredStatementCount": len(exception_filtered_statements),
            "skippedPersonNameCount": len(skipped_person_name_statements),
            "recognizedReceiptCount": len(receipts) + len(skipped_receipts) + len(remark_receipts),
            "bankExceptionReceiptCount": len(bank_exception_receipts),
            "matchedCount": len(matches),
            "unmatchedStatementCount": len(unmatched_statements),
            "unmatchedReceiptCount": len(unmatched_receipt_rows),
            "duplicateIndexCount": len(duplicates),
            "directionErrorCount": len(direction_errors),
            "ignoredIndexValueCount": len(ignored_rows),
        }
        bank_reports[bank_key] = {
            "remarkExceptionStatements": skipped_remarks,
            "remarkExceptionReceipts": remark_receipts,
            "skippedInternalTransferStatements": skipped_transfers,
            "sameSerialExclusions": same_serial_exclusions,
            "skippedInternalTransferReceipts": skipped_receipts,
            "bankAccountNumber": bank_account_number,
            "statementFile": str(statement_path.resolve()),
            "statementColumns": normalized_columns,
            "summary": bank_summary,
            "unmatchedStatements": unmatched_statements,
            "skippedPersonNameStatements": skipped_person_name_statements,
            "exceptionFilteredStatements": exception_filtered_statements,
            "unmatchedReceipts": unmatched_receipt_rows,
            "duplicateIndexes": duplicates,
            "directionErrors": direction_errors,
            "ignoredIndexValues": ignored_rows,
        }
        total_statement_rows += len(all_statement_rows)
        total_recognized_receipts += len(receipts) + len(skipped_receipts) + len(remark_receipts)
        total_bank_exception_receipts += len(bank_exception_receipts)
        total_matches += len(matches)
        total_unmatched_statements += len(unmatched_statements)
        total_unmatched_receipts += len(unmatched_receipt_rows)
        total_skipped_person_names += len(skipped_person_name_statements)
        total_direction_errors += len(direction_errors)
        total_duplicates += len(duplicates)
        total_exception_filtered += len(exception_filtered_statements)
        total_skipped_transfers += len(skipped_transfers)

    summary = {
        "remarkExceptionCount": sum(bank["summary"]["remarkExceptionCount"] for bank in bank_reports.values()),
        "withoutPdfCount": sum(bank["summary"]["withoutPdfCount"] for bank in bank_reports.values()),
        "skippedInternalTransferCount": total_skipped_transfers,
        "bankCount": len(bank_reports),
        "statementRowCount": total_statement_rows,
        "recognizedReceiptCount": total_recognized_receipts,
        "bankExceptionReceiptCount": total_bank_exception_receipts,
        "matchedCount": total_matches,
        "unmatchedStatementCount": total_unmatched_statements,
        "unmatchedReceiptCount": total_unmatched_receipts,
        "skippedPersonNameCount": total_skipped_person_names,
        "duplicateIndexCount": total_duplicates,
        "directionErrorCount": total_direction_errors,
        "exceptionFilteredStatementCount": total_exception_filtered,
    }
    if total_duplicates or total_direction_errors:
        status = "partial"
    elif total_unmatched_statements or total_unmatched_receipts:
        status = "ok_with_unmatched"
    else:
        status = "ok"
    report = {
        "version": 1,
        "status": status,
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "configSource": "project.json.sources.bank.banks",
        "configCompany": config_company,
        "mapFile": str(map_path.resolve()),
        "banks": bank_reports,
        "summary": summary,
    }
    _atomic_write_json(map_path, bank_map)
    _atomic_write_json(report_path, report)
    return report
