# 提交清单、人工复核与统一结果

现有 `run` 上传流程在保存第一张凭证前自动生成提交清单，不增加交互确认。清单位于工作区 `reports/submissions/<batchId>/`：

- `manifest.json`：目标公司、账套 DBID、月份、逐张完整分录、原始 PDF、配置及文件指纹。
- `manifest.xlsx`：可阅读的提交分录和目标账套表。
- `result.json` / `result.xlsx`：该次提交结果，按成功、排除、待人工、失败分类。
- `uncompleted_pdfs.zip`：该次未完成记录关联的原始 PDF，附打包清单及缺失原因。

开始提交前检查全部文件；处理每张时再次检查该张凭证和 PDF。清单、配置、分录、附件或目标账套变化会阻断提交。清单和结果是审计依据，不是远端成功的替代证明。自动运行保持原有“重复运行按新凭证提交”的行为。

## 人工复核

人工决定独立保存，不把低置信度改为高置信度，也不修改原始 OCR、模型分析及原凭证。需要完整凭证草稿（日期、金额、借贷科目、结算对象、附件），没有生成凭证的单据先依据明确的业务事实编制草稿；命令不会猜测税额、抵扣和结算对象。

在 PowerShell 中，先设置本月实际工作区（以下为示例）：

```powershell
$workspace = 'C:\Users\chqte\Documents\Codex\KingdeeZwyReceiptUploader\runtime\workspaces\account_1\company_21726397\2026-09'
$draft = '完整凭证草稿的绝对路径\receipt.json'
```

1. 准备复核：复制草稿，按现有科目和辅助核算只读查询校验，冻结提交清单。`--receipt` 可以重复指定多张，`--evidence` 可重复指定合同、历史分录报告等依据文件。

```powershell
.\.auto\Scripts\python.exe -m KingdeeReceiptUploader.command_dispatch review prepare --workspace $workspace --source purchase --receipt $draft --debit 1405 --reason '用户明确确认：这批发票计入库存商品'
```

`--debit 1405` 仅修改唯一的业务借方，不改税额、应付款或结算对象。有多个业务借方时需逐条编辑草稿后再准备。科目必须已存在，不创建科目或辅助核算。更复杂的分录直接提供完整草稿，不传 `--debit`。

2. 用上一步输出的 `review.json` 路径查看并记录确认人：

```powershell
$review = '上一步输出的review.json绝对路径'
.\.auto\Scripts\python.exe -m KingdeeReceiptUploader.command_dispatch review show $review
.\.auto\Scripts\python.exe -m KingdeeReceiptUploader.command_dispatch review approve $review --actor '实际确认人'
```

确认记录绑定理由、清单、分录和附件指纹；确认人是操作记录，不是身份认证或电子签章。依据文件变化后必须重新准备复核。

3. 明确执行提交：

```powershell
.\.auto\Scripts\python.exe -m KingdeeReceiptUploader.command_dispatch review send $review --confirm
```

实际提交仍经过金额平衡、现有科目、辅助核算、PDF 和远端回查检查。同一复核批次只允许执行一次；中断或结果不明先核对远端，不能删除执行标记后盲目重传。确需后续处理的记录另建复核批次。

## 月度统一结果

每个业务结束（包括异常退出）保留原有审计报告，并自动在工作区 `reports/results/<时间>/` 汇总各业务最新已记录结果及 PDF。可单独离线生成：

```powershell
.\.auto\Scripts\python.exe -m KingdeeReceiptUploader.command_dispatch results $workspace
```

控制台也支持 `review ...` 和 `results WORKSPACE`。Windows 路径建议使用正斜杠，并将含空格的参数加引号。

- 成功：存在提交并回查成功事件；人工确认成功覆盖同一单据旧的模型异常分类，但原始异常依据保留。
- 排除：输入或用途筛选范围外，单独列出。
- 待人工：分析未通过、未提交、前序失败未执行等。
- 失败：明确的上传错误、结果不明、锁冲突或提交中断；不推断远端一定未保存。

ZIP 包含排除、待人工、失败记录关联的 PDF；成功记录不打包。找不到原始文件时在报告及包内 `package_manifest.json` 列出缺失，不用空文件充数。银行同号不同业务按独立记录保留，多条记录共用同一 PDF 时包内只保存一份。

月度汇总依据本地审计事件，不执行远端重新盘点。人工在远端删除凭证后，本地历史成功事件不会自动得知；需单独核对远端。
