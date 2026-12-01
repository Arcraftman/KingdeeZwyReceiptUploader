"""Explicit, immutable human decisions; model results are never rewritten."""
from __future__ import annotations
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4
from .submission_plan import read_json, write_json, digest, create_manifest, validate_manifest
from .workflow import load_receipt
from .map_lookup import InvoicePdfMap


def subjects(api):
    result = {}
    def visit(rows):
        for row in rows:
            result[str(row['number'])] = row
            visit(row.get('child', []))
    visit(api.get_subject_tree(effective=0, expand=True)['rows'])
    return result


def validate_accounts(valid, api):
    catalog = subjects(api)
    items = api.get_all_items_v1()
    aux = {'customer': ('customerEnabled', '客户'), 'supplier': ('supplierEnabled', '供应商'),
           'emp': ('employeeEnabled', '职员'), 'dept': ('departmentEnabled', '部门'),
           'project': ('projectEnabled', '项目'), 'inventory': ('inventoryEnabled', '存货')}
    for _, receipt in valid:
        for entry in receipt.voucher['entries']:
            account = catalog.get(str(entry['accountNumber']))
            if (not account or str(account['id']) != str(entry['accountId'])
                    or not account.get('detail') or account.get('deleted')):
                raise ValueError('无有效明细科目：' + str(entry['accountNumber']))
            if account.get('qtyAuxEnabled'):
                raise ValueError('数量核算科目需专用复核，禁止自动改写')
            for prefix, (flag, label) in aux.items():
                value = entry.get(prefix + 'Id')
                if account.get(flag):
                    matches = [x for x in items.get(label, {}).get('items', [])
                               if str(x['id']) == str(value) and not x.get('deleted')]
                    if len(matches) != 1:
                        raise ValueError(f'{entry["accountNumber"]}缺少有效{label}辅助核算')
                elif value not in (None, '', 0, '0'):
                    raise ValueError(f'{entry["accountNumber"]}未启用{label}，不能携带其ID')


def prepare_review(workspace, source, receipt_paths, api, reason, *, evidence=(), debit=None):
    """Copy fully specified receipts, optionally replacing their sole business debit."""
    if not reason.strip() or not receipt_paths:
        raise ValueError('必须提供凭证草稿和人工复核理由')
    workspace = Path(workspace).resolve()
    api.get_dynamic_system_params()
    expected = next((p.name.removeprefix('company_') for p in [workspace, *workspace.parents]
                     if p.name.startswith('company_')), None)
    if expected and expected != str(api.session_company_id):
        raise ValueError('人工复核工作区与当前会话目标公司不一致')
    catalog = subjects(api)
    if debit and debit not in catalog:
        raise ValueError('现有账套缺少科目：' + debit)
    stage = workspace / 'reviews' / uuid4().hex
    pdf_path = workspace / 'generated/maps' / source / 'upload_pdf_map.json'
    pdf = InvoicePdfMap.load(pdf_path) if pdf_path.exists() else None
    valid, originals = [], []
    for index, original in enumerate(receipt_paths):
        original = Path(original).resolve()
        payload = read_json(original)
        snapshot = stage / 'originals' / f'{index}.json'
        write_json(snapshot, payload)
        voucher = payload['voucher']
        if payload.get('source') not in (None, '', source):
            raise ValueError('复核业务来源不一致')
        if str(voucher['date'])[:7] != workspace.name:
            raise ValueError('复核凭证月份与工作区不一致')
        if debit:
            candidates = [e for e in voucher['entries'] if e['dc'] == 1
                          and not str(e['accountNumber']).startswith('2221')]
            if len(candidates) != 1:
                raise ValueError('存在多个业务借方，请明确编辑各分录后重新准备复核')
            account = catalog[debit]
            candidates[0].update(accountNumber=debit, accountId=str(account['id']), accountName=account['fullName'])
            for prefix, flag in [('supplier', 'supplierEnabled'), ('customer', 'customerEnabled'),
                                 ('emp', 'employeeEnabled'), ('dept', 'departmentEnabled'),
                                 ('project', 'projectEnabled'), ('inventory', 'inventoryEnabled')]:
                if not account.get(flag):
                    candidates[0].pop(prefix + 'Id', None)
        for attachment in voucher.get('attachmentFiles', []):
            path = Path(attachment['path'])
            attachment['path'] = str(path if path.is_absolute() else original.parent / path)
        payload.update(draft=False, source=source, manualReview={'reason': reason, 'decisionType': 'human'})
        # Bank identifiers are folder-based; preserve the original key for report reconciliation.
        name = original.parent.name if original.parent.name.startswith('receipt_') else f'receipt_{index}'
        destination = stage / 'receipts' / name / 'receipt.json'
        if destination.exists():
            raise ValueError('复核输入目录名重复')
        write_json(destination, payload)
        parsed = load_receipt(destination, {}, pdf)
        if not parsed.attachment_files or parsed.unresolved_invoice_codes:
            raise ValueError('人工复核必须绑定全部原始PDF')
        valid.append((destination, parsed))
        originals.append({'path': str(original), 'sha256': digest(original), 'snapshot': str(snapshot)})
    validate_accounts(valid, api)
    manifest = create_manifest(workspace, valid, api, source)
    review = {'version': 1, 'workspace': str(workspace), 'source': source, 'reason': reason,
              'manifest': str(manifest), 'manifestHash': digest(manifest),
              'pdfMap': str(pdf_path) if pdf else None, 'originalReceipts': originals,
              'evidence': [{'path': str(Path(p).resolve()), 'sha256': digest(p)} for p in evidence]}
    write_json(stage / 'review.json', review)
    return stage / 'review.json'


