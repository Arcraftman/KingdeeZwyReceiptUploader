import io
import logging
import sys
import uuid
import warnings

from KingdeeReceiptUploader.pipeline_runner import _suppress_missing_default_style_warning
from KingdeeReceiptUploader.simple_logging import configure_pipeline_logger, console_style, install_console_transcript


def test_console_and_transcript_include_logger_and_print(tmp_path, monkeypatch):
    stdout, stderr = io.StringIO(), io.StringIO()
    monkeypatch.setattr(sys, "stdout", stdout)
    monkeypatch.setattr(sys, "stderr", stderr)
    transcript = install_console_transcript(tmp_path, "task")
    logger = configure_pipeline_logger(tmp_path, f"test-{uuid.uuid4().hex}")
    try:
        logger.info("处理 2/196")
        logger.error("上传失败")
        logging.getLogger("KingdeeReceiptUploader.bank_receipt_ocr").warning("OCR 需复核")
        print("银行 OCR 完成")
        sys.stdout.flush()
        sys.stderr.flush()
        content = transcript.read_text(encoding="utf-8")
        assert "·  处理 2/196" in content
        assert "×  上传失败" in content
        assert content.count("!  OCR 需复核") == 1
        assert "银行 OCR 完成" in content
        assert "[INFO]" not in content
        detailed = next(p for p in tmp_path.glob("*.log") if p != transcript).read_text(encoding="utf-8")
        assert "| INFO" in detailed and "| ERROR" in detailed and "| WARNING" in detailed
    finally:
        package_logger = logging.getLogger("KingdeeReceiptUploader")
        for handler in package_logger.handlers[:]:
            if handler in logger.handlers:
                package_logger.removeHandler(handler)
        for handler in logger.handlers[:]:
            logger.removeHandler(handler)
            handler.close()
        sys.stdout.transcript.close()


def test_repeated_transcript_installation_reuses_current_file(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "stdout", io.StringIO())
    monkeypatch.setattr(sys, "stderr", io.StringIO())
    first = install_console_transcript(tmp_path, "task")
    try:
        assert install_console_transcript(tmp_path, "task") == first
        assert len(list(tmp_path.glob("*.transcript.log"))) == 1
    finally:
        sys.stdout.transcript.close()


def test_second_run_replaces_owned_handlers(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "stderr", io.StringIO())
    name = f"test-{uuid.uuid4().hex}"
    logger = configure_pipeline_logger(tmp_path / "first", name)
    first_handlers = list(logger.handlers)
    logger = configure_pipeline_logger(tmp_path / "second", name)
    try:
        assert logger.propagate is False
        assert len(logger.handlers) == 2
        assert not any(handler in logger.handlers for handler in first_handlers)
        logger.info("second run")
        assert "second run" in next((tmp_path / "second").glob("*.log")).read_text(encoding="utf-8")
    finally:
        package_logger = logging.getLogger("KingdeeReceiptUploader")
        for handler in package_logger.handlers[:]:
            if handler in logger.handlers:
                package_logger.removeHandler(handler)
        for handler in logger.handlers[:]:
            logger.removeHandler(handler)
            handler.close()


def test_concise_console_keeps_milestones_and_errors_in_full_file(tmp_path, monkeypatch):
    stderr = io.StringIO()
    monkeypatch.setattr(sys, "stderr", stderr)
    logger = configure_pipeline_logger(tmp_path, f"test-{uuid.uuid4().hex}", concise=True)
    try:
        logger.info("OCR 开始：103 张 · 2 个工作进程")
        logger.info("OCR 已处理 10/103：long-filename.pdf")
        logger.info("OCR 阶段完成：103 有文本、0 无文本、0 异常，耗时 0.6 秒")
        logger.info("Qwen 分析开始：103 张 · 2 个工作线程")
        logger.info("Qwen 分析进度：5/103")
        logger.info("Qwen 分析完成：103/103 张")
        logger.info("OCR 完成：103/103 个有效文本")
        logger.warning("需要人工处理")
        output = stderr.getvalue()
        assert "long-filename.pdf" not in output
        assert "OCR 开始：103 张" in output
        assert "OCR  已处理 10/103 张" in output
        assert "✓  OCR  103/103 有文本 · 0 无文本 · 0 异常 · 0.6s" in output
        assert "Qwen 已分析 5/103 张" in output
        assert "Qwen 分析完成：103/103 张" in output
        assert "OCR 完成：" not in output
        assert "需要人工处理" in output
        detailed = next(tmp_path.glob("*.log")).read_text(encoding="utf-8")
        assert "long-filename.pdf" in detailed
    finally:
        package_logger = logging.getLogger("KingdeeReceiptUploader")
        for handler in package_logger.handlers[:]:
            if handler in logger.handlers:
                package_logger.removeHandler(handler)
        for handler in logger.handlers[:]:
            logger.removeHandler(handler)
            handler.close()


def test_interactive_color_is_absent_from_transcript(tmp_path, monkeypatch):
    class Tty(io.StringIO):
        def isatty(self):
            return True

    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setattr(sys, "stdout", Tty())
    monkeypatch.setattr(sys, "stderr", Tty())
    transcript = install_console_transcript(tmp_path, "color")
    try:
        print(console_style("━━ 任务 1/3 ━━", "1;36"))
        assert "\x1b[" in sys.stdout.original.getvalue()
        assert "\x1b[" not in transcript.read_text(encoding="utf-8")
    finally:
        sys.stdout.transcript.close()


def test_only_openpyxl_missing_default_style_warning_is_hidden():
    with warnings.catch_warnings(record=True) as captured:
        warnings.simplefilter("always")
        _suppress_missing_default_style_warning()
        warnings.warn_explicit(
            "Workbook contains no default style, apply openpyxl's default",
            UserWarning, "stylesheet.py", 237,
            module="openpyxl.styles.stylesheet",
        )
        warnings.warn_explicit("A different workbook problem", UserWarning, "stylesheet.py", 238,
                               module="openpyxl.styles.stylesheet")
        warnings.warn_explicit("Workbook contains no default style, apply openpyxl's default",
                               UserWarning, "other.py", 1, module="another.module")
    assert len(captured) == 2
