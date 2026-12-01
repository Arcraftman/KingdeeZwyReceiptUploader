"""Bank interest income uses a red debit on the expense account."""
from __future__ import annotations

import json

import pytest

from KingdeeReceiptUploader.bank_final_receipts import BankFinalReceiptError, validate_bank_analysis_rules
from KingdeeReceiptUploader.ocr.models import OcrArtifact
from KingdeeReceiptUploader.ocr.rendering import bank_amount_snapshot, enforce_template_explanation
from KingdeeReceiptUploader.ocr.rules import _rule_candidates
from KingdeeReceiptUploader.preupload_review import _analysis_is_corroborated
from KingdeeReceiptUploader.template_catalog import TemplateCatalog


TEMPLATE_PATH = "bank/银行_银行回单_银行结算_银行结息_人民币_template.json"


def _artifact(tmp_path, text="银行结息 交易日期：2026-06-21"):
    metadata = tmp_path / "ocr.json"
    metadata.write_text(json.dumps({"fields": {"allowedTemplateBlocks": ["银行"]}}), encoding="utf-8")
    return OcrArtifact(
        invoice_code="bank__V001", source_pdf=tmp_path / "V001.pdf",
        source_folder="bank", source_side="bank", output_dir=tmp_path,
        text_path=tmp_path / "ocr.txt", metadata_path=metadata,
        text=text, engine="test", status="success",
    )


def test_interest_template_routes_and_renders_red_debit(tmp_path):
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "templates" / "company_17867515"
    catalog = TemplateCatalog.load(root)
    candidates = []
    for record in catalog.records:
        template = catalog.load_template(record)
        if template.get("documentBlock") == "银行":
            candidates.append({**record, **template})
    artifact = _artifact(tmp_path)
    values = {
        "amount": "20.13", "transactionAmount": "20.13", "statementAmount": "20.13",
        "amountSource": "bank_statement.ourCreditAmount", "amountValidated": True,
        "bankAccountNumber": "100204", "flowDirection": "inflow", "remark": "银行结息",
    }
    selected, _ = _rule_candidates(candidates, artifact, values)
    assert [item["path"] for item in selected] == [TEMPLATE_PATH]

    decision = {"templatePath": TEMPLATE_PATH}
    enforce_template_explanation(decision, artifact, root, {
        "businessMapValues": values,
        "dynamicAccountCatalog": {"accounts": [
            {"id": "bank", "number": "100204", "fullName": "银行存款_招行"},
            {"id": "interest", "number": "560302", "fullName": "财务费用_利息"},
        ]},
        "dynamicItemClassCatalog": {"classes": []},
    })
    entries = decision["filledEntries"]
    assert [(row["accountNumber"], row["dc"], row["amount"]) for row in entries] == [
        ("100204", 1, 20.13), ("560302", 1, -20.13),
    ]
    assert [row["explanation"] for row in entries] == ["银行结息 2026-06-21", "银行结息"]

    record = {**values, "bankKey": "bank", "index": "V001", "invoiceNumbers": []}
    decision.update({
        "templatePath": TEMPLATE_PATH, "bankSourceAmounts": bank_amount_snapshot(values),
        "extractedFields": {"amountValidated": True, "amountSource": values["amountSource"], "transactionAmount": 20.13},
    })
    validate_bank_analysis_rules(record, decision)
    corroboration = {
        **decision,
        "status": "success",
        "analysisStatus": "ready_for_review",
        "confidence": 1.0,
        "bankAccountNumber": "100204",
    }
    assert _analysis_is_corroborated(corroboration, {"entries": entries})
    entries[1]["amount"] = 20.13
    assert not _analysis_is_corroborated(corroboration, {"entries": entries})
    with pytest.raises(BankFinalReceiptError, match="银行结息"):
        validate_bank_analysis_rules(record, decision)