def load_review(path, api):
    review = read_json(path)
    if digest(review['manifest']) != review['manifestHash']:
        raise ValueError('复核清单已变化，请重建复核')
    plan = read_json(review['manifest'])
    pdf = InvoicePdfMap.load(Path(review['pdfMap'])) if review['pdfMap'] else None
    valid = [(Path(r['receiptPath']), load_receipt(Path(r['receiptPath']), {}, pdf)) for r in plan['receipts']]
    validate_manifest(review['manifest'], valid, api)
    for evidence in review['evidence']:
        if digest(evidence['path']) != evidence['sha256']:
            raise ValueError('复核依据文件已变化')
    return review, valid


def approve_review(path, actor):
    path = Path(path)
    review = read_json(path)
    if not actor.strip():
        raise ValueError('必须记录确认人')
    if digest(review['manifest']) != review['manifestHash']:
        raise ValueError('复核清单已变化')
    plan = read_json(review['manifest'])
    for record in plan['receipts']:
        if digest(record['receiptPath']) != record['receiptHash']:
            raise ValueError('复核凭证已变化')
        for attachment in record['attachments']:
            if digest(attachment['path']) != attachment['sha256']:
                raise ValueError('复核附件已变化')
    for evidence in review['evidence']:
        if digest(evidence['path']) != evidence['sha256']:
            raise ValueError('复核依据文件已变化')
    approval = path.with_name('approval.json')
    # Exclusive creation prevents simultaneous approval overwrites.
    import json
    with approval.open('x', encoding='utf-8') as handle:
        json.dump({'actor': actor, 'approvedAt': datetime.now(timezone.utc).isoformat(),
                   'reviewHash': digest(path), 'manifestHash': review['manifestHash'],
                   'reason': review['reason']}, handle, ensure_ascii=False, indent=2)
    return approval


def send_review(path, api, root):
    from .cli import run_confirm_sequential
    from .paths import ProjectPaths
    from .upload_audit_report import record_event, safe_export
    path = Path(path)
    approval = read_json(path.with_name('approval.json'))
    if approval['reviewHash'] != digest(path):
        raise ValueError('人工确认记录与复核内容不一致')
    api.get_dynamic_system_params()
    review, valid = load_review(path, api)
    if approval['manifestHash'] != review['manifestHash']:
        raise ValueError('人工确认记录与提交清单不一致')
    validate_accounts(valid, api)
    workspace = Path(review['workspace'])
    paths = ProjectPaths.from_root(root, workspace)
    paths.ensure()
    # A reviewed batch is one-shot. Interrupted/ambiguous remote saves require reconciliation.
    with path.with_name('execution.started').open('x', encoding='utf-8') as handle:
        handle.write(datetime.now(timezone.utc).isoformat())
    plan = read_json(review['manifest'])
    for file, receipt in valid:
        record_event(workspace, {'status': 'manual_approved', 'batchId': plan['batchId'],
            'source': review['source'], 'receiptId': receipt.receipt_id, 'file': str(file),
            'reason': review['reason'], 'actor': approval['actor'], 'approval': str(path.with_name('approval.json'))})
    try:
        return run_confirm_sequential(valid, api, paths,
            workspace / 'generated/maps' / review['source'] / 'workflow_exceptions.json',
            review['source'], manifest_path=Path(review['manifest']))
    finally:
        safe_export(workspace)
