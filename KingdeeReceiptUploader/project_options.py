"""Materialize supported month settings and document their candidate values."""
from __future__ import annotations

import copy
import json
from pathlib import Path


SHARED_FIELDS = ('analysis_validation', 'ocr_workers', 'llm_workers', 'purpose', 'only_mapped_invoices')


def complete_project_options(project: dict, technical_defaults: dict) -> dict:
    result = copy.deepcopy(project)
    defaults = result['defaults']
    for key in ('ocr_workers', 'llm_workers'):
        defaults.setdefault(key, technical_defaults.get(key, 2))
    for settings in result['sources'].values():
        for key in SHARED_FIELDS:
            settings.setdefault(key, defaults[key])
    return result


DESCRIPTIONS = {
    'version': '项目配置版本，固定为8。',
    'month': '会计月份，例如2026-08。',
    'dataset': '资料来源公司，由month命令选择。',
    'target': '上传目标账套，由month命令选择；生成时须与dataset不同。',
    'company_key': '资料公司键，例如company_17867515。',
    'company_id': '公司ID字符串，必须与所选公司一致。',
    'company_name': '公司或目标账套的完整名称。',
    'accountbook_key': '目标账套键，例如company_23354445。',
    'research_income_layout': '研发收入工作表、表头定位、列映射及是/否值的详细配置。',
    'header_scan_rows': '自动识别表头的扫描行数，默认20。',
    'column_mode': 'header按表头名称；letter按列字母。',
    'research_flag': '是否研发收入列。',
    'true_value': '研发收入匹配值，默认是。',
    'false_value': '非研发收入匹配值，默认否。',
    'input': '原始输入文件的读取配置。',
    'columns': '用途表字段到Excel列字母的映射；七个字段必填且必须使用不同列。',
    'sheet': '用途表工作表名称，必须与Excel标签完全一致；默认sheet1。',
    'header_row': '表头所在行，从1开始；数据从下一行读取，默认1。',
    'selected_value': '是否勾选列的保留值，默认“是”；单元格去掉首尾空格后精确匹配，其余行不纳入。',
    'selected': '是否勾选列，默认B；仅等于selected_value的行保留。',
    'invoice_number': '完整发票号码列，默认C；20位号码应在Excel中保存为文本，避免精度丢失。',
    'invoice_date': '开票日期列，默认F；例如2026-09-01。',
    'net_amount': '票面不含税金额列，默认G；不是价税合计。',
    'invoice_tax': '票面税额列，默认H；用于计算价税合计及不可抵扣部分。',
    'deductible_tax': '有效抵扣税额列，默认I；不得为空，无抵扣填写0；正数票须在0至票面税额之间，红字票区间反向。',
    'supplier_name': '销售方完整名称列，默认K；用于匹配供应商辅助核算。',
    'usage_filename': '采购用途确认工作簿文件名，默认usage_confirmation.xlsx。',
    'usage_confirmation_layout': '用途确认表独立布局：sheet工作表、header_row表头行、selected_value勾选值；columns指定selected、invoice_number、invoice_date、net_amount、invoice_tax、deductible_tax、supplier_name的Excel列。设置后优先于旧usage_column。',
    'usage_column': '旧格式发票号码列（不是是否勾选列），默认E；显式布局启用时以columns.invoice_number为准。',
    'research_income_filename': '研发收入明细文件名，位于本月input/，与用途确认表同级，支持xls或xlsx。',
    'research_income_matching_enabled': '按发票号匹配研发收入表。是：限定研发收入模板；否：排除研发收入，仍区分项目与商品收入。缺失或冲突禁止猜测。默认false。',
    'auxiliary_create_missing': '是否允许新增缺失辅助对象。false仅使用当前账套已有对象，缺失交人工处理；不修改科目设置。',
    'defaults': '各来源通用设置；来源级同名字段优先。',
    'sources': '四种来源的独立配置。',
    'sales': '销售发票处理。',
    'purchase': '采购发票处理。',
    'bank': '银行流水与回单处理。',
    'misc': '杂项来源，当前业务链未完成，保持关闭。',
    'enabled': 'true启用，false停用；新月份各来源默认false。银行子项开关只控制该银行。',
    'stage': 'ocr：识别与匹配；match：仅用已有OCR重新匹配银行流水；llm：仅用已有映射分析选模；prepare：生成凭证；verify：仅检查银行待上传凭证PDF绑定；send：提交已有凭证；all：完整执行并可能上传。',
    'analysis_validation': 'strict：严格校验；relaxed：宽松配置。银行固定金额、方向、科目等强制校验不因此取消。',
    'ocr_workers': 'OCR并发数，正整数；生成时继承技术配置的默认值。',
    'llm_workers': '模型分析并发数，正整数；不控制上传并发，银行上传仍逐笔串行。',
    'purpose': '任务用途标签，默认production；属于标识信息，不是上传开关。',
    'only_mapped_invoices': 'true仅处理已映射发票，false不以此限制。银行前期处理可无PDF，上传前verify要求每张待上传凭证绑定PDF。',
    'upload_to_dataset_enabled': 'false：dataset资料上传到target；true：上传到dataset自身账套。默认false，生成后手动更改。',
    'usage_confirmation_enabled': '统一配置于input。true按用途表过滤；false不读取用途表，全部采购PDF进入后续校验。默认true。sources.purchase中的同名旧字段仅供兼容，input优先。',
    'remark_exception': '备注排除关键词数组，包含匹配且忽略空白；命中流水及回单跳过bank。默认仅跳过。“跳过”即使未列入数组也生效。',
    'banks': '按bank_key配置银行；键以小写字母开头，可包含小写字母、数字、下划线和连字符。启用bank来源前至少配置并启用一家银行。',
    'statement_columns': '每家银行的流水列映射，bank_key必须与banks完全一致。',
    'bank_account_number': '当前银行的会计科目编码（数字字符串），不是银行账户号码；必须能在目标账套解析。',
    'split': '回单PDF切割与流水索引规则。',
    'parts_per_page': '每页等高切割份数，1至10。',
    'filename_index_length': '回单索引长度，6至50。',
    'filename_index_prefix': '索引字母或数字前缀，区分大小写，例如V、C或310。',
    'index_column': '流水索引所在Excel列，例如B；必须与PDF索引一致才能附加对应PDF。',
    'bank_debit_column': '银行借方金额列，例如F；表示本公司资金流出。',
    'bank_credit_column': '银行贷方金额列，例如G；表示本公司资金流入。',
    'counterparty_name_column': '交易方名称列，例如J；用于供应商、客户或个人识别。',
    'remark_column': '业务备注列，例如L；用于退款、手续费、内部转账、工资、费用报销和跳过等关键词匹配。',
}


