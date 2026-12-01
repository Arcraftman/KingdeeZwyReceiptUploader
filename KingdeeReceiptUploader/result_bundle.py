"""One outcome per source/document; PDF packages use the same outcome rows."""
from __future__ import annotations
import hashlib
import json
import re
import zipfile
from pathlib import Path
from datetime import datetime, timezone
from .submission_plan import read_json, write_json

LABELS = {'success': '成功', 'excluded': '排除', 'manual': '待人工', 'failed': '失败'}


def collect_results(workspace, manifest=None):
    workspace = Path(workspace); rows = {}; issues = []
    plan = read_json(manifest) if manifest else None
    aliases = {}
    def row(source, key):
        return rows.setdefault((source, str(key)), {'source': source, 'documentId': str(key),
            'status': 'manual', 'reason': '未确认上传', 'pdfs': [], 'evidence': [], 'voucherId': '', 'voucherNo': ''})
    def load(path):
        try:
            value = read_json(path)
            if not isinstance(value, dict):
                raise ValueError('报告应为JSON对象')
            return value
        except (OSError, ValueError) as exc:
            issues.append({'file': str(path), 'reason': str(exc)}); return {}
    def receipt(source, path, data):
        v = data.get('voucher', {}); codes = v.get('invoiceCodes', [])
        key = path.parent.name.removeprefix('receipt_') if source == 'bank' else str(codes[0] if codes else data.get('receiptId', path.parent.name))
        aliases[(source, str(data.get('receiptId', key)))] = key
        r = row(source, key)
        for a in v.get('attachmentFiles', []):
            if a.get('path'):
                p = Path(a['path']);r['pdfs'].append(str(p if p.is_absolute() else path.parent/p))
        return r
    if plan:
        for item in plan['receipts']:
            r = receipt(item['source'], Path(item['receiptPath']), {'receiptId': item['receiptId'], 'voucher': item['voucher']})
            r['pdfs'] = [a['path'] for a in item['attachments']]
    else:
        from .upload_eligibility import analysis_rejection_reason
        for source in ('sales', 'purchase', 'bank', 'misc'):
            folder = workspace/'generated/maps'/source
            for name in ('upload_pdf_map.json', 'xlsx_pdf_map.json'):
                p = folder/name
                if p.exists():
                    for key, paths in load(p).items():
                        for value in paths if isinstance(paths, list) else [paths]:
                            if isinstance(value, str) and value:
                                pdf = Path(value);row(source, key)['pdfs'].append(str(pdf if pdf.is_absolute() else p.parent/pdf))
            p = workspace/'generated/ocr'/source/'template_analysis.json'
            if p.exists():
                for key, a in load(p).items():
                    r = row(source, key);r['reason'] = '；'.join(dict.fromkeys(str(x) for x in (a.get('reason'), analysis_rejection_reason(a)) if x)) or '分析就绪，尚未确认上传'
                    r['evidence'].append(str(p))
            for p in (workspace/'generated/receipts'/source).rglob('receipt.json'):
                data = load(p)
                if data:receipt(source,p,data)
            # Original OCR metadata supplies PDFs even when no receipt was generated.
            for p in (workspace/'generated/ocr'/source).rglob('ocr.json'):
                a=load(p);key=str(a.get('invoiceCode') or a.get('invoice_code') or p.parent.name)
                pdf=a.get('sourcePdf') or a.get('source_pdf')
                if isinstance(pdf,str) and pdf:row(source,key)['pdfs'].append(pdf)
            p=folder/'workflow_exceptions.json'
            if p.exists():
                for e in load(p).get('exceptions',[]):
                    if e.get('active'):
                        r=row(source,e.get('documentId','*'));r['reason']=e.get('message','待处理')
                        r['status']='failed' if e.get('stage') == 'receipt_validation' else ('excluded' if any(k in e.get('stage','') for k in ('filter','scope')) else 'manual')
    if not plan:
        for source in ('sales', 'purchase'):
            folder = workspace/'generated/maps'/source
            inventory_path = folder/'pdf_inventory.report.json'
            if inventory_path.exists():
                inventory = load(inventory_path)
                for key, paths in inventory.get('originalPdfs', {}).items():
                    row(source, key)['pdfs'].extend(paths)
                for invalid in inventory.get('invalidPdfs', []):
                    pdf = invalid.get('pdf')
                    if pdf:
                        r = row(source, 'invalid__' + hashlib.sha256(str(pdf).encode()).hexdigest()[:16])
                        r.update(status='failed', reason=invalid.get('reason', '原始PDF无法识别'))
                        r['pdfs'].append(str(pdf))
                        r['evidence'].append(str(inventory_path))
                excluded = inventory.get('excludedDocumentIds', [])
                # Compatibility for old reports with an explicit usage-selected purchase map.
                purchase_report = folder/'purchase_map.report.json'
                if 'excludedDocumentIds' not in inventory and source == 'purchase' and purchase_report.exists():
                    mapping = load(purchase_report)
                    if mapping.get('configuredLayout', {}).get('columns', {}).get('selected') and 'usage_confirmation' in mapping.get('scope', ''):
                        excluded = inventory.get('unmappedPdfInvoiceCodes', [])
                for key in excluded:
                    r = row(source, key)
                    r.update(status='excluded', reason='本次输入筛选范围外（用途确认或映射筛选）')
                    r['evidence'].append(str(inventory_path))
        bank_map = workspace/'generated/maps/bank/bank_map.json'
        if bank_map.exists():
            roots = set()
            for bank, data in load(bank_map).get('banks', {}).items():
                for key, entry in data.get('entries', {}).items():
                    r = row('bank', bank+'__'+key)
                    value = entry.get('receipt', {}).get('pdf')
                    if isinstance(value, str) and value:
                        r['pdfs'].append(value)
                        roots.add(Path(value).parent)
                    r['evidence'].append(str(bank_map))
            for directory in roots:
                for pdf in (directory/'bank_exception').glob('*.pdf'):
                    r = row('bank', directory.name+'__split_exception__'+pdf.stem)
                    r.update(status='manual', reason='回单裁剪或流水号识别异常，需人工核对')
                    r['pdfs'].append(str(pdf))
        bank_exceptions = workspace/'generated/maps/bank/bank_exceptions.json'
        if bank_exceptions.exists():
            for key, entry in load(bank_exceptions).get('entries', {}).items():
                r = row('bank', key)
                r.update(status='manual' if entry.get('matchMethod') == 'split_bank_exception' else 'excluded',
                         reason=entry.get('reason') or entry.get('matchedRemarkException') or entry.get('matchMethod') or '银行单独处理记录')
                if entry.get('sourcePdf'):
                    r['pdfs'].append(entry['sourcePdf'])
                r['evidence'].append(str(bank_exceptions))
    for p in sorted((workspace/'reports/upload_audit').glob('*.json')):
        e=load(p)
        if plan and e.get('batchId')!=plan['batchId']:continue
        if not e.get('receiptId'):continue
        source=e.get('source','');rid=str(e['receiptId']);key=aliases.get((source,rid))
        if key is None and e.get('file'):
            f=Path(e['file'])
            if f.is_file():
                data=load(f)
                if data: key=receipt(source,f,data)['documentId']
        if key is None:
            # Production IDs use company-month-document; only accept a unique exact suffix.
            matches=[k for s,k in rows if s==source and rid.endswith('-'+k)]
            key=matches[0] if len(matches)==1 else rid
        r=row(source,key);status=e.get('status')
        r['evidence'].append(str(p))
        if status=='manual_approved':
            r['manualReason']=e.get('reason','')
            r['evidence'].append(str(e.get('approval','')))
        if status=='submitted_and_verified':
            r.update(status='success',reason='已提交并回查成功' + ('；人工依据：'+r['manualReason'] if r.get('manualReason') else ''),voucherId=e.get('voucherId',''),voucherNo=e.get('voucherNo',''))
        elif status in ('failed_before_save','failed_or_ambiguous','recovery_pending','validation_failed','interrupted','locked'):
            r.update(status='failed',reason=e.get('error') or e.get('reason') or status)
        elif status=='excluded':r.update(status='excluded',reason=e.get('reason','排除'))
        elif status in ('queued','processing') and r['status']!='success':
            r.update(status='manual',reason='本批未完成，需核对后继续')
    for r in rows.values():
        r['pdfs']=sorted(set(r['pdfs']))
        r['evidence']=sorted(set(r['evidence']))
    return list(rows.values()),issues


