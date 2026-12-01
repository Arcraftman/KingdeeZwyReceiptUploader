import json
from openpyxl import load_workbook
from KingdeeReceiptUploader.upload_audit_report import record_event, export_report


def test_report_preserves_outcomes_evidence_and_literal_text(tmp_path):
    folder = tmp_path/'generated/receipts/sales/receipt_inv1'
    folder.mkdir(parents=True)
    (folder/'receipt.json').write_text(json.dumps({'receiptId':'r1','voucher':{'invoiceCodes':['inv1'],
        'attachmentFiles':[{'path':'source.pdf'}], 'entries':[{'amount':'10.00'}]}}))
    ap = tmp_path/'generated/ocr/sales/template_analysis.json'; ap.parent.mkdir(parents=True)
    ap.write_text(json.dumps({'inv1':{'confidence':.99,'status':'success','analysisStatus':'ready_for_review',
        'templatePath':'sales/template.json','reason':'original evidence'},'inv2':{'confidence':.2,'reason':'uncertain'}}))
    ep=tmp_path/'generated/maps/sales/workflow_exceptions.json';ep.parent.mkdir(parents=True)
    ep.write_text(json.dumps({'exceptions':[{'documentId':'inv2','message':'=unsafe','active':True}]}))
    record_event(tmp_path, {'source':'sales','receiptId':'r1','status':'submitted_and_verified',
        'voucherId':'12345678901234567890','voucherNo':'记-1','authorization':'secret',
        'longEvidence':'x'*40000})
    record_event(tmp_path, {'source':'sales','receiptId':'r2','status':'queued','reason':'前序中断未执行'})
    report=export_report(tmp_path)
    w=load_workbook(report)
    assert set(w.sheetnames)=={'汇总','凭证明细','处理事件','异常清单','异常与依据'}
    rows=list(w['凭证明细'].values)
    r=next(row for row in rows if row[1]=='r1')
    assert r[2]=='已提交并回查成功' and r[6]=='12345678901234567890'
    assert next(row for row in rows if row[1]=='r2')[2]=='等待处理'
    assert any(row[1]=='inv2' for row in rows)
    all_text='\n'.join(str(cell.value) for sheet in w for row in sheet for cell in row)
    assert 'secret' not in all_text and '[REDACTED]' in all_text
    assert all(cell.data_type!='f' for sheet in w for row in sheet for cell in row)
    assert sum(str(row[4] or '').count('x') for row in list(w['异常与依据'].values)[1:])>=40000
    w.close()


def test_corrupt_evidence_is_reported_not_silently_omitted(tmp_path):
    p=tmp_path/'generated/maps/bank/bank_map.json';p.parent.mkdir(parents=True);p.write_text('{bad')
    w=load_workbook(export_report(tmp_path))
    assert any(row[3]=='读取失败' for row in list(w['异常清单'].values)[1:])
    w.close()


def test_invalid_bank_serial_keeps_row_and_amount_evidence(tmp_path):
    p = tmp_path / 'generated/maps/bank/bank_map.report.json'
    p.parent.mkdir(parents=True)
    p.write_text(json.dumps({'ignoredIndexValues': [{
        'sheet': '流水', 'row': 65, 'value': 'null',
        'reason': '流水号无效，本次跳过', 'bankCreditRaw': 28.68}]}), encoding='utf-8')
    w = load_workbook(export_report(tmp_path))
    row = next(row for row in list(w['异常清单'].values)[1:] if row[5] == '流水号无效，本次跳过')
    assert '65' in row[1] and 'null' in row[1]
    assert any('28.68' in str(row[4]) for row in list(w['异常与依据'].values)[1:])
    w.close()
