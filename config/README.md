# 配置目录

| 文件或目录 | 职责 | 是否提交 |
|---|---|---|
| `kdzwy.json` | 登录账号和密码 | 否 |
| `kdzwy.example.json` | `kdzwy.json` 安全占位示例 | 是 |
| `app.json` | 账无忧域名、超时和 User-Agent | 否 |
| `app.example.json` | `app.json` 示例 | 是 |
| `pipeline.defaults.json` | OCR/LLM 并发与模型技术参数 | 是 |
| `bank_exception.defaults.json` | 新公司、新月份首次创建时复制的通用银行特殊对象默认值 | 是 |
| `template_companies.json` | 模板公司注册表与默认基础模板 | 是 |
| `companies/` | 资料公司身份和跨月份共享模板 | 否 |

公司配置统一命名为 `company_<company_id>_<真实公司名>.json`，格式为 version 3，只允许：

```json
{
  "version": 3,
  "company_key": "company_17867515",
  "company_id": "17867515",
  "company_name": "上海微誉信息技术有限公司",
  "template_company": "weiyu"
}
```

动态账套注册表由公司发现流程写入 `runtime/registry/accountbooks.json`，不属于稳定配置。每月运行参数只写入 `runtime/data/inbox/<公司>/<YYYY-MM>/project.json` v8；其中必须同时显式声明 `dataset`、`target`，以及四个业务各自的 `enabled` 和 `stage`。purchase 可用 `usage_confirmation_enabled` 选择一般纳税人用途确认表路径或小规模实际 PDF 路径。银行主体规则写在 `sources.bank.banks`，各银行 XLSX 的列定义独立写在同级 `sources.bank.statement_columns`。

`bank_exception.defaults.json` 只在一个月份首次创建、且该月尚无 `sources.bank.exceptions` 时复制一次。目前默认名称数组只包含通用 TIPS 电子缴税对象；`pdf_keywords` 是系统识别无索引 PDF 的技术规则。之后修改全局默认不会覆盖已有月份。用户在对应月份的 `project.json` 中只需向 `sources.bank.exceptions` 数组添加流水表对手方列出现的完整名称。

本目录不再包含 `datasets.json`、`accountbooks.json`、`month.conf` 或公司级运行开关。


用途信息表详细配置见 `usage_confirmation.example.json`（仅input片段，合并使用）。每月生成的 `project.options.md` 会逐项说明工作表、表头行、勾选值、七列映射和金额计算；原表位于本月 `input/`。

研发收入与用途确认两套完整默认input片段见 `input.defaults.example.json`。新建月份会展开两套布局；既有配置保留原开关及列映射。研发收入支持按表头或列字母配置，列字母模式需指定表头行。
