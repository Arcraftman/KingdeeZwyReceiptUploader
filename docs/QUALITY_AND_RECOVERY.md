# 质量检查、安装与故障恢复

这份说明对应项目的四项工程补齐：恢复测试、关键路径覆盖率、可复现与跨平台安装、明确的类型契约。正常业务配置与命令保持兼容。

## 一次执行开发检查

在仓库根目录使用 uv 0.12.17，安装 Python 3.10 或 3.13：

```bash
uv sync --locked --extra dev --python 3.13
uv run --locked --extra dev python scripts/maintenance/check_project.py
```

Linux、Windows 使用同一条 Python 检查命令，依次执行 Ruff、严格类型检查、离线测试、覆盖率报告与门槛检查、sdist / wheel 构建。任何一步失败即返回非零退出码。

HTML 报告在 `runtime/outputs/quality/coverage/index.html`，JSON 在 `runtime/outputs/quality/coverage.json`，构建产物在 `runtime/outputs/quality/dist/`。真实接口测试仍需要显式设置公司和月份，默认不联网、不登录、不上传。

## 可复现安装

`pyproject.toml` 声明直接依赖，`uv.lock` 记录解析后的版本、平台条件与文件哈希，是依赖版本的唯一来源。CI 用 `--locked`，配置与锁文件不一致时直接失败。

- 开发与离线测试：`uv sync --locked --extra dev --python 3.13`。
- 完整 OCR：`uv sync --locked --extra dev --extra ocr --python 3.13`。
- 保留旧 pip 安装方式：`python -m pip install --require-hashes -r requirements.txt`，开发清单为 `requirements-dev.txt`。这两份清单由锁文件导出，不再手工维护另一组版本。
- Python 3.10 的 OCR 额外约束为 `onnxruntime<1.24`：干净安装发现较新版本缺少 cp310 wheel，锁文件现在选择可安装的版本。3.13 使用独立的适用版本。
- `discovery` 浏览器探测功能是单独的可选依赖；Playwright 浏览器安装不属于此次离线测试范围。

更新依赖时，修改 pyproject 后执行并提交三个生成文件：

```bash
uv lock
uv export --locked --extra ocr --no-dev --no-emit-project --output-file requirements.txt
uv export --locked --extra dev --extra ocr --no-dev --no-emit-project --output-file requirements-dev.txt
```

不要删除锁文件来绕过安装错误。wheel 只包含 Python 包，业务运行仍使用仓库中的配置、模板与入口；文件夹式项目部署方式不变。

## 覆盖率门槛

行覆盖与分支覆盖分别检查，规则在 `config/quality/coverage.json`。缺少模块或函数数据同样失败，不把“没有采集到”当作通过。

| 范围 | 行覆盖下限 | 分支覆盖下限 |
| --- | ---: | ---: |
| 上传与凭证校验 workflow | 90% | 85% |
| 提交恢复日志 | 90% | 85% |
| 只读接口客户端 | 95% | 90% |
| 员工付款分类规则 | 90% | 85% |
| 模板候选规则 | 85% | 80% |
| 模板渲染和校验 | 80% | 70% |
| 银行最终凭证生成 | 75% | 60% |
| 凭证保存、附件上传和绑定 API 函数 | 100% | 100% |

API 的会话加载、身份校验和 HTTP 传输另设函数级门槛。API 整个文件仍含未充分覆盖的目录查询等方法，不能把关键函数的 100% 解释成全模块 100%。历史模块先设置经验证的下限，后续新增业务分支必须补测试，逐步提高门槛。

新增故障用例覆盖保存超时、保存/绑定时进程中断、回读失败、原子替换失败、磁盘错误、提交状态回写失败、并发提交、损坏日志、凭证/附件变化、不同账套、无效金额和模板分摊错误。原历史分录回归继续执行。

## 提交临时状态

按当前操作口径，CLI 每次真实运行都视为新的提交批次。上传过程中仍用 `<runtime-root>/processing/uploads/` 保存临时状态并使用操作系统文件锁，避免同一时刻两个进程提交同一张凭证。远端凭证和附件均回查成功后，立即删除该张凭证的临时 JSON；不再把成功结果写入 `receipt.json`、`run.jsonl` 或 `bank_attachment_uploads.jsonl`。控制台仍打印本次成功数量，详细日志仍记录运行过程。

再次运行时，旧的本地上传状态会被清理，不用历史凭证 ID 阻断本次提交；即使远端结果不明，也按新凭证继续。**这不提供跨次运行的防重保证：同一月份重复运行可能重复记账。**运行前应自行核对目标账套。银行未上传 PDF 清单只根据本次进程内确认成功绑定的附件生成，不能推断历史批次是否上传。

底层 `process_one` 未指定 `new_each_run=True` 时仍保留原有持久恢复语义，供明确需要该机制的调用方使用。生产 CLI 总是指定 `new_each_run=True`。

## 类型契约

`PipelineOptions` 为命令选项提供冻结的数据类；`StageCheckpoint` 明确阶段状态回调的参数；`UploadState` 约束阶段枚举、身份与持久化字段并执行运行时校验；`VerifiedAttachmentResult` 明确结果字段和状态值。外部 JSON 格式不变，旧配置继续读取。

Mypy strict 已覆盖 workflow、提交日志与结果契约、应用上下文与选项、应用配置、月份配置和银行纯规则共 8 个模块。其余历史模块仍允许逐步收紧，不宣称全仓库已通过严格类型检查。

## 跨平台验收

CI 矩阵为 Ubuntu / Windows × Python 3.10 / 3.13，各自安装锁定依赖并运行完整离线检查。原 Linux 月份初始化测试现在在 Windows 调用真实 `.bat`，在 Linux 调用 `.sh`，再验证 PDF 拆分、流水匹配与凭证生成；OCR/LLM 边界在该流程测试中使用替身。

另有四环境 OCR 安装/推理任务：安装完整 OCR extra，在本地合成数字图上执行真实 RapidOCR 推理，不读取业务资料。手动运行时设 `KDZWY_OCR_SMOKE=1`，执行 `python -m pytest tests/test_ocr_runtime.py -q`。

当前机器为 Linux：本地可验收两个 Python 版本与实际 OCR；Windows 的测试与 CI 已配置，但要以远端 Windows runner 的结果作为执行证据。本文不把配置存在等同于 Windows 已通过。


## 本地验收记录（2026-09-19）

Linux 的全新 Python 3.10.21 / 3.13.15 环境均通过 342 项测试和 3697 个历史分录子测试；默认跳过 34 项真实接口测试和 1 项独立 OCR 冒烟测试。两个版本的真实 OCR 冒烟分别通过，Ruff、8 模块 strict Mypy、全部覆盖率门槛、sdist / wheel 构建通过。依赖一致性检查通过。Windows 仍需等待远端 CI 实际运行。

当次行 / 分支覆盖率：workflow 91.4% / 89.8%，提交日志约 96% / 92%，只读客户端 97.5% / 91.7%，模板候选 87.5% / 81.7%，模板渲染 89.3% / 80.1%，银行最终生成 78.3% / 63.2%。精确数据以生成的 coverage.json 为准。