def export_results(workspace, manifest=None):
    workspace=Path(workspace);rows,issues=collect_results(workspace,manifest)
    stamp=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%f')
    folder=Path(manifest).parent if manifest else workspace/'reports/results'/stamp
    folder.mkdir(parents=True,exist_ok=True)
    counts={k:sum(r['status']==k for r in rows) for k in LABELS}
    missing=[];packaged=[];seen=set()
    destination=folder/'uncompleted_pdfs.zip';temp=folder/'uncompleted_pdfs.tmp.zip'
    with zipfile.ZipFile(temp,'w',zipfile.ZIP_DEFLATED) as z:
        for r in rows:
            if r['status']=='success':continue
            if not r['pdfs']:missing.append({'source':r['source'],'documentId':r['documentId'],'reason':'未找到PDF关联'})
            for value in r['pdfs']:
                p=Path(value)
                if not p.is_file() or p.suffix.lower()!='.pdf':
                    missing.append({'documentId':r['documentId'],'path':value,'reason':'PDF不存在'});continue
                key=str(p.resolve())
                if key in seen:continue
                seen.add(key)
                name=re.sub(r'[^\w.-]','_',r['documentId'])[:90]
                arc=f"{r['status']}/{r['source']}/{name}/{hashlib.sha256(key.encode()).hexdigest()[:10]}_{p.name}"
                z.write(p,arc);packaged.append({'documentId':r['documentId'],'path':str(p),'archivePath':arc})
        z.writestr('package_manifest.json',json.dumps({'files':packaged,'missing':missing},ensure_ascii=False,indent=2))
    temp.replace(destination)
    result={'scope':'batch' if manifest else 'workspace','counts':counts,'rows':rows,'readErrors':issues,'missingPdfs':missing,'packagedPdfCount':len(packaged)}
    write_json(folder/'result.json',result)
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment
    w=Workbook();s=w.active;s.title='统一结果'
    s.append(['来源','单据','状态','理由','凭证号','凭证ID','原始PDF','依据文件'])
    for r in rows:s.append([r['source'],r['documentId'],LABELS[r['status']],r['reason'],r['voucherNo'],r['voucherId'],'\n'.join(r['pdfs']),'\n'.join(r['evidence'])])
    extra=w.create_sheet('汇总与缺失');extra.append(['项目','内容'])
    for k,v in counts.items():extra.append([LABELS[k],v])
    extra.append(['打包PDF数',len(packaged)])
    for issue in issues+missing:extra.append(['资料缺失/读取异常',json.dumps(issue,ensure_ascii=False)])
    for sheet in w:
        sheet.freeze_panes='A2';sheet.auto_filter.ref=sheet.dimensions
        for c in sheet[1]:c.font=Font(bold=True,color='FFFFFF');c.fill=PatternFill('solid',fgColor='173856')
        for rr in sheet:
            for c in rr:
                if isinstance(c.value,str):c.value=re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]','',c.value)[:32000];c.data_type='s'
                c.alignment=Alignment(wrap_text=True,vertical='top')
        for col in ('A','B','C','D','E','F','G','H'):sheet.column_dimensions[col].width=28 if col!='D' else 65
    w.save(folder/'result.xlsx');w.close()
    print('统一结果：'+' · '.join(f'{LABELS[k]} {v}' for k,v in counts.items()),flush=True)
    print(f'报告：{folder / "result.xlsx"}；未完成PDF：{destination}',flush=True)
    return folder
