"""Invoice-number evidence for research-income classification."""
from pathlib import Path
import re
from copy import deepcopy
from datetime import date, datetime


DEFAULT_RESEARCH_LAYOUT = {
    'sheet': None, 'header_row': None, 'header_scan_rows': 20,
    'column_mode': 'header',
    'columns': {'invoice_number': '发票号', 'invoice_date': '开票日期', 'research_flag': '是否研发收入'},
    'true_value': '是', 'false_value': '否',
}


def validate_research_layout(value):
    result = deepcopy(DEFAULT_RESEARCH_LAYOUT)
    if value is None:
        return result
    if not isinstance(value, dict) or set(value) - set(result):
        raise ValueError('research_income_layout包含未知字段或不是对象')
    result.update(value)
    if result['sheet'] is not None and (not isinstance(result['sheet'], str) or not result['sheet'].strip()):
        raise ValueError('research_income_layout.sheet必须为工作表名称或null')
    for field in ('header_row', 'header_scan_rows'):
        v = result[field]
        if field == 'header_row' and v is None:
            continue
        if type(v) is not int or v < 1:
            raise ValueError(f'research_income_layout.{field}必须为正整数')
    if result['column_mode'] not in ('header', 'letter'):
        raise ValueError('column_mode必须为header或letter')
    cols = result['columns']
    if not isinstance(cols, dict) or set(cols) != set(DEFAULT_RESEARCH_LAYOUT['columns']):
        raise ValueError('研发收入表columns必须包含invoice_number、invoice_date、research_flag')
    if any(not isinstance(v, str) or not v.strip() for v in cols.values()) or len(set(cols.values())) != 3:
        raise ValueError('研发收入表列必须为非空且不重复')
    if result['column_mode'] == 'letter':
        from openpyxl.utils import column_index_from_string
        if result['header_row'] is None:
            raise ValueError('letter模式必须指定header_row')
        for v in cols.values():
            if not re.fullmatch(r'[A-Z]{1,3}', v) or column_index_from_string(v) > 16384:
                raise ValueError('研发收入表列必须为A至XFD的大写列字母')
    for field in ('true_value', 'false_value'):
        if not isinstance(result[field], str) or not result[field].strip():
            raise ValueError(f'{field}必须为非空文本')
    if result['true_value'].strip() == result['false_value'].strip():
        raise ValueError('研发收入是/否值不能相同')
    result['columns'] = dict(cols)
    return result


def load_research_income(path: Path, month: str, *, layout: dict | None = None) -> dict:
    layout = validate_research_layout(layout)
    date_mode = None
    if path.suffix.lower() == '.xls':
        import xlrd
        book = xlrd.open_workbook(str(path))
        date_mode = book.datemode
        sheets = [(s.name, [s.row_values(i) for i in range(s.nrows)]) for s in book.sheets()]
    elif path.suffix.lower() == '.xlsx':
        from openpyxl import load_workbook
        book = load_workbook(path, read_only=True, data_only=True)
        try:
            sheets = [(s.title, list(s.values)) for s in book]
        finally:
            book.close()
    else:
        raise ValueError('研发收入表必须是xls或xlsx')
    result = {}
    if layout['sheet'] is not None and layout['sheet'] not in {name for name, _ in sheets}:
        raise ValueError(f"研发收入表缺少工作表：{layout['sheet']}")
    for sheet_name, rows in sheets:
        if layout['sheet'] is not None and sheet_name != layout['sheet']:
            continue
        names = layout['columns']
        if layout['header_row'] is not None:
            header = layout['header_row'] - 1
            if header >= len(rows):
                raise ValueError('研发收入表header_row超出工作表范围')
        else:
            header = next((i for i, r in enumerate(rows[:layout['header_scan_rows']])
                           if set(names.values()).issubset({str(v).strip() for v in r})), None)
        if header is None:
            continue
        if layout['column_mode'] == 'letter':
            from openpyxl.utils import column_index_from_string
            nc, fc, dc = (column_index_from_string(names[k]) - 1 for k in ('invoice_number', 'research_flag', 'invoice_date'))
        else:
            cols = [str(v).strip() for v in rows[header]]
            if any(cols.count(v) != 1 for v in names.values()):
                raise ValueError(f'研发收入表{sheet_name}表头缺少配置列或存在重复列')
            nc, fc, dc = (cols.index(names[k]) for k in ('invoice_number', 'research_flag', 'invoice_date'))
        for index, row in enumerate(rows[header + 1:], header + 2):
            row = list(row) + [None] * max(0, max(nc, fc, dc) + 1 - len(row))
            raw = row[nc]
            if raw in (None, ''):
                continue
            if not isinstance(raw, str) or not re.fullmatch(r'\d{8,20}', raw.strip()):
                raise ValueError(f'第{index}行发票号须为完整文本，避免精度丢失')
            number = raw.strip()
            flag = str(row[fc]).strip()
            if flag not in {layout['true_value'], layout['false_value']}:
                raise ValueError(f"第{index}行研发分类必须为{layout['true_value']}或{layout['false_value']}")
            dv = row[dc]
            if date_mode is not None and isinstance(dv, (float, int)):
                import xlrd
                dv = xlrd.xldate_as_datetime(dv, date_mode)
            if isinstance(dv, (date, datetime)):
                dv = dv.strftime('%Y-%m-%d')
            match = re.match(r'^(\d{4})[.年/-](\d{1,2})[.月/-](\d{1,2})', str(dv).strip())
            if not match:
                raise ValueError(f'第{index}行日期无法识别')
            if f'{match[1]}-{int(match[2]):02d}' != month:
                continue
            record = {'researchIncome': flag == layout['true_value'], 'researchIncomeEvidence': {'file': str(path), 'sheet': sheet_name, 'row': index, 'invoiceNumber': number}}
            if number in result and result[number]['researchIncome'] != record['researchIncome']:
                raise ValueError(f'研发分类冲突：{number}')
            result[number] = record
    if not result:
        raise ValueError(f'研发收入表没有{month}有效分类')
    return result


def apply_research_income(sales_map: dict, path: Path, month: str, *, layout: dict | None = None) -> dict:
    evidence = load_research_income(path, month, layout=layout)
    missing = sorted(set(sales_map) - set(evidence))
    if missing:
        raise ValueError('研发收入表缺少发票分类，禁止猜测：' + ', '.join(missing))
    for number, values in sales_map.items():
        values.update(evidence[number])
    return evidence
