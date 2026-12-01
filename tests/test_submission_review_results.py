from pathlib import Path
from types import SimpleNamespace
import json
import zipfile
import pytest
from KingdeeReceiptUploader.submission_plan import create_manifest, validate_manifest, write_json, read_json
from KingdeeReceiptUploader.manual_review import prepare_review, approve_review, load_review, send_review
from KingdeeReceiptUploader.result_bundle import collect_results, export_results
from KingdeeReceiptUploader.upload_audit_report import record_event
from KingdeeReceiptUploader.workflow import load_receipt
from KingdeeReceiptUploader.map_lookup import InvoicePdfMap


@pytest.fixture
def data(tmp_path):
    w = tmp_path/'company_1/2026-09'
    p = w/'generated/receipts/purchase/receipt_123/receipt.json'
    pdf = tmp_path/'original.pdf'
    pdf.write_bytes(b'%PDF-1.4 original')
    payload = {'schemaVersion': '1.0', 'receiptId': 'company_1-2026-09-123', 'source': 'purchase',
        'voucher': {'date': '2026-09-01', 'groupId': '1', 'summary': 'test', 'userName': 'tester',
            'invoiceCodes': ['123'], 'attachments': 1, 'entries': [
                {'accountNumber': '5601', 'accountId': '56', 'accountName': 'expense', 'dc': 1, 'amount': 100},
                {'accountNumber': '2202', 'accountId': '22', 'accountName': 'payable', 'dc': -1, 'amount': 100}]}}
    write_json(p, payload)
    mapping = w/'generated/maps/purchase/upload_pdf_map.json'
    write_json(mapping, {'123': str(pdf)})
    analysis = w/'generated/ocr/purchase/template_analysis.json'
    write_json(analysis, {'123': {'confidence': 0.1, 'status': 'blocked'}})
    api = SimpleNamespace(session_company_id='1', dbid='db1', accounting_origin='https://example.test',
        get_dynamic_system_params=lambda: {'DBID': 'db1'}, get_all_items_v1=lambda: {})
    api.get_subject_tree = lambda **kw: {'rows': [dict(number=n, id=i, fullName=n, detail=True)
        for n, i in [('5601', '56'), ('2202', '22'), ('1405', '14')]]}
    receipt = load_receipt(p, {}, InvoicePdfMap.load(mapping))
    return w, p, pdf, api, receipt, analysis


@pytest.mark.parametrize('change', ['pdf', 'receipt', 'target', 'voucher'])
def test_manifest_freezes_documents_and_target(data, change):
    w,p,pdf,api,r,_ = data
    manifest = create_manifest(w, [(p,r)], api, 'purchase')
    validate_manifest(manifest, [(p,r)], api)
    if change == 'pdf': pdf.write_bytes(b'changed')
    elif change == 'receipt': p.write_text('{}')
    elif change == 'target': api.dbid = 'other'
    else: r.voucher['entries'][0]['amount'] = 200
    with pytest.raises(ValueError): validate_manifest(manifest, [(p,r)], api)


def test_manual_review_preserves_original_and_model(data):
    w,p,pdf,api,r,analysis = data
    original = p.read_bytes(); model = analysis.read_bytes()
    review = prepare_review(w, 'purchase', [p], api, '用户确认计库存商品', debit='1405', evidence=[analysis])
    info, valid = load_review(review, api)
    assert valid[0][1].voucher['entries'][0]['accountNumber'] == '1405'
    assert p.read_bytes() == original and analysis.read_bytes() == model
    approval = approve_review(review, '财务确认人')
    assert read_json(approval)['approvedAt']
    with pytest.raises(FileExistsError): approve_review(review, '另一个人')
    pdf.write_bytes(b'changed')
    with pytest.raises(ValueError): load_review(review, api)


def test_manual_review_checks_month_and_auxiliary(data):
    w,p,pdf,api,r,_ = data
    original = api.get_subject_tree
    def required(**kw):
        tree = original(**kw)
        tree['rows'][1]['supplierEnabled'] = True
        return tree
    api.get_subject_tree = required
    with pytest.raises(ValueError, match='供应商'):
        prepare_review(w, 'purchase', [p], api, 'reason')
    api.get_subject_tree = original
    payload = read_json(p); payload['voucher']['date'] = '2026-08-01'; write_json(p,payload)
    with pytest.raises(ValueError, match='月份'):
        prepare_review(w, 'purchase', [p], api, 'reason')


