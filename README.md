# KingdeeReceiptUploader

企业凭证 OCR、模板匹配与账无忧上传。

源码包位于 `KingdeeReceiptUploader`。Windows 可运行
`scripts/win/start.bat`；安装后也可使用 `kingdee-receipts` 或
`python -m KingdeeReceiptUploader`。稳定配置和模板保存在项目根目录；
月份输入、登录会话、工作区及生成报告统一保存在 `runtime/`，不打入安装包。
旧目录可运行 `python scripts/maintenance/consolidate_runtime.py` 迁移；需要改写的本地路径会先备份到 `runtime/migrations/`。

跨平台启动入口见 [统一命令说明](docs/COMMANDS.md)：Linux 使用 `scripts/linux/start.sh`，Windows 使用 `scripts/win/start.bat` 或 `start.ps1`。旧 `commands/` 启动器已移除。

当前业务操作说明已精简并迁移到 [docs/USAGE.md](docs/USAGE.md)。请以该文档为准；旧的 `datasets.json`、`month.conf`、`config/accountbooks.json` 和 `project.json` v5 及更早版本均已移除且不兼容。

Excel 财务数据看板已迁至独立项目 [DataAnalyser](../DataAnalyser/README.md)。

开发与维护说明见 [项目架构与开发约定](docs/ARCHITECTURE.md) 和 [质量检查与故障恢复](docs/QUALITY_AND_RECOVERY.md)。
