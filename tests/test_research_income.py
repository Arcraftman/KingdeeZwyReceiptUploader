import json
import pytest
from openpyxl import Workbook
from KingdeeReceiptUploader.research_income import apply_research_income
from KingdeeReceiptUploader.month_config import MonthConfig
from KingdeeReceiptUploader.preload_items import preload_items
from KingdeeReceiptUploader.ocr.rules import _rule_candidates
from KingdeeReceiptUploader.ocr.models import OcrArtifact
from test_bank_preload_items import FakeApi


def test_unified_usage_switch_and_legacy_fallback():
    values = {'usage_filename': 'usage_confirmation.xlsx', 'usage_column': 'E'}
    assert MonthConfig.from_mapping('company_21726397', '2026-09', values).usage_confirmation_enabled is None
    for enabled in (True, False):
        config = MonthConfig.from_mapping('company_21726397', '2026-09', {**values, 'usage_confirmation_enabled': enabled})
        assert config.usage_confirmation_enabled is enabled
    with pytest.raises(ValueError, match='布尔值'):
        MonthConfig.from_mapping('company_21726397', '2026-09', {**values, 'usage_confirmation_enabled': 'false'})


def test_exact_flags_and_missing_invoice(tmp_path):
    w=Workbook();s=w.active;s.title='2026.6月'
    s.append(['开票日期','发票号','是否研发收入'])
    s.append(['2026.9.2','26312000005557655656','是'])
    s.append(['2026.9.3','26312000005580654961','否'])
    p=tmp_path/'research_income.xlsx';w.save(p)
    records={'26312000005557655656':{},'26312000005580654961':{}}
    apply_research_income(records,p,'2026-09')
    assert records['26312000005557655656']['researchIncome'] is True
    assert records['26312000005580654961']['researchIncome'] is False
    with pytest.raises(ValueError,match='缺少发票分类'):
        apply_research_income({'missing':{}},p,'2026-09')
    s.append(['2026.9.2','26312000005557655656','否']);w.save(p)
    with pytest.raises(ValueError,match='冲突'):
        apply_research_income(records,p,'2026-09')


@pytest.mark.parametrize('flag,expected', [(True,['研发收入']),(False,['项目收入','销售商品收入'])])
def test_flag_constrains_candidates_without_guessing_nonresearch(tmp_path,flag,expected):
    p=tmp_path/'ocr.json';p.write_text(json.dumps({'fields':{}}))
    a=OcrArtifact(invoice_code='test',source_pdf=tmp_path/'test.pdf',source_folder='sales',source_side='sales',output_dir=tmp_path,text_path=tmp_path/'ocr.txt',metadata_path=p,text='项目收入 销售商品收入',engine='test',status='success')
    candidates=[{'path':b,'businessType':b,'matchRules':{'anyKeywords':[b]}} for b in ['研发收入','项目收入','销售商品收入']]
    selected,_=_rule_candidates(candidates,a,{'researchIncome':flag})
    assert set(i['businessType'] for i in selected).issubset(set(expected))
    assert selected


def test_existing_only_never_creates_auxiliary(tmp_path):
    c=MonthConfig.from_mapping('company_21726397','2026-09',{'usage_filename':'usage_confirmation.xlsx','usage_column':'E','research_income_matching_enabled':True,'auxiliary_create_missing':False})
    api=FakeApi()
    result=preload_items(api,tmp_path,c,create_missing=c.auxiliary_create_missing,wanted_items={5:['缺失供应商']})
    assert not api.created and result.resolve(5,'缺失供应商') is None


def test_custom_layout_sheet_columns_values_and_date(tmp_path):
    from datetime import datetime
    from KingdeeReceiptUploader.research_income import load_research_income
    w = Workbook(); w.active.title = '忽略'
    s = w.create_sheet('分类'); s.append(['说明']); s.append(['类别', '编号', '日期'])
    s.append(['Y', '26312000000000000001', datetime(2026, 9, 3)])
    s.append(['N', '26312000000000000002', datetime(2026, 8, 3)])
    path = tmp_path/'research.xlsx'; w.save(path)
    layout = {'sheet': '分类', 'header_row': 2, 'column_mode': 'letter',
              'columns': {'invoice_number': 'B', 'invoice_date': 'C', 'research_flag': 'A'},
              'true_value': 'Y', 'false_value': 'N'}
    result = load_research_income(path, '2026-09', layout=layout)
    assert list(result) == ['26312000000000000001']
    assert result['26312000000000000001']['researchIncome'] is True
    assert result['26312000000000000001']['researchIncomeEvidence']['sheet'] == '分类'
    with pytest.raises(ValueError, match='缺少工作表'):
        load_research_income(path, '2026-09', layout={**layout, 'sheet': '不存在'})
    with pytest.raises(ValueError, match='header_row'):
        load_research_income(path, '2026-09', layout={**layout, 'header_row': None})


def test_custom_header_names_and_scan_limit(tmp_path):
    from KingdeeReceiptUploader.research_income import load_research_income
    w = Workbook(); s = w.active
    s.append(['说明']); s.append(['票号', '日期', '研发'])
    s.append(['26312000000000000001', '2026-09-02', '是'])
    path = tmp_path/'research.xlsx'; w.save(path)
    layout = {'columns': {'invoice_number': '票号', 'invoice_date': '日期', 'research_flag': '研发'}, 'header_scan_rows': 2}
    assert load_research_income(path, '2026-09', layout=layout)
    with pytest.raises(ValueError, match='没有'):
        load_research_income(path, '2026-09', layout={**layout, 'header_scan_rows': 1})
