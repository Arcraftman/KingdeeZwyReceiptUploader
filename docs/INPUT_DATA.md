# 原始资料目录

`runtime/data` 只保存用户提供的原始资料和月份自描述配置，不保存 OCR、映射、receipt 或日志。

标准结构：

```text
runtime/data/inbox/company_<company_id>_<真实公司名>/<YYYY-MM>/
├─ project.json                 # v8 本月 dataset、target、defaults、sources 唯一运行配置
└─ input/
   ├─ sales/
   ├─ purchase/
   ├─ bank/
   └─ misc/
```

运行 `scripts\win\start.bat`，使用 `month DATASET YYYY-MM TARGET` 创建结构。每个新月份生成独立 `project.json`，不会继承其他月份的运行开关；跨月份共享的 `template_company` 只配置在 `config/companies`。旧目录可通过 `python scripts/maintenance/consolidate_runtime.py` 迁移。
