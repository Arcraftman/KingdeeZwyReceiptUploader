import json
from types import SimpleNamespace

from KingdeeReceiptUploader.application.bank_pipeline import _submit_existing_bank


def test_missing_pdf_is_preserved_outside_upload_directory(tmp_path):
    receipt_dir = tmp_path / 'generated/receipts/bank'
    folder = receipt_dir / 'manual/receipt_missing'
    folder.mkdir(parents=True)
    payload = {'receiptId': 'bank-missing', 'source': 'bank',
               'voucher': {'attachmentFiles': []}}
    (folder / 'receipt.json').write_text(json.dumps(payload), encoding='utf-8')
    maps = tmp_path / 'generated/maps/bank'
    maps.mkdir(parents=True)
    context = SimpleNamespace(receipt_dir=receipt_dir, settings={},
                              workspace_root=tmp_path, map_path=maps / 'bank_map.json')
    assert _submit_existing_bank(context) == 0
    assert not list(receipt_dir.rglob('receipt.json'))
    saved = list((tmp_path / 'generated/excluded_receipts/bank').rglob('receipt.json'))
    assert len(saved) == 1
    assert json.loads(saved[0].read_text()) == payload
    events = [json.loads(p.read_text()) for p in (tmp_path / 'reports/upload_audit').glob('*.json')]
    assert events[0]['status'] == 'excluded'
    assert events[0]['receiptId'] == 'bank-missing'
    report = json.loads((maps / 'pdf_upload_exclusions.json').read_text())
    assert report['missingPdfCount'] == 1


def test_missing_pdf_does_not_prevent_valid_receipt_submission(tmp_path, monkeypatch):
    import KingdeeReceiptUploader.application.bank_pipeline as pipeline
    receipt_dir = tmp_path / 'generated/receipts/bank'
    pdf = tmp_path / 'valid.pdf'
    pdf.write_bytes(b'%PDF-1.4')
    for name, attachments in [('missing', []), ('valid', [{'path': str(pdf)}])]:
        folder = receipt_dir / ('receipt_' + name)
        folder.mkdir(parents=True)
        (folder / 'receipt.json').write_text(json.dumps({
            'receiptId': 'bank-' + name, 'source': 'bank',
            'voucher': {'attachmentFiles': attachments}}))
    maps = tmp_path / 'generated/maps/bank'
    maps.mkdir(parents=True)
    context = SimpleNamespace(receipt_dir=receipt_dir, settings={}, workspace_root=tmp_path,
        map_path=maps / 'bank_map.json', root=tmp_path, app_config_path=tmp_path / 'config.json',
        expected_company='测试', mode='confirm', args=SimpleNamespace(concise=True),
        checkpoint=lambda *args, **kwargs: None)
    monkeypatch.setattr(pipeline, 'load_bank_records', lambda *a: ({'valid': {}}, {}))
    monkeypatch.setattr(pipeline, 'verify_bank_receipts', lambda *a, **kw: {
        'status': 'ready', 'summary': {'receiptCount': 1, 'draftCount': 0,
                                     'readyCount': 1, 'invalidCount': 0}})
    submitted = []
    monkeypatch.setattr(pipeline.subprocess, 'call', lambda *a, **kw: submitted.append(a) or 0)
    assert _submit_existing_bank(context) == 0
    assert len(submitted) == 1
    assert (receipt_dir / 'receipt_valid/receipt.json').is_file()
    assert not (receipt_dir / 'receipt_missing/receipt.json').exists()


def test_bank_validation_blocks_only_the_invalid_record(tmp_path, monkeypatch):
    from KingdeeReceiptUploader.application import bank_preparation as preparation
    from KingdeeReceiptUploader.bank_final_receipts import BankFinalReceiptError
    analysis_path = tmp_path / 'template_analysis.json'
    analysis_path.write_text(json.dumps({
        'bad': {'analysisStatus': 'ready_for_review', 'reason': 'model reason'},
        'good': {'analysisStatus': 'ready_for_review', 'reason': 'valid'}}))
    monkeypatch.setattr(preparation, 'resolve_config_path', lambda *args: tmp_path)
    def validate(record, analysis, **kwargs):
        if record['bad']:
            raise BankFinalReceiptError('科目校验失败')
    monkeypatch.setattr(preparation, 'validate_bank_analysis_rules', validate)
    context = SimpleNamespace(root=tmp_path, analysis_stage='all', app_config_path=tmp_path/'app.json',
        company='company_test', expected_company='测试', mode='analysis-only', month='2026-09',
        receipt_dir=tmp_path/'receipts', settings={}, paths_config={'receipts_ocr_dir':'unused'},
        pipeline_source_key='bank', map_path=tmp_path/'bank_map.json')
    assert preparation.run_bank_preparation(context, {'bad': {'bad': True}, 'good': {'bad': False}}) == 0
    result = json.loads(analysis_path.read_text(encoding='utf-8'))
    assert result['bad']['analysisStatus'] == 'blocked'
    assert result['bad']['preparationValidation']['previousReason'] == 'model reason'
    assert result['good']['analysisStatus'] == 'ready_for_review'
    assert (tmp_path/'preparation_exceptions.json').is_file()
