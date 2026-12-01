# KingdeeReceiptUploader 操作手册

企业发票、银行回单的 OCR、业务分类、凭证生成、账无忧上传与结果审计。

本手册依据当前源码整理。项目文件夹可以叫 `KingdeeZwyReceiptUploader`，Python 包名及模块命令始终为 `KingdeeReceiptUploader`。以下命令默认在项目根目录执行。示例公司、月份、银行科目和列号必须按实际资料调整。

**`run` 不是预览命令。业务 `stage` 为 `send` 或 `all` 时，会执行真实上传。普通自动批次重复运行可能重复记账。**

## 目录

1. [功能与流程](#1-功能与流程)
2. [安装与启动](#2-安装与启动)
3. [登录与账套](#3-登录与账套)
4. [新公司与新月份](#4-新公司与新月份)
5. [资料命名与目录](#5-资料命名与目录)
6. [配置与执行阶段](#6-配置与执行阶段)
7. [用途确认表](#7-用途确认表)
8. [研发收入表](#8-研发收入表)
9. [银行配置与附件](#9-银行配置与附件)
10. [模板与模型](#10-模板与模型)
11. [每月操作步骤](#11-每月操作步骤)
12. [人工复核](#12-人工复核)
13. [提交清单与结果报告](#13-提交清单与结果报告)
14. [命令速查](#14-命令速查)
15. [常见问题与恢复](#15-常见问题与恢复)
16. [数据保存与开发维护](#16-数据保存与开发维护)

## 1. 功能与流程

支持销售 `sales`、采购 `purchase`、银行 `bank` 的处理链。`misc` 保留配置和目录，但当前正式提交入口禁止 `misc/all` 作为混合上传来源；不要将其当作已完成的杂项自动记账功能。

典型流程：

```text
原始PDF / Excel
  → 输入范围筛选、银行回单裁剪
  → OCR、流水或发票映射
  → 现有科目与辅助核算核对
  → 确定性规则 / 模型选择公司专用模板
  → 分录生成、金额和科目校验
  → PDF绑定检查
  → 冻结提交清单
  → 保存凭证、绑定附件、远端回查
  → 统一结果Excel、异常依据、原始PDF压缩包
```

分析缺失、低置信度或业务依据不足的单据不自动进入最终提交；合格单据可以继续。真实上传发生错误或结果不明时，串行批次停止后续上传，不能据此推定失败的那张在远端一定不存在。

`dataset` 是资料公司；`target` 是配置的目标账套。公司身份、目标账套和月份共同决定工作区，模板中的辅助核算 ID 不能跨账套照搬。

## 2. 安装与启动

### 2.1 环境

- Python 3.10 或以上；OCR 等依赖还需与操作系统及 Python 版本兼容。
- Windows 或 Linux。
- 登录、读取账套及提交需要访问账无忧。
- 使用云端模型时需要模型接口访问权限及密钥；本地 OCR 本身不等于整个流程离线。

Windows PowerShell 首次安装：

```powershell
py -m venv .auto
.\.auto\Scripts\python.exe -m pip install -r requirements.txt
.\.auto\Scripts\python.exe -m pip install -e '.[discovery]'
.\.auto\Scripts\python.exe -m playwright install chromium
```

`requirements.txt` 包含锁定的运行和 OCR 依赖；`discovery` 安装登录所需组件。只在配置不存在时创建本地配置，避免覆盖已有账号：

```powershell
if (!(Test-Path config/app.json)) { Copy-Item config/app.example.json config/app.json }
if (!(Test-Path config/kdzwy.json)) { Copy-Item config/kdzwy.example.json config/kdzwy.json }
```

Linux 对应使用：

```bash
python3 -m venv .auto
.auto/bin/python -m pip install -r requirements.txt
.auto/bin/python -m pip install -e '.[discovery]'
.auto/bin/python -m playwright install chromium
bash scripts/linux/start.sh --help
```

Linux 浏览器依赖需按主机环境安装。启动器只选择 Python、分派命令，不负责自动安装依赖。

### 2.2 启动入口

```powershell
.\scripts\win\start.bat
```

也可用 `scripts/win/start.ps1`；PowerShell 限制脚本执行时可直接使用 BAT。Linux 使用 `bash scripts/linux/start.sh`。

Python 选择顺序：`PYTHON_EXE` → `.venv` → `.auto` → 系统 Python。机器上同时存在多个环境时，确认实际使用的环境已安装依赖。

安装项目后，也能运行 `kingdee-receipts` 或 `python -m KingdeeReceiptUploader`。项目外使用时设置 `KDZWY_PROJECT_ROOT` 指向包含 `config/` 的项目目录。

## 3. 登录与账套

编辑本地 `config/kdzwy.json`，格式示例：

```json
{
  "version": 1,
  "accounts": [
    {
      "key": "account_1",
      "name": "主账号",
      "enabled": true,
      "username": "填写用户名",
      "password": "填写密码"
    }
  ]
}
```

首次登录或会话失效时可能使用 Playwright 完成登录；有效会话可以直接复用并通过 HTTP 访问账套，因此没有出现浏览器窗口不代表登录失败。需要人工验证码时可运行：

```powershell
.\scripts\win\start.bat login --headed
```

启动后的 `kdzwy>` 控制台支持：

```text
list
login
discover
status
help
quit
```

`list` 显示当前公司列表；`discover` 重新发现账套；`login` 检查或刷新会话。注册表位于 `runtime/registry/accountbooks.json`，会话位于 `runtime/http_sessions/`，由程序维护。启动和发现公司不会自行上传凭证。

## 4. 新公司与新月份

在交互控制台使用资料公司和测试账套 ID 初始化，例如：

```text
month 21726397 2026-09 23354453
```

**当前 `month` 实现要求 dataset 与 target 的 ID 不同。** 先指定独立目标账套；正式写入资料公司自己的账套时，修改 `defaults.upload_to_dataset_enabled`，见第 11 节。

控制台的公司选择器支持已发现的公司 ID、key 或名称。直接命令行的 `run` 则要求 `config/companies/` 中的完整配置文件名，不含 `.json`，例如：

```powershell
.\scripts\win\start.bat run 'company_21726397_智轻云(上海)科技有限公司' 2026-09
```

初始化会生成或复用：

```text
config/companies/company_<id>_<公司名>.json
templates/company_<id>/
runtime/data/inbox/company_<id>_<公司名>/<YYYY-MM>/project.json
runtime/data/inbox/company_<id>_<公司名>/<YYYY-MM>/project.options.md
```

新公司模板来自配置的基础模板。复制完成不代表科目和业务已适配；应核对该公司的历史分录、现有科目、辅助核算及模板。`project.options.md` 列出当前生成器的字段、可选值和说明，不参与运行。

## 5. 资料命名与目录

```text
runtime/data/inbox/company_<id>_<公司名>/<YYYY-MM>/
├── project.json
├── project.options.md
└── input/
    ├── usage_confirmation.xlsx
    ├── research_income.xls
    ├── sales/                  # 销项发票PDF
    ├── purchase/               # 进项发票PDF
    ├── bank/
    │   ├── jiansheyinhang.pdf
    │   ├── jiansheyinhang.xls
    │   ├── zhaoshangyinhang.pdf
    │   └── zhaoshangyinhang.xlsx
    └── misc/
```

- 发票 ZIP 先解压，再将原始 PDF 放入对应业务目录；保留带完整发票号码的文件名。
- 用途表与研发收入表都直接位于 `input/`，与 `sales/`、`purchase/` 平级。
- 银行文件基础名必须对应 bank key；流水支持项目解析器接受的 `.xls/.xlsx`。
- 月份目录存在不代表启用业务，是否执行取决于 `sources.<source>.enabled`。
- 不把 OCR、生成凭证或异常副本放回原始输入目录。

## 6. 配置与执行阶段

### 6.1 配置分工

| 文件 | 维护内容 |
|---|---|
| `config/kdzwy.json` | 本地登录账号 |
| `config/app.json` | HTTP接口等技术配置 |
| `config/pipeline.defaults.json` | 模型接口、OCR与模型并发 |
| `config/companies/*.json` | 资料公司身份、共享模板公司 |
| `templates/company_<id>/` | 公司业务模板及提示词 |
| 月份 `project.json` | 当月输入、目标账套、业务开关、银行规则 |
| 月份 `project.options.md` | 当前可选配置说明 |
| `config/input.defaults.example.json` | 用途表、研发收入表的详细输入示例 |

公司配置当前为 version 3，月份配置为 version 8；使用初始化生成的配置，不从旧文档复制整份配置覆盖。未知字段可能被严格校验拒绝。

通用参数按技术默认 → 月份 `defaults` → 来源级直接覆盖 → 维护命令临时覆盖解析。来源中已显式写出的同名值可能覆盖 `defaults`。输入表配置统一维护在 `input`。

### 6.2 业务开关

以下是合并进现有 `project.json` 的片段，不是完整配置：

```json
{
  "defaults": {
    "upload_to_dataset_enabled": false,
    "analysis_validation": "strict",
    "purpose": "production"
  },
  "sources": {
    "sales": {"enabled": true, "stage": "ocr"},
    "purchase": {"enabled": true, "stage": "ocr"},
    "bank": {"enabled": false, "stage": "ocr"},
    "misc": {"enabled": false, "stage": "ocr"}
  }
}
```

银行启用前必须补齐银行和流水列配置。`purpose` 不代替 `stage`，也不是保证“不上传”的总开关。

### 6.3 stage

| 值 | 操作 | 是否上传凭证 |
|---|---|---|
| `ocr` | 识别原始资料；银行包括裁剪和流水匹配 | 否 |
| `match` | 仅银行：复用OCR重新匹配流水 | 否 |
| `llm` | 使用OCR/映射进行模板分析 | 否 |
| `prepare` | 复用分析生成receipt并校验 | 否 |
| `verify` | 仅银行：检查待提交PDF绑定 | 否 |
| `send` | 校验已有或可复用分析产物，准备并提交 | 是 |
| `all` | 完整处理链，包括最终提交 | 是 |

月份 `stage` 只使用上述值；`analysis-only`、`confirm` 是内部模式，不要填入月份 stage。分析阶段可能读取远端目录；`auxiliary_create_missing=true` 时也可能新增缺失辅助对象，所以“不上传凭证”不等于完全不写远端。

## 7. 用途确认表

`input.usage_confirmation_enabled` 控制是否使用用途确认表筛选采购。启用时读取指定表及列，保留勾选且具有原始 PDF 的记录；未勾选或不在范围内的单据列为排除。关闭时不用该表筛选，以实际采购 PDF 为输入范围，仍执行 OCR、模板及分录校验。

**关闭开关不等于可以把全部票据自动抵扣。** 当前无用途表分支使用对应的采购 OCR/金额规则，启用前应确认适合公司的记账口径；不能通过关闭开关绕过用途或抵扣争议。

完整示例：

```json
{
  "usage_confirmation_enabled": true,
  "usage_filename": "usage_confirmation.xlsx",
  "usage_column": "C",
  "usage_confirmation_layout": {
    "sheet": "sheet1",
    "header_row": 1,
    "selected_value": "是",
    "columns": {
      "selected": "B",
      "invoice_number": "C",
      "invoice_date": "F",
      "net_amount": "G",
      "invoice_tax": "H",
      "deductible_tax": "I",
      "supplier_name": "K"
    }
  }
}
```

将这些字段放进 `project.json.input`。

| 字段 | 含义 |
|---|---|
| `usage_filename` | `input/` 下的实际文件名 |
| `usage_column` | 兼容的发票号范围列；建议与 `invoice_number` 保持一致，不是是否勾选列 |
| `sheet` | 工作表真实名称，不能凭印象填写 |
| `header_row` | 表头行号，从1开始 |
| `selected_value` | 勾选列中表示选中的文本 |
| `selected` | 是否勾选列 |
| `invoice_number` | 完整发票号列，建议Excel按文本保存 |
| `invoice_date` | 开票日期列 |
| `net_amount` | 不含税金额列 |
| `invoice_tax` | 票面税额列 |
| `deductible_tax` | 有效抵扣税额列 |
| `supplier_name` | 销售方/供应商名称列 |

列号必须是大写 Excel 列字母，各字段不能重复使用同一列。用途表金额映射区分票面税额和有效抵扣税额，不应把两者混成一个字段。新配置统一使用 `input` 下的开关，不再同时维护旧的 `sources.purchase.usage_confirmation_enabled`。

## 8. 研发收入表

研发收入表用于按发票号码提供销售收入“是/否研发”分类证据，不能替代模板或发票。支持 `.xls`、`.xlsx`；文件放在 `input/` 下。

```json
{
  "research_income_matching_enabled": true,
  "research_income_filename": "research_income.xls",
  "research_income_layout": {
    "sheet": null,
    "header_row": null,
    "header_scan_rows": 20,
    "column_mode": "header",
    "columns": {
      "invoice_number": "发票号",
      "invoice_date": "开票日期",
      "research_flag": "是否研发收入"
    },
    "true_value": "是",
    "false_value": "否"
  }
}
```

以上同样属于 `project.json.input`，与用途表字段平级。

- `sheet=null`、`header_row=null`：按解析器自动发现工作表/表头；`header_scan_rows` 控制表头扫描行数。
- `column_mode=header`：`columns` 填实际表头文字。
- `column_mode=letter`：`columns` 填大写列字母，同时必须明确 `header_row`。
- `true_value/false_value`：分别对应“研发/非研发”的实际文本，不能相同。
- 开关为 false：不使用该文件参与分类；true：需保证文件、发票号、月份和分类完整。

缺分类、重复冲突或日期异常应查看异常依据，不可把缺失分类自动当成“否”。关闭该开关也不会自动确定其他收入类型。

## 9. 银行配置与附件

### 9.1 单银行示例

以下片段放入 `sources.bank`，列号仅用于说明：

```json
{
  "enabled": true,
  "stage": "ocr",
  "banks": {
    "zhaoshangyinhang": {
      "enabled": true,
      "bank_account_number": "100204",
      "split": {
        "parts_per_page": 3,
        "filename_index_length": 15,
        "filename_index_prefix": "C"
      }
    }
  },
  "statement_columns": {
    "zhaoshangyinhang": {
      "index_column": "L",
      "bank_debit_column": "H",
      "bank_credit_column": "I",
      "counterparty_name_column": "T",
      "remark_column": "K"
    }
  },
  "remark_exception": ["增值税缴税", "社保缴税", "公积金", "个税缴税", "跳过"]
}
```

| 配置 | 设置依据 |
|---|---|
| bank key | 与PDF、流水基础文件名一致；两处银行key一致 |
| `bank_account_number` | 当前目标账套已有银行存款明细科目编号 |
| `parts_per_page` | 实际每页回单数量/布局 |
| `filename_index_length`、`filename_index_prefix` | 回单流水号提取规则，按银行样本配置 |
| `index_column` | 与回单索引匹配的流水列 |
| `bank_debit_column` | 银行借方金额，对应我方贷方、现金流出 |
| `bank_credit_column` | 银行贷方金额，对应我方借方、现金流入 |
| `counterparty_name_column` | 对方户名列 |
| `remark_column` | 用途/摘要/备注列 |

启用的银行不能留空必需列。流水号应保持文本；程序不会替用户统一删除 `67-` 等前缀，需要整理时在原始表中明确处理并保留备份。同号记录不单凭流水号判为重复，需结合金额、方向及独立记录匹配；手续费和付款不应因同号自动合并成一张凭证。

备注例外按配置进行模糊匹配，命中后单独处理。上述税费关键词是例子，不代表每家公司必须排除。当前流程日志标注对象名单排除已停用，不要依靠旧文档中的名称名单当作有效筛选开关。

内部转账还须满足银行贷方金额/流入方向及备注规则；`内部转账100204` 中的科目号动态解析，不能固定写死。退款、手续费、利息、股东借款及人员报销等采用公司专用规则、模板和现有科目，不能把一家公司的分录直接套到另一家。

### 9.2 PDF绑定与verify

银行无 PDF 的记录可以先分析、生成凭证，但进入最终提交的凭证必须绑定有效 PDF。

```text
generated/receipts/bank/automatic/receipt_<key>/receipt.json
generated/receipts/bank/manual/receipt_<key>/receipt.json
```

`manual` 和 `automatic` 只是分类；两边都要经过校验，合格后都可上传。补好附件不必移动目录。一个 receipt 可以显式绑定多份对应附件：

```json
{
  "attachmentFiles": [
    {"path": "C:/receipts/回单1.pdf"},
    {"path": "C:/receipts/回单2.pdf"}
  ]
}
```

写入 `receipt.json` 的 `voucher` 对象。也可以用相对 receipt 目录的文件名，不能用 `..` 越目录。补齐后在控制台运行：

```text
verify company_21726397 2026-09
```

再执行 `send`。`verify` 不调用模型、不上传。原流水备注变更时先 `match` 再 `llm`；模板或分析依据变更后不能只补一个状态字段就上传。

## 10. 模板与模型

### 10.1 公司模板

模板位于 `templates/<template_company>/sales|purchase|bank|misc/`。每个 JSON 自带 `id`、`enabled`、匹配条件、摘要、分录；`index.json` 说明目录组织。

维护原则：使用本公司历史同类业务或明确人工确认作为依据；科目与辅助核算从目标账套动态读取。1122、2202 使用客户/供应商辅助核算的账套，不能把对象另建成二级科目。`input.auxiliary_create_missing` 只控制缺失辅助对象的创建，不授权随意新增会计科目或修改核算设置。

编辑模板后先重新分析、生成并核对。细节见 [模板编辑说明](docs/TEMPLATE_EDITING.md)。

### 10.2 模型配置和数据流向

当前 `config/pipeline.defaults.json` 使用 Qwen 的 DashScope HTTPS 接口。实际模型名以该文件为准；API密钥按 `llm.api_key_env` 从环境变量读取。

```powershell
$env:DASHSCOPE_API_KEY = '填写自己的密钥'
```

模型请求可能包含 OCR 文字、交易字段、模板候选及分类上下文；使用云端 endpoint 就会发送给该服务。OCR在本机执行不代表后续模型请求不出内网。

本地 Ollama 的审计测试与正式 pipeline 不是同一个入口。**当前正式 selector 要求 HTTPS endpoint 和配置的密钥环境变量，不能仅把 endpoint 改为 `http://localhost:11434` 就宣称完成本地接入。** 若部署内网模型，需先完成与当前客户端兼容的服务及逐条模板核对。最终上传至云端账无忧仍会发送凭证及其附件。

降低 `ocr_workers`、`llm_workers` 可以减少并发压力；改模型、提示词或模板后核对缓存是否仍有效。不要把测试程序的选择结果伪装成正式模型输出。

## 11. 每月操作步骤

1. 启动、登录并用 `list` 确认公司。
2. 用 `month` 创建本月配置和输入目录。
3. 放入原始 PDF、银行流水、可选用途表及研发收入表。
4. 核对 `dataset`、`target`、输入表列、银行科目和公司模板；开启需要处理的业务，其他业务关闭。
5. 初次使用按 `ocr → llm → prepare` 分阶段运行；银行修改流水后可插入 `match`。
6. 阅读分析异常、生成分录和 PDF 绑定报告；有明确人工决定的记录走第12节。
7. 确认可提交范围后设为 `send`，或在已验证的业务中使用 `all`；运行命令。
8. 查看提交清单、最终四类结果及未完成原始 PDF 压缩包。

交互控制台示例：

```text
run company_21726397 2026-09
```

每次执行使用当前 `project.json`，不会因刚才运行过OCR就自动替你把stage改为llm。

### 测试转正式

- `defaults.upload_to_dataset_enabled=false`：资料公司 → `target`。
- `defaults.upload_to_dataset_enabled=true`：资料公司 → 资料公司自己的账套。

保留原 `target` 作为可复用分析的来源线索，打开开关后，将需要提交的来源设为 `send`。程序尝试复用同月已有 OCR 和模板选择，使用当前目标账套重建分录与辅助核算，仍会校验金额、模板及业务依据。不能保证原分析不合格的单据因切换账套而变得合格。

执行前检查控制台 `资料公司 → 目标账套 | 月份`。测试工作区、正式工作区不同，不能直接把测试账套的 accountId、supplierId、customerId 复制过去。

## 12. 人工复核

正式人工复核独立记录确认人、理由、依据及原始分录快照，不修改原始 OCR 或模型置信度。没有生成 receipt 的记录，先根据明确业务事实编制完整草稿；程序不会猜测税额、抵扣或结算对象。

PowerShell示例：

```powershell
$workspace = 'C:/项目目录/runtime/workspaces/account_1/company_21726397/2026-09'
$draft = 'C:/待复核草稿/receipt.json'
.\scripts\win\start.bat review prepare --workspace $workspace --source purchase --receipt $draft --debit 1405 --reason '用户明确确认：计入库存商品'
```

- `--receipt` 可重复传入多张完整草稿。
- `--evidence` 可重复传入合同、历史分录报告等依据文件。
- `--debit` 仅替换唯一业务借方科目；不改税额和贷方结算。多个业务借方需先逐条编辑草稿。
- 准备阶段查询现有科目和辅助核算，不创建科目、不提交凭证。

用输出的复核路径执行：

```powershell
$review = 'C:/实际工作区/reviews/实际复核ID/review.json'
.\scripts\win\start.bat review show $review
.\scripts\win\start.bat review approve $review --actor '实际确认人'
.\scripts\win\start.bat review send $review --confirm
```

`show` 查看冻结分录；`approve` 记录确认；只有 `send --confirm` 执行真实提交。确认人字段是操作记录，不是身份认证或电子签章。

内容、依据或 PDF 变化必须重新准备复核。同一人工复核批次只允许执行一次，中断后先核对远端再为剩余记录新建复核；不能删除执行标记盲目重传。完整说明见 [人工复核与结果报告](docs/submission-review-results.md)。

## 13. 提交清单与结果报告

### 13.1 上传前清单

自动批次不增加交互确认，在保存第一张凭证前生成：

```text
<工作区>/reports/submissions/<batchId>/
├── manifest.json
├── manifest.sha256.json
├── manifest.xlsx
├── result.json
├── result.xlsx
└── uncompleted_pdfs.zip
```

清单明确目标公司、DBID、月份、逐张分录、PDF及文件指纹。开始提交前检查全部文件，处理每张时再次检查该张；清单、配置、分录、附件或目标变化会阻止提交。需要先停下来审核时用 `prepare` 或人工复核入口，不要使用 `all` 期待交互暂停。

### 13.2 四类结果

| 分类 | 含义 |
|---|---|
| 成功 | 本地记录了提交及远端回查成功 |
| 排除 | 用途确认、输入范围或明确规则筛选排除 |
| 待人工 | 依据不足、分析未通过、未提交或前序失败尚未执行 |
| 失败 | 上传错误、结果不明、校验失败、锁冲突或中断等 |

人工处理成功可覆盖同一单据旧的模型异常分类，但原始依据仍保留。结果是本地事件汇总，不是一次新的远端盘点；远端手动删除凭证不会自动改写历史成功记录。

`uncompleted_pdfs.zip` 打包排除、待人工、失败记录关联的原始 PDF，包含 `package_manifest.json`；缺少文件会注明原因，不生成空 PDF。相同文件只存一份，同号不同业务仍可分别列在报告中。

每个业务结束或异常退出也生成工作区汇总，位于 `reports/results/<时间>/`；原有详细审计位于 `reports/upload_audit/`。单独离线重新导出：

```powershell
.\scripts\win\start.bat results $workspace
```

### 13.3 常见产物

| 工作区内路径 | 内容 |
|---|---|
| `generated/ocr/<source>/` | OCR及 `template_analysis.json` |
| `generated/maps/<source>/` | 业务映射、异常台账、提交前检查 |
| `generated/receipts/<source>/` | 最终receipt草稿或待上传凭证 |
| `generated/bank_receipts/` | 裁剪的银行原始回单 |
| `generated/bank_exceptions/` | 银行技术异常副本 |
| `generated/bank_exception/` | 旧版银行本次未确认上传PDF清单；与统一结果范围不同 |
| `reviews/` | 人工草稿、确认及执行记录 |
| `reports/submissions/` | 每批冻结清单及结果 |
| `reports/results/` | 工作区汇总及PDF包 |
| `reports/upload_audit/` | 详细事件与历史审计Excel |
| `state/<source>/` | 运行配置与阶段状态 |
| `processing/uploads/` | 上传处理中间状态 |
| `logs/` | 各阶段日志与完整控制台记录 |

## 14. 命令速查

下列命令行参数 `COMPANY_CONFIG` 指 `config/companies/` 下完整文件名，不含 `.json`。Windows前缀为 `.\scripts\win\start.bat`；Linux替换为 `bash scripts/linux/start.sh`。

| 参数 | 用途 |
|---|---|
| `--help` | 查看分派帮助，不登录 |
| 无参数 | 登录/发现并进入控制台 |
| `login [--headed]` | 检查或刷新会话 |
| `discover` | 重新发现账套 |
| `month DATASET YYYY-MM TARGET` | 初始化月份；资料公司选择器按初始化命令解析 |
| `run COMPANY_CONFIG YYYY-MM` | 按月份stage执行，允许真实上传 |
| `bank COMPANY_CONFIG YYYY-MM` | 银行业务专用入口；不主动附加上传授权 |
| `verify COMPANY_CONFIG YYYY-MM` | 检查银行待提交凭证/PDF |
| `exceptions COMPANY_CONFIG YYYY-MM` | 查看银行例外 |
| `unmatched COMPANY_CONFIG YYYY-MM` | 查看普通未匹配银行记录 |
| `report COMPANY_CONFIG YYYY-MM [SOURCE]` | 简明模板分析报告 |
| `status` | 查看本地状态 |
| `confirm-one COMPANY_CONFIG YYYY-MM` | 交互确认，限制提交数量为1 |
| `confirm-all COMPANY_CONFIG YYYY-MM` | 交互确认，按配置执行；不是自动将所有stage改为send |
| `reset-upload-state COMPANY_CONFIG YYYY-MM [SOURCE]` | 维护性清理本地上传断点，不删除远端凭证 |
| `create-company --name "准确公司名"` | 创建公司配置和模板 |
| `test-read-apis --help` | 查看只读接口诊断用法 |
| `receipts --help` | 底层receipt批处理参数 |
| `review --help` | 人工复核子命令 |
| `results WORKSPACE` | 离线导出统一结果和PDF包 |

`confirm-one` 的限制会传给任务流程，多来源启用时不能把它理解为整个公司的全局只上传一张；单张验证前只开启要测试的来源。

交互控制台只提供 `list/login/discover/month/run/bank/exceptions/unmatched/verify/status/review/results/help/quit` 等已列出的入口。`report`、`confirm-*` 等使用外部命令行。含空格参数加引号；控制台传Windows路径建议用正斜杠。`verify` 必须带公司和月份，单独输入不会自动判断当前月份。

## 15. 常见问题与恢复

| 现象 | 检查与处理 |
|---|---|
| 未出现Playwright窗口 | 会话可能已复用；看登录结果和目标账套，不以弹窗判断 |
| HTTP 302 / 登录跳转 | 重新登录对应账套，再运行原阶段 |
| 开始分析后长时间没有结果 | 看完整日志、模型请求和进程；不要并发再启动相同月份 |
| 缺少已批准分析 | 检查目标工作区、stage及可复用测试分析；先llm再prepare/send |
| 低置信度或模板为空 | 查看分析理由，补模板/业务依据后重分析；明确人工决定走review |
| 研发收入缺是/否 | 检查表路径、工作表、表头/列、完整发票号和月份；不把缺值当“否” |
| 用途表没有筛选或全部排除 | 检查input开关、sheet、selected列/值、invoice_number列及PDF名称 |
| 模板金额来源不存在 | 检查对应sales_map/purchase_map与OCR，不能手动填状态为成功 |
| waiting_for_pdf_binding / Exit code 4 | 按verify报告补 `voucher.attachmentFiles`，重新verify后send |
| 科目或辅助核算缺失 | 核对当前账套目录；允许时创建辅助对象，科目及核算方式不能猜测 |
| WinError 5 拒绝访问 | 检查文件占用、只读属性、目录权限及同批并发进程；先核对远端是否已保存 |
| usedAttachments未确认 | 检查远端凭证及附件绑定；接口返回ID不等于完整成功 |
| 历史凭证HTTP 400 / 远端查不到 | 核对公司、DBID、月份和远端删除情况，不把400直接当成“未保存” |
| 全部进入exceptions、0张可提交 | 看逐条分析与用途依据；业务完成提示不表示上传成功 |
| 报告导出失败 | 原始事件仍应保留；修复目录权限后运行results，不因此重传 |
| 人工复核execution.started已存在 | 该批已执行或中断，先核对远端，再为未完成记录新建复核 |

普通自动提交按“新凭证”运行，没有跨次重跑防重保证。中断、异常、远端删除等情况，先依据提交清单和回查事件核对已完成范围，再处理剩余记录。不要用清空整个 `runtime/` 或删除所有日志来解决单张异常。

修改对象与重跑范围：原始PDF变化重跑OCR；银行流水备注变化先match；模板/提示词变化重跑llm；仅补PDF先verify；仅重新查看结果用results。

## 16. 数据保存与开发维护

根目录保留源码、稳定配置、模板和文档；运行数据统一进入 `runtime/`。跨主体工作区一般为：

```text
runtime/workspaces/<账号>/<目标账套>/from_<资料公司>/<YYYY-MM>/
```

同主体一般为：

```text
runtime/workspaces/<账号>/<资料公司>/<YYYY-MM>/
```

原始资料、月份配置、公司模板、人工复核记录、提交清单和审计报告应一起备份。登录密码、会话Cookie、API密钥不放进公开仓库或交付压缩包。原始PDF包本身包含业务数据，只提供给指定接收方。

旧 `datasets.json`、`month.conf`、`config/accountbooks.json` 和旧项目布局不作为当前配置入口。迁移旧runtime前先备份，并检查 `scripts/maintenance/consolidate_runtime.py` 的适用范围；不要对已经迁移的数据重复盲迁。

开发环境及离线测试：

```powershell
.\.auto\Scripts\python.exe -m pip install -e '.[dev]'
.\.auto\Scripts\python.exe -m pytest -q
.\.auto\Scripts\python.exe -m pytest tests/test_submission_review_results.py tests/test_sequential_upload.py tests/test_upload_recovery.py tests/test_upload_audit_report.py -q
.\.auto\Scripts\python.exe -m ruff check KingdeeReceiptUploader tests
```

真实接口诊断与实际上传应单独执行，不能将测试通过等同于远端凭证已入账。

深入参考：[架构](docs/ARCHITECTURE.md)、[模板编辑](docs/TEMPLATE_EDITING.md)、[人工复核与报告](docs/submission-review-results.md)、[审计报告](docs/upload_audit_report.md)、[质量与恢复](docs/QUALITY_AND_RECOVERY.md)。历史文档含旧阶段及配置约定时，以当前源码、当月生成的 `project.options.md` 和本手册为准。Excel财务看板属于独立的 DataAnalyser 项目，不在本项目命令中启动。
