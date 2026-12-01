from __future__ import annotations

import json
from dataclasses import dataclass
from types import SimpleNamespace

import pytest

from KingdeeReceiptUploader.application import analysis_reuse
from KingdeeReceiptUploader.application import bank_pipeline
from KingdeeReceiptUploader.ocr.models import OcrPipelineError


@pytest.mark.parametrize("query_fails", [False, True])
def test_bank_reuse_real_api_contract_without_close(tmp_path, monkeypatch, query_fails):
    from KingdeeReceiptUploader.api import KdzwyApi
    from KingdeeReceiptUploader.models import ApiError

    prior = tmp_path / "prior"
    maps = prior / "generated/maps/bank"
    maps.mkdir(parents=True)
    (maps / "bank_map.json").write_text("{}", encoding="utf-8")
    (maps / "bank_map.report.json").write_text(
        '{"generatedAt":"2026-10-12T00:00:00+00:00"}', encoding="utf-8")
    analysis = prior / "generated/ocr/bank/template_analysis.json"
    analysis.parent.mkdir(parents=True)
    analysis.write_text("{}", encoding="utf-8")
    current = tmp_path / "current"
    context = SimpleNamespace(
        settings={}, root=tmp_path, expected_company="production",
        app_config_path=tmp_path / "app.json", workspace_root=current,
        map_path=current / "generated/maps/bank/bank_map.json",
        receipt_dir=current / "generated/receipts/bank",
    )
    monkeypatch.setattr(analysis_reuse, "prior_workspace", lambda *_: prior)
    monkeypatch.setattr(analysis_reuse, "load_bank_records", lambda *_: ({}, {}))
    monkeypatch.setattr(analysis_reuse, "build_bank_ocr_artifacts", lambda *_: [])
    monkeypatch.setattr(analysis_reuse.AppConfig, "from_json", lambda *_: None)
    monkeypatch.setattr(analysis_reuse, "replace", lambda *_, **__: None)
    api = object.__new__(KdzwyApi)
    api.get_dynamic_system_params = lambda: {}
    def subjects(**_):
        if query_fails:
            raise ApiError("subject query failed")
        return {"rows": []}
    api.get_subject_tree = subjects
    api.get_all_items_v1 = lambda: {}
    monkeypatch.setattr(analysis_reuse, "KdzwyApi", lambda *_: api)
    monkeypatch.setattr(analysis_reuse, "load_final_template_sample", lambda *_: {})
    if query_fails:
        with pytest.raises(ApiError, match="subject query failed"):
            analysis_reuse.reuse_bank_analysis(context)
        assert not (current / "generated/ocr/bank/template_analysis.json").exists()
    else:
        assert analysis_reuse.reuse_bank_analysis(context) == 0
        assert (current / "generated/ocr/bank/template_analysis.json").is_file()


def test_switching_accountbook_reuses_choice_but_rebinds_entries(tmp_path, monkeypatch):
    source = tmp_path / "runtime" / "workspaces" / "account_1" / "company_test" / "from_company_data" / "2026-09" / "generated" / "ocr" / "sales"
    source.mkdir(parents=True)
    pdf = tmp_path / "invoice.pdf"
    pdf.write_bytes(b"original invoice")
    code = "12345678901234567890"
    folder = source / code
    folder.mkdir()
    metadata = {
        "invoiceCode": code,
        "sourcePdf": str(pdf),
        "sourceFingerprint": {"size": pdf.stat().st_size, "modifiedNs": pdf.stat().st_mtime_ns},
        "ocrText": str(folder / "ocr.txt"),
        "sourceFolder": "sales",
        "sourceSide": "sales",
    }
    (folder / "ocr.json").write_text(json.dumps(metadata), encoding="utf-8")
    (folder / "ocr.txt").write_text("invoice text", encoding="utf-8")
    (source / "ocr_stage.report.json").write_text(json.dumps({
        "outputDirectory": str(source), "artifacts": [str(folder / "ocr.json")],
    }), encoding="utf-8")
    original = {code: {"status": "success", "analysisStatus": "ready_for_review", "templatePath": "sales/example_template.json", "filledEntries": [{"accountId": "test-id"}]}}
    (source / "template_analysis.json").write_text(json.dumps(original), encoding="utf-8")
    rebound = []

    def rebind(decision, artifact, template_root, context):
        rebound.append((artifact.invoice_code, context["businessMapValues"]))
        decision["filledEntries"] = [{"accountId": "production-id"}]

    monkeypatch.setattr(analysis_reuse, "enforce_template_explanation", rebind)
    destination = tmp_path / "runtime" / "workspaces" / "account_1" / "company_data" / "2026-09" / "generated" / "ocr" / "sales"
    kwargs = dict(
        root=tmp_path,
        settings={"analysis_reuse_workspace_root": str(source.parents[2])},
        source="sales", destination=destination, allowed_codes={code},
        pdf_index={code: [pdf]}, map_values={code: {"amount": 1}},
        template_root=tmp_path / "templates", final_sample={},
        account_catalog=[], item_catalog={},
    )
    assert analysis_reuse.reuse_invoice_analysis(**kwargs) == 1
    assert analysis_reuse.rebind_invoice_analysis(
        source="sales", destination=destination, allowed_codes={code},
        map_values={code: {"amount": 1}}, template_root=tmp_path / "templates",
        final_sample={}, account_catalog=[], item_catalog={},
    )[code]["filledEntries"] == [{"accountId": "production-id"}]
    current = json.loads((destination / "template_analysis.json").read_text(encoding="utf-8"))
    assert current[code]["filledEntries"] == [{"accountId": "production-id"}]
    assert original[code]["filledEntries"] == [{"accountId": "test-id"}]
    assert rebound == [(code, {"amount": 1})]

    pdf.write_bytes(b"changed invoice")
    with pytest.raises(OcrPipelineError, match="指纹不一致"):
        analysis_reuse.reuse_invoice_analysis(**kwargs)


def test_changed_bank_statement_restarts_full_stage_before_upload(tmp_path, monkeypatch):
    @dataclass(frozen=True)
    class Context:
        receipt_dir: object
        settings: object
        analysis_stage: str = "existing"

    context = Context(tmp_path / "receipts", {"analysis_reuse_workspace_root": "prior"})
    context.receipt_dir.mkdir()

    def stale(_context):
        raise analysis_reuse.StalePriorAnalysis("银行流水已变化")

    monkeypatch.setattr(analysis_reuse, "reuse_bank_analysis", stale)
    stages = []
    monkeypatch.setattr(bank_pipeline, "run_bank_pipeline", lambda current: stages.append(current.analysis_stage) or 0)
    assert bank_pipeline._submit_existing_bank(context) == 0
    assert stages == ["all"]