def test_manual_review_requires_approval_and_is_one_shot(data, monkeypatch):
    from KingdeeReceiptUploader import cli
    w,p,pdf,api,r,_ = data
    review = prepare_review(w, 'purchase', [p], api, 'reason', debit='1405')
    calls=[]
    def submit(*args, **kw):
        calls.append(kw['manifest_path'])
        return False,1
    monkeypatch.setattr(cli, 'run_confirm_sequential', submit)
    with pytest.raises(FileNotFoundError): send_review(review, api, w)
    approve_review(review,'accountant')
    assert send_review(review,api,w)==(False,1)
    with pytest.raises(FileExistsError): send_review(review,api,w)
    assert len(calls)==1


def test_review_reason_tampering_blocks_send(data, monkeypatch):
    w,p,pdf,api,r,_=data
    review=prepare_review(w,'purchase',[p],api,'original')
    approve_review(review,'accountant')
    value=read_json(review);value['reason']='changed';write_json(review,value)
    with pytest.raises(ValueError,match='人工确认'):send_review(review,api,w)


def test_unified_report_reconciles_manual_success_and_packages_rest(data):
    w,p,pdf,api,r,_=data
    for key in ['excluded','manual','failed']:
        file=w/(key+'.pdf');file.write_bytes(b'%PDF-'+key.encode())
        write_json(w/'generated/ocr/purchase'/key/'ocr.json',{'invoiceCode':key,'sourcePdf':str(file)})
    write_json(w/'generated/maps/purchase/pdf_inventory.report.json',{'excludedDocumentIds':['excluded']})
    record_event(w,{'source':'purchase','receiptId':r.receipt_id,'file':str(p),'status':'submitted_and_verified','voucherId':'v1'})
    record_event(w,{'source':'purchase','receiptId':'failed','status':'failed_or_ambiguous','error':'timeout'})
    rows,issues=collect_results(w)
    assert not issues and len(rows)==4
    folder=export_results(w)
    result=read_json(folder/'result.json')
    assert result['counts']=={'success':1,'excluded':1,'manual':1,'failed':1}
    with zipfile.ZipFile(folder/'uncompleted_pdfs.zip') as z:
        names=z.namelist()
        assert sum(n.endswith('.pdf') for n in names)==3
        assert not any('original.pdf' in n for n in names)


def test_manifest_change_between_uploads_stops_before_next(data,monkeypatch):
    from KingdeeReceiptUploader import cli
    from KingdeeReceiptUploader.paths import ProjectPaths
    w,p,pdf,api,r,_=data
    other=w/'generated/receipts/purchase/receipt_456/receipt.json'
    raw=read_json(p);raw['receiptId']='company_1-2026-09-456';raw['voucher']['invoiceCodes']=['456'];write_json(other,raw)
    mapping=InvoicePdfMap(w/'map.json', {'123':str(pdf),'456':str(pdf)})
    second=load_receipt(other,{},mapping)
    paths=ProjectPaths.from_root(w,w);paths.ensure();calls=[]
    def process(receipt,*args,**kw):
        calls.append(receipt.receipt_id)
        other.write_text('{}')
        return {'status':'submitted_and_verified','voucherId':'1'}
    monkeypatch.setattr(cli,'process_one',process)
    monkeypatch.setattr(cli.time,'sleep',lambda _:None)
    assert cli.run_confirm_sequential([(p,r),(other,second)],api,paths,w/'exceptions.json','purchase')==(True,1)
    assert calls==[r.receipt_id]
    result=read_json(next((w/'reports/submissions').glob('*/result.json')))
    assert result['counts']['success']==1 and result['counts']['failed']==1


def test_report_records_missing_pdf(data):
    w,p,pdf,api,r,_=data
    pdf.unlink()
    folder=export_results(w)
    assert read_json(folder/'result.json')['missingPdfs']



def test_report_includes_unrecognized_pdf_and_bank_split_exception(data):
    w, p, pdf, api, r, _ = data
    bad = w/'unrecognized.pdf'
    bad.write_bytes(b'%PDF-unrecognized')
    split = w/'split.pdf'
    split.write_bytes(b'%PDF-bank-split')
    write_json(w/'generated/maps/purchase/pdf_inventory.report.json',
               {'invalidPdfs': [{'pdf': str(bad), 'reason': '无法识别发票号'}]})
    write_json(w/'generated/maps/bank/bank_exceptions.json', {'entries': {
        'bank__split_exception__split': {'sourcePdf': str(split), 'matchMethod': 'split_bank_exception'}}})
    folder = export_results(w)
    report = read_json(folder/'result.json')
    assert report['counts']['failed'] == 1
    assert any(row['documentId']=='bank__split_exception__split' for row in report['rows'])
    with zipfile.ZipFile(folder/'uncompleted_pdfs.zip') as archive:
        assert any(name.endswith('unrecognized.pdf') for name in archive.namelist())
        assert any(name.endswith('split.pdf') for name in archive.namelist())
