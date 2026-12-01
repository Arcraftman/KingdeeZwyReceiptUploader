"""Durable reporting evidence, never an upload checkpoint or deduplication input."""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
from uuid import uuid4

STATUS = {
    'queued': '等待处理', 'processing': '处理中/结果未确认',
    'submitted_and_verified': '已提交并回查成功',
    'failed_before_save': '保存前失败', 'failed_or_ambiguous': '失败/结果待核对',
    'recovery_pending': '已保存待恢复核验', 'validation_failed': '校验失败',
    'interrupted': '用户中断/结果待核对', 'locked': '其他进程占用',
    'excluded': '异常跳过/未提交',
}


def redact(value):
    if isinstance(value, dict):
        return {k: ('[REDACTED]' if re.search(r'cookie|token|authorization|password|secret|api.?key', k, re.I)
                    else redact(v)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(v) for v in value]
    if isinstance(value, str):
        return re.sub(r'(?i)(Bearer\s+)[^\s"<>]+', r'\1[REDACTED]', value)
    return value


def record_event(workspace: Path, event: dict):
    directory = Path(workspace) / 'reports' / 'upload_audit'
    directory.mkdir(parents=True, exist_ok=True)
    event = redact({'time': datetime.now(timezone.utc).isoformat(), **event})
    # One file per event prevents concurrent source processes interleaving JSONL writes.
    path = directory / (datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%f') + '_' + uuid4().hex + '.json')
    temporary = path.with_suffix('.tmp')
    with temporary.open('w', encoding='utf-8') as handle:
        json.dump(event, handle, ensure_ascii=False, default=str)
        handle.flush()
        os.fsync(handle.fileno())
    temporary.replace(path)


def export_report(workspace: Path) -> Path:
    """Export all known receipts, analysis-only documents, events and source evidence."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    workspace = Path(workspace)
    directory = workspace / 'reports' / 'upload_audit'
    directory.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    summary = wb.active; summary.title = '汇总'
    details = wb.create_sheet('凭证明细')
    events_sheet = wb.create_sheet('处理事件')
    exceptions = wb.create_sheet('异常清单')
    evidence = wb.create_sheet('异常与依据')
    details.append(['来源', '凭证ID/单据ID', '状态', '理由', '模板', '置信度', '远端凭证ID', '远端凭证号', '原始凭证文件', '附件路径', '依据编号'])
    events_sheet.append(['时间UTC', '批次', '来源', '凭证ID', '状态', '理由', '依据编号'])
    exceptions.append(['来源', '单据/凭证标识', '阶段/位置', '类型', '是否仍有效', '理由', '依据编号'])
    evidence.append(['依据编号', '来源文件', '记录标识', '分段', '完整内容（敏感认证字段已移除）'])
    evidence_counter = 0

    def add_evidence(path, key, data):
        nonlocal evidence_counter
        evidence_counter += 1
        label = f'E{evidence_counter:06d}'
        text = json.dumps(redact(data), ensure_ascii=False, default=str, indent=2)
        for offset in range(0, len(text), 28000):
            evidence.append([label, str(path), str(key), offset // 28000 + 1, text[offset:offset + 28000]])
        return label

    def read(path):
        try:
            return json.loads(path.read_text(encoding='utf-8-sig'))
        except (ValueError, OSError) as exc:
            ref = add_evidence(path, '读取异常', {'error': str(exc)})
            exceptions.append(['报告读取', str(path), '', '读取失败', True, str(exc), ref])
            return None

    def list_exceptions(data, source, ref, location=''):
        if isinstance(data, list):
            for i, item in enumerate(data): list_exceptions(item, source, ref, f'{location}[{i}]')
        elif isinstance(data, dict):
            reason = data.get('error') or data.get('reason') or data.get('message') or data.get('skipReason') or data.get('matchedRemarkException')
            if not reason and any(word in location.lower() for word in ('unmatched', 'blocked', 'excluded', 'skipped')) and any(k in data for k in ('index', 'documentId', 'receiptId')):
                reason = '记录被列入未匹配/排除清单，具体字段见完整依据；未提供进一步原因'
            if reason:
                identifier = data.get('documentId') or data.get('receiptId') or data.get('index')
                if not identifier and data.get('row'):
                    identifier = f"{data.get('sheet', '')} 第{data['row']}行（{data.get('value', '')}）"
                exceptions.append([source, str(identifier or ''),
                    data.get('stage') or location, data.get('errorType') or data.get('status') or '待核对/跳过说明',
                    data.get('active', '见原始依据'), str(reason), ref])
            for key, value in data.items():
                if isinstance(value, (dict, list)): list_exceptions(value, source, ref, f'{location}.{key}')

    latest = {}
    for path in sorted(directory.glob('*.json')):
        event = read(path)
        if not isinstance(event, dict): continue
        ref = add_evidence(path, event.get('receiptId', ''), event)
        if event.get('error') or event.get('status') in {'excluded', 'interrupted', 'locked', 'failed_before_save', 'failed_or_ambiguous', 'recovery_pending'}:
            list_exceptions(event, event.get('source', ''), ref, 'upload_event')
        events_sheet.append([event.get('time'), event.get('batchId'), event.get('source'), event.get('receiptId'),
                             STATUS.get(event.get('status'), event.get('status')), event.get('error') or event.get('reason'), ref])
        if event.get('receiptId'):
            latest[(event.get('source'), event['receiptId'])] = (event, ref)
    seen = set()
    counts = Counter()
    from .upload_eligibility import analysis_rejection_reason
    for source in ('sales', 'purchase', 'bank', 'misc'):
        analysis_path = workspace / 'generated' / 'ocr' / source / 'template_analysis.json'
        analyses = read(analysis_path) if analysis_path.is_file() else {}
        analyses = analyses if isinstance(analyses, dict) else {}
        for key, analysis in analyses.items():
            if not isinstance(analysis, dict):
                continue
            rejection = analysis_rejection_reason(analysis)
            if rejection:
                ref = add_evidence(analysis_path, key, analysis)
                exceptions.append([source, key, '模板分析/提交资格', '分析未通过', True, rejection, ref])
        represented = set()
        for path in sorted((workspace / 'generated' / 'receipts' / source).rglob('receipt.json')):
            data = read(path)
            if not isinstance(data, dict): continue
            rid = str(data.get('receiptId') or path.parent.name)
            voucher = data.get('voucher') or {}
            codes = voucher.get('invoiceCodes') or []
            key = path.parent.name.removeprefix('receipt_') if source == 'bank' else str(codes[0] if codes else path.parent.name.removeprefix('receipt_'))
            represented.add(key)
            analysis = analyses.get(key, {})
            refs = [add_evidence(path, rid, data), add_evidence(analysis_path, key, analysis)]
            event, event_ref = latest.get((source, rid), ({}, ''))
            reason = event.get('error') or event.get('reason') or analysis_rejection_reason(analysis)
            status = STATUS.get(event.get('status'), event.get('status')) or ('分析未通过/未确认上传' if reason else '已生成/未确认上传')
            if event_ref: refs.append(event_ref)
            details.append([source, rid, status, reason, analysis.get('templatePath'), analysis.get('confidence'),
                event.get('voucherId'), event.get('voucherNo'), str(path),
                '\n'.join(str(v.get('path', '')) for v in voucher.get('attachmentFiles', []) if isinstance(v, dict)), ', '.join(refs)])
            seen.add((source, rid)); counts[status] += 1
        for key, analysis in analyses.items():
            if key in represented or not isinstance(analysis, dict): continue
            ref = add_evidence(analysis_path, key, analysis)
            reason = analysis_rejection_reason(analysis)
            status = '分析未通过/未见凭证' if reason else '分析就绪/未见凭证'
            details.append([source, key, status, reason or '仅有分析记录，不能认定上传成功', analysis.get('templatePath'), analysis.get('confidence'), '', '', '', '', ref])
            counts[status] += 1
        # Includes exclusions, OCR errors, matching failures, PDF checks and resolved history.
        for path in sorted((workspace / 'generated' / 'maps' / source).rglob('*.json')):
            data = read(path)
            if data is not None:
                ref = add_evidence(path, source, data)
                list_exceptions(data, source, ref)
    for (source, rid), (event, ref) in latest.items():
        if (source, rid) in seen: continue
        status = STATUS.get(event.get('status'), event.get('status'))
        details.append([source, rid, status, event.get('error') or event.get('reason'), '', '', event.get('voucherId'), event.get('voucherNo'), event.get('file'), '', ref])
        counts[status] += 1
    summary.append(['项目', '内容'])
    summary.append(['工作区', str(workspace.resolve())])
    summary.append(['生成时间UTC', datetime.now(timezone.utc).isoformat()])
    summary.append(['口径', '凭证明细为已知单据/凭证当前状态；事件页保留各次尝试。历史未记录成功不能补推为成功。依据按编号关联，长内容分段保存。'])
    summary.append(['用途', '只读审计报告，不参与上传去重或恢复判定；正常结束、异常和中断时导出。'])
    summary.append(['异常清单条数（不是凭证数）', exceptions.max_row - 1])
    for status, count in sorted(counts.items()): summary.append([status, count])
    for sheet in wb:
        sheet.freeze_panes = 'A2'; sheet.auto_filter.ref = sheet.dimensions
        sheet.sheet_view.showGridLines = False
        for cell in sheet[1]:
            cell.font = Font(bold=True, color='FFFFFF'); cell.fill = PatternFill('solid', fgColor='17365D')
        for row in sheet.iter_rows(min_row=2):
            for cell in row:
                if isinstance(cell.value, str):
                    cell.value = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', '', cell.value)
                    if len(cell.value) > 30000:
                        cell.value = cell.value[:29900] + '\n[此处仅展示摘要，完整内容见依据编号的分段记录]'
                    cell.data_type = 's'  # Do not interpret OCR, error or company text as Excel formulas.
                cell.alignment = Alignment(vertical='top', wrap_text=True)
        for col in range(1, sheet.max_column + 1): sheet.column_dimensions[get_column_letter(col)].width = 24
    summary.column_dimensions['B'].width = 100
    details.column_dimensions['D'].width = 60
    evidence.column_dimensions['E'].width = 110
    destination = directory / ('upload_audit_' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%f') + '.xlsx')
    temporary = destination.with_suffix('.tmp.xlsx')
    wb.save(temporary); wb.close(); temporary.replace(destination)
    return destination


def safe_export(workspace: Path):
    try:
        from .result_bundle import export_results
        export_results(workspace)
    except Exception as exc:
        print(f'统一结果及PDF打包失败：{exc}；审计事件仍保留，请勿因此重传。', flush=True)
    try:
        path = export_report(workspace)
        print(f'上传审计报告：{path}', flush=True)
        return path
    except Exception as exc:
        print(f'上传审计报告导出失败：{exc}；原始依据仍保留，勿据此重传凭证。', flush=True)
        return None


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description='导出本地上传审计XLSX，不调用上传接口')
    parser.add_argument('workspace', type=Path)
    print(export_report(parser.parse_args().workspace))