def schema_fields(schema: dict):
    def walk(node, path):
        if '$ref' in node:
            node = schema['$defs'][node['$ref'].split('/')[-1]]
        if path:
            yield path, node
        for key, child in node.get('properties', {}).items():
            yield from walk(child, f'{path}.{key}' if path else key)
        for child in node.get('patternProperties', {}).values():
            yield from walk(child, f'{path}.<bank_key>')
    return list(walk(schema, ''))


def write_project_options(project_path: Path, schema_path: Path) -> Path:
    schema = json.loads(schema_path.read_text(encoding='utf-8'))
    lines = ['# project.json 配置字段与候选值', '',
             '此文件由month命令自动生成，供查阅；运行时只读取project.json。', '',
             '来源级同名字段覆盖defaults。生成器会展开这些字段；修改defaults后，已显式填写的来源字段不会跟随变化。重新生成保留已有值。', '',
             '模型、接口地址和API密钥环境变量配置在config/pipeline.defaults.json，不属于project.json字段。', '',
             '| 字段 | 可选值／格式 | 说明 |', '| --- | --- | --- |']
    for path, node in schema_fields(schema):
        if 'enum' in node:
            choices = ' / '.join(json.dumps(v, ensure_ascii=False) for v in node['enum'])
        elif 'const' in node:
            choices = str(node['const'])
        elif node.get('type') == 'boolean':
            choices = 'true / false'
        else:
            choices = str(node.get('type', 'object'))
            if 'pattern' in node:
                choices += '；格式 ' + node['pattern']
            if 'minimum' in node:
                choices += f"；最小 {node['minimum']}"
            if 'maximum' in node:
                choices += f"；最大 {node['maximum']}"
        description = node.get('description') or DESCRIPTIONS.get(path.split('.')[-1], '对应银行的配置项；<bank_key>替换为实际银行键。')
        if path.startswith('sources.bank.') and isinstance(node.get('type'), list) and 'null' in node['type']:
            description += ' 启用银行时须填写有效列；仅停用银行可使用null。'
        choices = choices.replace("|", "&#124;")
        lines.append(f"| `{path}` | {choices} | {description} |")
    lines += ['', '新增银行时，同时在banks和statement_columns中增加同名bank_key；生成器不会猜测科目编码或流水列。',
              '', '旧exceptions名单、remark_template_map及模型配置不是本项目JSON的有效候选项。', '']
    from .usage_layout import DEFAULT_USAGE_LAYOUT
    usage_example = {'input': {
        'usage_confirmation_enabled': True,
        'usage_filename': 'usage_confirmation.xlsx',
        'usage_column': DEFAULT_USAGE_LAYOUT['columns']['invoice_number'],
        'usage_confirmation_layout': DEFAULT_USAGE_LAYOUT,
    }}
    lines += ['', '## 用途信息表详细配置', '',
              '下面是税务导出布局的默认示例。按实际Excel修改，不能直接覆盖其他公司的不同布局。',
              '文件位于本月input/，与research_income.xls同级。以下仅展示input中的用途表字段，其他字段保留。',
              '', '```json', json.dumps(usage_example, ensure_ascii=False, indent=2), '```', '',
              '开关true：只纳入勾选值匹配且有采购PDF的发票；开关false：不读取用途表，采购PDF全部进入后续校验，并非自动通过上传。',
              '开启但文件不存在时报错，不自动扩大到全部PDF。layout为null或省略时沿用旧格式/税务表头识别；新建项目建议显式配置。',
              '金额规则：价税合计=net_amount+invoice_tax；进项税额=deductible_tax；费用或资产入账金额=net_amount+invoice_tax-deductible_tax。',
              '用途勾选用于确定范围与抵扣税额，不直接确定费用科目、部门或项目。',
              '同一发票号多行按现有逻辑累加金额；日期/供应商不一致写入异常报告。不要把重复导出的整票行当成明细行。', '']
    from .research_income import DEFAULT_RESEARCH_LAYOUT
    lines += ['', '## 研发收入详细默认配置', '', '以下字段放在input中，与用途表配置平级；文件位于本月input/。',
              '```json', json.dumps({'research_income_matching_enabled': False, 'research_income_filename': 'research_income.xls',
              'research_income_layout': DEFAULT_RESEARCH_LAYOUT}, ensure_ascii=False, indent=2), '```', '',
              '开启后按完整发票号码精确匹配，仅取当前会计月份；缺分类、无效值或同号冲突进入异常，不按供应商猜测。',
              '关闭时不读取研发收入表。false_value只代表非研发，不代表直接选择某个其他收入科目。',
              '列可按表头名称配置；若使用letter，必须同时填写header_row及三个实际列字母。20位发票号必须保存为文本。', '']
    output = project_path.with_name('project.options.md')
    output.write_text('\n'.join(lines), encoding='utf-8')
    return output
