"""Bank LLM inputs and final receipt generation after approved existing analysis."""
from __future__ import annotations

import json
from pathlib import Path
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Mapping

from .ocr.models import OcrArtifact
from .ocr.rendering import bank_amount_snapshot


class BankFinalReceiptError(RuntimeError):
    pass


MAX_EXPLANATION_LENGTH = 255


def _bounded_explanation(value: Any, required_suffix: str = "") -> str:
    text = str(value or "").strip()
    if len(text) <= MAX_EXPLANATION_LENGTH:
        return text
    suffix = required_suffix if required_suffix and text.endswith(required_suffix) else ""
    if not suffix:
        return text[:MAX_EXPLANATION_LENGTH].rstrip()
    body = text[: -len(suffix)].rstrip()
    body_limit = MAX_EXPLANATION_LENGTH - len(suffix)
    return body[:body_limit].rstrip() + suffix


def record_key(bank_key: str, index: str) -> str:
    return f"{bank_key}__{index}"


def load_bank_records(map_path: Path, report_path: Path) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    try:
        bank_map = json.loads(map_path.read_text(encoding="utf-8-sig"))
        bank_report = json.loads(report_path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise BankFinalReceiptError(f"银行 map/report 无法读取：{exc}") from exc
    matched: dict[str, dict[str, Any]] = {}
    unmatched: dict[str, dict[str, Any]] = {}
    for bank_key, bank in (bank_map.get("banks") or {}).items():
        for index, entry in (bank.get("entries") or {}).items():
            key = record_key(str(bank_key), str(index))
            matched[key] = {"key": key, "bankKey": str(bank_key), "index": str(index), **dict(entry)}
    for bank_key, bank in (bank_report.get("banks") or {}).items():
        for entry in bank.get("unmatchedStatements", []) or []:
            index = str(entry.get("index") or "")
            if not index:
                continue
            key = record_key(str(bank_key), index)
            unmatched[key] = {"key": key, "bankKey": str(bank_key), "index": index, **dict(entry)}
    return matched, unmatched


def source_values(record: Mapping[str, Any]) -> dict[str, Any]:
    amount = record.get("transactionAmount")
    amount_source = str(record.get("amountSource") or "").strip()
    if amount in (None, "") or not amount_source or record.get("amountValidated") is not True:
        raise BankFinalReceiptError(
            "银行记录缺少已验证 transactionAmount："
            f"{record.get('bankKey')} / {record.get('index')}"
        )
    try:
        normalized_amount = Decimal(str(amount)).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise BankFinalReceiptError(
            "银行 transactionAmount 不是有效金额："
            f"{record.get('bankKey')} / {record.get('index')} / {amount}"
        ) from exc
    if not normalized_amount.is_finite() or normalized_amount <= 0:
        raise BankFinalReceiptError(
            "银行 transactionAmount 必须大于零："
            f"{record.get('bankKey')} / {record.get('index')} / {amount}"
        )
    amount = format(normalized_amount, "f")
    statement_amount = record.get("statementAmount")
    try:
        statement = Decimal(str(statement_amount)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise BankFinalReceiptError("银行记录缺少有效 statementAmount") from exc
    if not statement.is_finite() or statement != normalized_amount:
        raise BankFinalReceiptError("银行 transactionAmount 与 statementAmount 不一致")
    splits: dict[str, str | None] = {}
    for company_field, employee_field in (
        ("companyHousingFund", "employeeHousingFund"),
        ("companySocialSecurity", "employeeSocialSecurity"),
    ):
        raw = [record.get(company_field), record.get(employee_field)]
        if all(value in (None, "") for value in raw):
            # The historical 50/50 policy belongs to this company only.
            if company_field == "companyHousingFund" and record.get("configCompany") == "上海微誉信息技术有限公司":
                company_part = (normalized_amount / 2).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                raw = [company_part, normalized_amount - company_part]
            else:
                splits.update({company_field: None, employee_field: None})
                continue
        try:
            parts = [Decimal(str(value)) for value in raw]
            valid = all(value.is_finite() and value >= 0 and value == value.quantize(Decimal("0.01")) for value in parts)
        except (InvalidOperation, TypeError, ValueError):
            valid = False
        if not valid or sum(parts) != normalized_amount:
            raise BankFinalReceiptError(f"{company_field}/{employee_field} 必须提供非负分项金额且合计等于流水金额")
        splits.update({company_field: format(parts[0], ".2f"), employee_field: format(parts[1], ".2f")})
    values = {
        "amount": amount,
        "totalAmount": amount,
        "transactionAmount": amount,
        "statementAmount": amount,
        "amountSource": amount_source,
        "amountValidated": True,
        "configCompany": record.get("configCompany"),
        "bankKey": record.get("bankKey"),
        "bankAccountNumber": record.get("bankAccountNumber"),
        "statementIndex": record.get("index"),
        "flowDirection": record.get("flowDirection"),
        "remark": record.get("remark"),
        "bankDebitAmount": record.get("bankDebitAmount"),
        "bankCreditAmount": record.get("bankCreditAmount"),
        "ourDebitAmount": record.get("ourDebitAmount"),
        "ourCreditAmount": record.get("ourCreditAmount"),
        "invoiceNumbers": list(record.get("invoiceNumbers") or []),
        **splits,
        "counterpartyName": record.get("counterpartyName"),
        "counterpartyType": record.get("counterpartyType"),
        "itemClass": record.get("itemClass"),
        "supplierName": record.get("supplierName"),
        "customerName": record.get("customerName"),
        "customName": record.get("customName"),
    }
    receipt = record.get("receipt")
    if not str(values.get("counterpartyName") or "").strip() and isinstance(receipt, Mapping):
        text_path = Path(str(receipt.get("ocrText") or ""))
        try:
            text = text_path.read_text(encoding="utf-8")
        except OSError:
            text = ""
        for pattern in (
            r"(?:对方户名|对方名称|收款人户名|付款人户名|收款人名称|付款人名称)\s*[:：]?\s*([^\r\n]+)",
            r"(?:收款人|付款人)\s*[:：]?\s*([^\r\n]+)",
        ):
            match = re.search(pattern, text)
            if match:
                values["counterpartyName"] = match.group(1).strip()
                break
    return values


def build_bank_ocr_artifacts(records: Mapping[str, Mapping[str, Any]]) -> list[OcrArtifact]:
    artifacts: list[OcrArtifact] = []
    for key, record in sorted(records.items()):
        receipt = record.get("receipt")
        if not isinstance(receipt, Mapping):
            raise BankFinalReceiptError(f"已匹配银行记录缺少 receipt：{key}")
        pdf_path = Path(str(receipt.get("pdf") or ""))
        text_path = Path(str(receipt.get("ocrText") or ""))
        metadata_path = Path(str(receipt.get("ocrMetadata") or ""))
        if (receipt.get("pdf") and not pdf_path.is_file()) or not text_path.is_file() or not metadata_path.is_file():
            raise BankFinalReceiptError(f"银行 OCR 产物不完整：{key}")
        text = text_path.read_text(encoding="utf-8")
        metadata = json.loads(metadata_path.read_text(encoding="utf-8-sig"))
        artifacts.append(OcrArtifact(
            invoice_code=key,
            source_pdf=pdf_path.resolve() if receipt.get("pdf") else text_path.resolve(),
            source_folder="bank",
            source_side="bank",
            output_dir=metadata_path.parent.resolve(),
            text_path=text_path.resolve(),
            metadata_path=metadata_path.resolve(),
            text=text,
            engine=str(metadata.get("engine") or "bank-ocr"),
            status=str(metadata.get("status") or "success"),
        ))
    return artifacts


def _date_from_analysis(analysis: Mapping[str, Any]) -> str:
    deterministic_date = str(analysis.get("bankTransactionDate") or "").strip()
    if re.fullmatch(r"20\d{2}-\d{2}-\d{2}", deterministic_date):
        return deterministic_date
    fields = analysis.get("extractedFields")
    if not isinstance(fields, Mapping):
        fields = analysis.get("ocrFields") if isinstance(analysis.get("ocrFields"), Mapping) else {}
    for key in ("transactionDate", "date", "issueDate"):
        value = str(fields.get(key) or "").strip()
        match = re.search(r"(20\d{2})[-年/.](\d{1,2})[-月/.](\d{1,2})", value)
        if match:
            return f"{match.group(1)}-{int(match.group(2)):02d}-{int(match.group(3)):02d}"
    return ""


def _entries_from_analysis(analysis: Mapping[str, Any], amount: Any) -> list[dict[str, Any]]:
    raw_entries = analysis.get("filledEntries")
    entries: list[dict[str, Any]] = []
    if isinstance(raw_entries, list):
        for line_no, raw in enumerate(raw_entries, 1):
            if not isinstance(raw, Mapping):
                continue
            entry = dict(raw)
            entry["lineNo"] = line_no
            entry.setdefault("amount", amount)
            entry.setdefault("amountFor", entry.get("amount"))
            entry.setdefault("cur", "RMB")
            entry.setdefault("rate", "1")
            entry.setdefault("explanation", str(analysis.get("explanation") or ""))
            transaction_date = str(analysis.get("bankTransactionDate") or "").strip()
            required_suffix = (
                f" {transaction_date}"
                if transaction_date and "银行存款" in str(entry.get("accountName") or "")
                else ""
            )
            entry["explanation"] = _bounded_explanation(
                entry.get("explanation"), required_suffix
            )
            auxiliary = entry.pop("auxiliary", None)
            if isinstance(auxiliary, Mapping) and auxiliary.get("id") not in (None, ""):
                prefix = {1: "customer", 5: "supplier", 3: "emp", 4: "project", 2: "inventory", 6: "dept"}.get(int(auxiliary.get("itemClassId") or 0))
                if prefix:
                    entry[f"{prefix}Id"] = str(auxiliary["id"])
                    entry[f"{prefix}Number"] = str(auxiliary.get("number") or "")
                    entry[f"{prefix}Name"] = str(auxiliary.get("name") or "")
            entries.append(entry)
    if entries:
        return entries
    return [
        {"lineNo": 1, "accountId": "", "accountNumber": "", "accountName": "", "dc": 1, "amount": amount, "amountFor": amount, "explanation": "", "cur": "RMB", "rate": "1"},
        {"lineNo": 2, "accountId": "", "accountNumber": "", "accountName": "", "dc": -1, "amount": amount, "amountFor": amount, "explanation": "", "cur": "RMB", "rate": "1"},
    ]


def validate_bank_analysis_rules(
    record: Mapping[str, Any], analysis: Mapping[str, Any], account_catalog=None, *, template_root: Path | None = None
) -> None:
    normalized = source_values(record)
    from .bank_statement_matcher import employee_payment_kind
    employee_kind = employee_payment_kind(record)
    from .bank.rules import is_personal_reimbursement, personal_reimbursement_summary, resolve_employee_payable
    personal_account = ""
    if is_personal_reimbursement(record):
        evidence = analysis.get("employeeAccountEvidence") or {}
        try:
            expected = resolve_employee_payable(record, account_catalog if account_catalog is not None else [{
                "number": evidence.get("accountNumber"), "id": evidence.get("accountId"), "name": evidence.get("accountName")
            }])
        except (ValueError, AttributeError) as exc:
            raise BankFinalReceiptError("人员实时科目证据缺失或失效，请重新分析") from exc
        if expected != evidence:
            raise BankFinalReceiptError("人员科目已变化，请重新分析")
        personal_account = expected["accountNumber"]
        entries = analysis.get("filledEntries") or []
        if any(str(e.get("accountId")) != expected["accountId"] for e in entries if e.get("accountNumber") == personal_account):
            raise BankFinalReceiptError("人员科目ID与实时科目证据不符")
    from .bank.rules import is_supplier_refund
    if is_supplier_refund(record) or analysis.get("selectionMode") == "supplier_refund_remark":
        entries = analysis.get("filledEntries", [])
        if (not is_supplier_refund(record) or record.get("flowDirection") != "inflow"
                or analysis.get("selectionMode") != "supplier_refund_remark"
                or str(analysis.get("remark") or "").strip() != str(record.get("remark") or "").strip()):
            raise BankFinalReceiptError("退款备注或方向已变化，请重新分析")
        if (not isinstance(entries, list) or len(entries) != 2 or any(not isinstance(e, Mapping) for e in entries)
                or not any(e.get("dc") == -1 and str(e.get("accountNumber")) == "220201" for e in entries)):
            raise BankFinalReceiptError("退款必须贷记220201应付账款")
    from .bank.rules import is_bank_fee
    if is_bank_fee(record) or analysis.get("selectionMode") == "bank_fee_remark":
        if (not is_bank_fee(record) or record.get("flowDirection") != "outflow"
                or analysis.get("selectionMode") != "bank_fee_remark"
                or str(analysis.get("remark") or "").strip() != str(record.get("remark") or "").strip()):
            raise BankFinalReceiptError("手续费备注或方向已变化，请重新分析")
        entries = analysis.get("filledEntries", [])
        fee_account = "220201"
        if template_root is not None:
            try:
                template_file = (template_root / str(analysis.get("templatePath") or "")).resolve()
                template_file.relative_to(template_root.resolve())
                template = json.loads(template_file.read_text(encoding="utf-8-sig"))
                template_entries = template["entries"]
                fee_account = str(template_entries[0]["accountSelector"]["number"])
                if (template.get("businessType") != "银行手续费" or len(template_entries) != 2
                        or template_entries[0]["dc"] != 1 or template_entries[1]["dc"] != -1
                        or not fee_account.isdigit()):
                    raise ValueError("手续费模板分录结构无效")
            except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
                raise BankFinalReceiptError(f"无法核对当前公司手续费模板：{exc}") from exc
        if (not isinstance(entries, list) or len(entries) != 2
                or any(not isinstance(e, Mapping) for e in entries)
                or [(str(e.get("accountNumber")), e.get("dc")) for e in entries]
                != [(fee_account, 1), (str(record.get("bankAccountNumber")), -1)]):
            raise BankFinalReceiptError(f"手续费必须借记当前模板科目{fee_account}、贷记当前银行科目")
    if employee_kind or analysis.get("employeePaymentKind"):
        evidence = {key: record.get(key) for key in ("counterpartyName", "remark", "flowDirection")}
        if (analysis.get("employeePaymentKind") != employee_kind
                or analysis.get("employeePaymentEvidence") != evidence
                or analysis.get("selectionMode") != "employee_remark"):
            raise BankFinalReceiptError("员工付款规则或备注已变化，请重新分析")
        expected_debit = "221101" if employee_kind == "salary" else "560106"
        entries = analysis.get("filledEntries", [])
        if not isinstance(entries, list) or any(not isinstance(entry, Mapping) for entry in entries):
            raise BankFinalReceiptError("员工付款分录无效")
        debits = [entry for entry in entries if entry.get("dc") == 1]
        if personal_account:
            expected_shape = [("560203",1),(personal_account,-1),(personal_account,1),(str(record.get("bankAccountNumber")),-1)]
            if [(str(e.get("accountNumber")),e.get("dc")) for e in entries] != expected_shape:
                raise BankFinalReceiptError("本公司报销必须使用费用及人员独立科目的四条分录")
            if any(e.get("auxiliaryExpected") or any(key.endswith("Id") and key != "accountId" for key in e) for e in entries):
                raise BankFinalReceiptError("本公司报销人员使用独立科目，不使用itemClass辅助核算")
            body = personal_reimbursement_summary(record)
            for index, entry in enumerate(entries):
                expected = body + (" " + str(analysis.get("bankTransactionDate")) if index == 3 else "")
                if entry.get("explanation") != expected:
                    raise BankFinalReceiptError("报销摘要必须以人员姓名开头并保留备注用途")
        elif len(entries) != 2 or len(debits) != 1 or str(debits[0].get("accountNumber")) != expected_debit:
            raise BankFinalReceiptError("员工付款借方必须为工资或固定差旅费科目")
    if analysis.get("selectionMode") == "statement_remark_exact":
        raise BankFinalReceiptError("旧备注强制模板分析已失效，请重新执行银行 llm 阶段")
    if analysis.get("bankSourceAmounts") != bank_amount_snapshot(normalized):
        raise BankFinalReceiptError("银行分析金额依据已变化或缺失，请重新执行 llm 阶段")
    transaction_amount = Decimal(str(normalized["transactionAmount"]))
    extracted = analysis.get("extractedFields")
    if not isinstance(extracted, Mapping):
        raise BankFinalReceiptError(
            f"银行分析缺少 extractedFields：{record.get('bankKey')} / {record.get('index')}"
        )
    if extracted.get("amountValidated") is not True:
        raise BankFinalReceiptError(
            f"银行分析金额尚未通过校验：{record.get('bankKey')} / {record.get('index')}"
        )
    if str(extracted.get("amountSource") or "") != str(normalized["amountSource"]):
        raise BankFinalReceiptError(
            f"银行分析金额来源不一致：{record.get('bankKey')} / {record.get('index')}"
        )
    try:
        analyzed_amount = Decimal(str(extracted.get("transactionAmount"))).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise BankFinalReceiptError(
            f"银行分析缺少 transactionAmount：{record.get('bankKey')} / {record.get('index')}"
        ) from exc
    if analyzed_amount != transaction_amount:
        raise BankFinalReceiptError(
            f"银行分析金额与流水不一致：{record.get('bankKey')} / {record.get('index')}，"
            f"流水={transaction_amount}，分析={analyzed_amount}"
        )
    required_number = str(record.get("bankAccountNumber") or "").strip()
    if not re.fullmatch(r"[0-9]+", required_number):
        raise BankFinalReceiptError(
            f"银行记录缺少固定银行存款科目号：{record.get('bankKey')} / {record.get('index')}"
        )
    entries = analysis.get("filledEntries")
    if not isinstance(entries, list):
        raise BankFinalReceiptError(
            f"银行分析缺少 filledEntries：{record.get('bankKey')} / {record.get('index')}"
        )
    from .bank.rules import internal_transfer_account
    transfer_account = internal_transfer_account(record)
    if transfer_account or analysis.get("selectionMode") == "internal_transfer_remark":
        try:
            credit = Decimal(str(record.get("bankCreditAmount") or 0))
            valid_credit = credit.is_finite() and credit > 0 and credit == transaction_amount
        except (InvalidOperation, ValueError, TypeError):
            valid_credit = False
        if (not transfer_account or transfer_account == required_number or not valid_credit
                or record.get("flowDirection") != "inflow"
                or analysis.get("selectionMode") != "internal_transfer_remark"
                or str(analysis.get("remark") or "").strip() != str(record.get("remark") or "").strip()):
            raise BankFinalReceiptError("内部转账备注、科目或收款方向已变化，请重新分析")
        if (len(entries) != 2 or any(not isinstance(e, Mapping) for e in entries)
                or [(str(e.get("accountNumber")), e.get("dc")) for e in entries] != [(required_number,1),(transfer_account,-1)]):
            raise BankFinalReceiptError("内部转账分录必须借当前银行科目、贷备注指定科目")
    bank_entries = [
        entry
        for entry in entries
        if isinstance(entry, Mapping)
        and "银行存款" in str(entry.get("accountName") or "")
        and (not transfer_account or str(entry.get("accountNumber")) == required_number)
    ]
    if len(bank_entries) != 1:
        raise BankFinalReceiptError(
            f"银行分析必须恰好包含一条银行存款分录：{record.get('bankKey')} / {record.get('index')}，实际={len(bank_entries)}"
        )
    debit_total = sum(
        Decimal(str(entry.get("amount") or 0))
        for entry in entries
        if isinstance(entry, Mapping) and int(entry.get("dc") or 0) == 1
    )
    credit_total = sum(
        Decimal(str(entry.get("amount") or 0))
        for entry in entries
        if isinstance(entry, Mapping) and int(entry.get("dc") or 0) == -1
    )
    interest_template = str(analysis.get("templatePath") or "").endswith("银行_银行回单_银行结算_银行结息_人民币_template.json")
    if interest_template:
        expected_entries = [(required_number, 1, transaction_amount),
                            ("560302", 1, -transaction_amount)]
        actual_entries = [
            (str(entry.get("accountNumber") or ""), int(entry.get("dc") or 0), Decimal(str(entry.get("amount") or 0)))
            for entry in entries if isinstance(entry, Mapping)
        ]
        if (record.get("flowDirection") != "inflow" or len(entries) != 2
                or actual_entries != expected_entries):
            raise BankFinalReceiptError("银行结息必须借记当前银行科目正数、借记560302财务费用红字负数")
    expected_total = Decimal("0") if interest_template else transaction_amount * (2 if personal_account else 1)
    if personal_account and any(Decimal(str(e.get("amount") or 0)) != transaction_amount for e in entries):
        raise BankFinalReceiptError("报销四条分录各自金额必须等于流水金额")
    if debit_total != expected_total or credit_total != expected_total:
        raise BankFinalReceiptError(
            f"银行分录金额必须与 transactionAmount 完全一致："
            f"{record.get('bankKey')} / {record.get('index')}，"
            f"transactionAmount={transaction_amount}，借={debit_total}，贷={credit_total}"
        )
    actual_number = str(bank_entries[0].get("accountNumber") or "").strip()
    if actual_number != required_number:
        raise BankFinalReceiptError(
            f"银行存款科目号与项目配置不一致：{record.get('bankKey')} / {record.get('index')}，"
            f"配置={required_number}，分析={actual_number}"
        )
    transaction_date = str(analysis.get("bankTransactionDate") or "").strip()
    if re.fullmatch(r"20\d{2}-\d{2}-\d{2}", transaction_date) is None:
        raise BankFinalReceiptError(
            f"银行分析缺少 OCR 交易日期：{record.get('bankKey')} / {record.get('index')}"
        )
    bank_explanation = str(bank_entries[0].get("explanation") or "")
    if transfer_account and any(str(e.get("explanation") or "") != f"内部转账 {transaction_date}" for e in entries):
        raise BankFinalReceiptError("内部转账两行摘要必须为内部转账加交易日期")
    if not bank_explanation.endswith(f" {transaction_date}"):
        raise BankFinalReceiptError(
            f"银行存款分录摘要必须以空格加 OCR 交易日期结尾："
            f"{record.get('bankKey')} / {record.get('index')}"
        )
    invoice_numbers = [
        str(value)
        for value in record.get("invoiceNumbers") or []
        if re.fullmatch(r"\d{8,20}", str(value))
    ]
    if str(record.get("flowDirection") or "") == "inflow" and invoice_numbers and not transfer_account and not interest_template:
        expected_body = " ".join(invoice_numbers)
        actual_body = str(analysis.get("explanation_body") or "").strip()
        if actual_body != expected_body:
            raise BankFinalReceiptError(
                f"银行贷方数字文本必须直接成为 explanation_body："
                f"{record.get('bankKey')} / {record.get('index')}，"
                f"expected={expected_body}，actual={actual_body}"
            )


def generate_bank_final_receipts(
    matched: Mapping[str, Mapping[str, Any]],
    analysis: Mapping[str, Mapping[str, Any]],
    output_root: Path,
    company: str,
    month: str,
    voucher_defaults: Mapping[str, Any],
    *,
    draft: bool = True,
    overwrite: bool = False,
    template_root: Path | None = None,
) -> dict[str, Any]:
    """Generate final-shape upload-ready receipts for prepare or all."""
    output_root.mkdir(parents=True, exist_ok=True)
    for category in ("manual", "automatic"):
        (output_root / category).mkdir(exist_ok=True)
    generated = 0
    reused = 0
    blocked = 0
    artifacts: list[dict[str, Any]] = []
    blocked_artifacts: list[dict[str, Any]] = []
    for key, record in sorted(matched.items()):
        current_analysis = analysis.get(key)
        is_ready = isinstance(current_analysis, Mapping) and current_analysis.get("analysisStatus") == "ready_for_review"
        if not is_ready:
            blocked += 1
            blocked_artifacts.append({
                "key": key,
                "bankKey": record.get("bankKey"),
                "statementIndex": record.get("index"),
                "analysisStatus": (
                    current_analysis.get("analysisStatus", "blocked")
                    if isinstance(current_analysis, Mapping)
                    else "missing"
                ),
                "reason": (
                    str(current_analysis.get("reason") or "")
                    if isinstance(current_analysis, Mapping)
                    else "missing analysis"
                ),
            })
            continue
        validate_bank_analysis_rules(record, current_analysis, template_root=template_root)
        amount = source_values(record)["transactionAmount"]
        receipt_id = f"bank-{company}-{month}-{key}"
        from .bank.layout import receipt_path
        try:
            path = receipt_path(output_root, key, record)
        except ValueError as exc:
            raise BankFinalReceiptError(str(exc)) from exc
        if path.exists() and not overwrite:
            reused += 1
        else:
            receipt = record.get("receipt") if isinstance(record.get("receipt"), Mapping) else {}
            pdf_candidates = receipt.get("pdfs") or [receipt.get("pdf")]
            if not isinstance(pdf_candidates, list):
                raise BankFinalReceiptError("receipt.pdfs 必须为PDF路径数组")
            pdf_paths = list(dict.fromkeys(
                str(value) for value in pdf_candidates if value and Path(str(value)).is_file()
            ))
            entries = _entries_from_analysis(current_analysis or {}, amount)
            transaction_date = _date_from_analysis(current_analysis or {})
            payload = {
                "schemaVersion": "1.0",
                "draft": draft,
                "receiptId": receipt_id,
                "voucher": {
                    "date": transaction_date,
                    "groupId": str(voucher_defaults.get("group_id") or ""),
                    "groupName": str(voucher_defaults.get("group_name") or "记"),
                    "summary": _bounded_explanation(
                        (current_analysis or {}).get("explanation"),
                        f" {transaction_date}" if transaction_date else "",
                    ),
                    "attachments": len(pdf_paths),
                    "attachmentFiles": [{"path": value} for value in pdf_paths],
                    "invoiceCodes": [],
                    "userName": str(voucher_defaults.get("user_name") or ""),
                    "entries": entries,
                },
            }
            if path.is_file():
                previous = json.loads(path.read_text(encoding="utf-8-sig"))
                manual_files = (previous.get("voucher") or {}).get("attachmentFiles")
                if isinstance(manual_files, list) and manual_files:
                    payload["voucher"]["attachmentFiles"] = manual_files
                    payload["voucher"]["attachments"] = len(manual_files)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            generated += 1
        artifacts.append({
            "key": key,
            "bankKey": record.get("bankKey"),
            "statementIndex": record.get("index"),
            "receiptId": receipt_id,
            "receipt": str(path.resolve()),
            "analysisStatus": (current_analysis or {}).get("analysisStatus", "blocked"),
            "draft": draft,
        })
    report = {
        "version": 1,
        "stage": "prepare" if draft else "all",
        "summary": {
            "matchedRecordCount": len(matched),
            "receiptCount": len(artifacts),
            "generatedCount": generated,
            "reusedCount": reused,
            "blockedAnalysisCount": blocked,
        },
        "artifacts": artifacts,
        "blocked": blocked_artifacts,
    }
    (output_root / "bank_receipt_generation.report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report
