"""Frozen submission plans shared by automated and explicitly reviewed batches."""
from __future__ import annotations
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4


def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def digest(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def signature(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


def write_json(path, value):
    path = Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + '.' + uuid4().hex + '.tmp')
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str), encoding='utf-8')
    temp.replace(path)


def target_identity(api):
    target = {'companyId': str(api.session_company_id or ''), 'dbId': str(api.dbid or ''),
              'origin': str(api.accounting_origin)}
    if not target['companyId'] or not target['dbId']:
        raise ValueError('提交清单缺少目标公司或账套ID')
    return target


def create_manifest(workspace, valid, api, source, *, batch_id=None):
    batch_id = batch_id or uuid4().hex
    target = target_identity(api)
    records = []; ids = set()
    inputs = [{'path': str(p.resolve()), 'sha256': digest(p)}
              for p in (Path(workspace)/'state'/source/'app.json', Path(workspace)/'state'/source/'run.json')
              if p.is_file()]
    for path, receipt in valid:
        if receipt.receipt_id in ids:
            raise ValueError('提交清单凭证ID重复：' + receipt.receipt_id)
        ids.add(receipt.receipt_id)
        records.append({'receiptId': receipt.receipt_id, 'invoiceCodes': receipt.invoice_codes,
            'source': source, 'receiptPath': str(Path(path).resolve()), 'receiptHash': digest(path),
            'voucher': receipt.voucher, 'voucherHash': signature(receipt.voucher),
            'attachments': [{'path': str(x.path.resolve()), 'sha256': digest(x.path)} for x in receipt.attachment_files]})
    payload = {'version': 1, 'batchId': batch_id, 'createdAt': datetime.now(timezone.utc).isoformat(),
        'source': source, 'target': target, 'months': sorted({str(r['voucher'].get('date', ''))[:7] for r in records}),
        'count': len(records), 'receipts': records, 'configurationFiles': inputs}
    folder = Path(workspace)/'reports/submissions'/batch_id
    manifest = folder/'manifest.json'
    if manifest.exists():
        raise ValueError('提交清单已存在，禁止覆盖')
    write_json(manifest, payload)
    write_json(folder/'manifest.sha256.json', {'sha256': digest(manifest)})
    export_manifest_sheet(manifest, payload)
    print(f'提交清单：{manifest}（{len(records)}张，账套{target["companyId"]}）', flush=True)
    return manifest


def validate_manifest(manifest, valid, api, *, receipt_id=None):
    manifest = Path(manifest)
    if digest(manifest) != read_json(manifest.with_name('manifest.sha256.json'))['sha256']:
        raise ValueError('提交清单已修改，需重新生成或复核')
    plan = read_json(manifest)
    for config in plan.get('configurationFiles', []):
        if digest(config['path']) != config['sha256']:
            raise ValueError('运行配置已变化，需重新生成提交清单')
    if target_identity(api) != plan['target']:
        raise ValueError('提交目标与清单账套不一致')
    if [r.receipt_id for _, r in valid] != [r['receiptId'] for r in plan['receipts']]:
        raise ValueError('提交范围或顺序与清单不一致')
    for (path, receipt), record in zip(valid, plan['receipts']):
        if receipt_id is not None and receipt.receipt_id != receipt_id:
            continue
        if str(Path(path).resolve()) != record['receiptPath'] or digest(path) != record['receiptHash']:
            raise ValueError('凭证文件已变化：' + receipt.receipt_id)
        if signature(receipt.voucher) != record['voucherHash']:
            raise ValueError('分录已变化：' + receipt.receipt_id)
        if [str(a.path.resolve()) for a in receipt.attachment_files] != [a['path'] for a in record['attachments']]:
            raise ValueError('附件范围已变化：' + receipt.receipt_id)
        for attachment in record['attachments']:
            if digest(attachment['path']) != attachment['sha256']:
                raise ValueError('附件内容已变化：' + attachment['path'])
    return plan


def export_manifest_sheet(manifest, plan):
    """Human-readable preview of the same frozen entries; JSON remains authoritative."""
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment
    book = Workbook()
    sheet = book.active
    sheet.title = '提交分录'
    sheet.append(['凭证ID', '单据号', '日期', '科目编码', '科目名称', '方向', '金额', '摘要', '辅助核算'])
    for record in plan['receipts']:
        for entry in record['voucher']['entries']:
            aux = {k: v for k, v in entry.items() if k in
                   ('customerId', 'supplierId', 'empId', 'deptId', 'projectId', 'inventoryId')}
            sheet.append([record['receiptId'], ','.join(record['invoiceCodes']), record['voucher']['date'],
                str(entry.get('accountNumber', '')), entry.get('accountName', ''),
                '借' if entry['dc'] == 1 else '贷', str(entry['amount']), entry.get('explanation', ''),
                json.dumps(aux, ensure_ascii=False)])
    target = book.create_sheet('范围与目标')
    target.append(['项目', '内容'])
    for key, value in {**plan['target'], '批次': plan['batchId'], '凭证数': plan['count'],
                       '来源': plan['source'], '月份': ','.join(plan['months'])}.items():
        target.append([key, value])
    for record in plan['receipts']:
        for attachment in record['attachments']:
            target.append([record['receiptId'], attachment['path']])
    for page in book:
        page.freeze_panes = 'A2'
        page.auto_filter.ref = page.dimensions
        for cell in page[1]:
            cell.font = Font(bold=True, color='FFFFFF')
            cell.fill = PatternFill('solid', fgColor='173856')
        for cells in page:
            for cell in cells:
                if isinstance(cell.value, str):
                    import re
                    cell.value = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', '', cell.value)[:32000]
                    cell.data_type = 's'
                cell.alignment = Alignment(wrap_text=True, vertical='top')
                page.column_dimensions[cell.column_letter].width = 28
    book.save(Path(manifest).with_suffix('.xlsx'))
    book.close()
