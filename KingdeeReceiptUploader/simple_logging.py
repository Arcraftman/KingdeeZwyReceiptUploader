"""Shared lightweight logging helpers for pipeline and upload scripts."""

from __future__ import annotations

import logging
import os
import re
import sys
import tempfile
import threading
from datetime import datetime
from pathlib import Path
from typing import TextIO

_active_logger: logging.Logger | None = None
_ANSI_ESCAPE = re.compile(r"\x1b\[[0-9;]*m")
_OCR_COMPLETE = re.compile(r"^OCR 阶段完成：(\d+) 有文本、(\d+) 无文本、(\d+) 异常，耗时 ([\d.]+) 秒$")
_OCR_PROGRESS = re.compile(r"^OCR 已处理 (\d+)/(\d+)：.*$")
_QWEN_PROGRESS = re.compile(r"^Qwen 分析进度：(\d+)/(\d+)$")


def console_style(value: str, ansi_color: str, stream: TextIO | None = None) -> str:
    """Color interactive output only; transcripts remove ANSI escapes."""
    target = stream or sys.stdout
    if "NO_COLOR" in os.environ or not target.isatty():
        return value
    return f"\x1b[{ansi_color}m{value}\x1b[0m"


class _ConsoleFormatter(logging.Formatter):
    """Compact milestone lines for a person watching a long-running job."""

    COLORS = {logging.INFO: "\x1b[36m", logging.WARNING: "\x1b[33m",
              logging.ERROR: "\x1b[31m", logging.CRITICAL: "\x1b[31;1m"}

    def __init__(self, *, color: bool = False) -> None:
        super().__init__()
        self.color = color

    def format(self, record: logging.LogRecord) -> str:
        message = record.getMessage()
        ocr = _OCR_COMPLETE.fullmatch(message)
        if ocr:
            successful, empty, errors, elapsed = ocr.groups()
            total = sum(map(int, (successful, empty, errors)))
            message = f"OCR  {successful}/{total} 有文本 · {empty} 无文本 · {errors} 异常 · {elapsed}s"
        elif progress := _OCR_PROGRESS.fullmatch(message):
            message = f"OCR  已处理 {progress[1]}/{progress[2]} 张"
        elif progress := _QWEN_PROGRESS.fullmatch(message):
            message = f"Qwen 已分析 {progress[1]}/{progress[2]} 张"
        symbol = "✓" if ocr else "!" if record.levelno == logging.WARNING else "×" if record.levelno >= logging.ERROR else "·"
        if self.color:
            color = self.COLORS.get(record.levelno, "\x1b[32m" if ocr else "\x1b[36m")
            symbol = f"{color}{symbol}\x1b[0m"
        if record.exc_info:
            message += "\n" + self.formatException(record.exc_info)
        return f"{self.formatTime(record, '%H:%M:%S')}  {symbol}  {message}"


class _ConciseConsoleFilter(logging.Filter):
    """Keep actionable warnings and stage totals, leaving trace detail in files."""

    MILESTONES = (
        "OCR 开始：", "OCR 已处理 ", "OCR 阶段完成",
        "Qwen 分析开始：", "Qwen 分析进度：", "Qwen 分析完成：",
        "银行 LLM 分析完成",
    )

    def filter(self, record: logging.LogRecord) -> bool:
        return record.levelno >= logging.WARNING or record.getMessage().startswith(self.MILESTONES)


class _TranscriptStream:
    def __init__(self, original: TextIO, transcript: TextIO, lock: threading.Lock) -> None:
        self.original = original
        self.transcript = transcript
        self.lock = lock
        self._kdzwy_transcript = True

    def write(self, value: str) -> int:
        with self.lock:
            written = self.original.write(value)
            self.transcript.write(_ANSI_ESCAPE.sub("", value))
            self.transcript.flush()
        return written

    def flush(self) -> None:
        with self.lock:
            self.original.flush()
            self.transcript.flush()

    def isatty(self) -> bool:
        return bool(getattr(self.original, "isatty", lambda: False)())

    @property
    def encoding(self) -> str | None:
        return getattr(self.original, "encoding", None)


def install_console_transcript(log_dir: Path, name: str) -> Path:
    """Mirror all subsequent stdout/stderr output into one UTF-8 task transcript."""
    if getattr(sys.stdout, "_kdzwy_transcript", False):
        return Path(getattr(sys.stdout, "transcript_path", log_dir))
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    preferred = Path(log_dir)
    fallback = Path(tempfile.gettempdir()) / "KingdeeReceiptUploader" / "logs"
    transcript_path: Path | None = None
    transcript: TextIO | None = None
    for candidate in (preferred, fallback):
        try:
            candidate.mkdir(parents=True, exist_ok=True)
            transcript_path = candidate / f"{name}_{timestamp}.transcript.log"
            transcript = transcript_path.open("a", encoding="utf-8", buffering=1)
            break
        except OSError:
            continue
    if transcript is None or transcript_path is None:
        return fallback / f"{name}_{timestamp}.transcript.log"
    lock = threading.Lock()
    stdout = _TranscriptStream(sys.stdout, transcript, lock)
    stderr = _TranscriptStream(sys.stderr, transcript, lock)
    stdout.transcript_path = str(transcript_path)
    stderr.transcript_path = str(transcript_path)
    sys.stdout = stdout
    sys.stderr = stderr
    return transcript_path


def configure_pipeline_logger(log_dir: Path, name: str, to_console: bool = True, concise: bool = False) -> logging.Logger:
    global _active_logger
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    logger = logging.getLogger(name)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    package_logger = logging.getLogger("KingdeeReceiptUploader")
    package_logger.setLevel(logging.INFO)
    package_logger.propagate = False
    for handler in package_logger.handlers[:]:
        if getattr(handler, "_kdzwy_owned", False):
            package_logger.removeHandler(handler)
    if _active_logger is not None and _active_logger is not logger:
        for handler in _active_logger.handlers[:]:
            if getattr(handler, "_kdzwy_owned", False):
                _active_logger.removeHandler(handler)
                handler.close()
    # A console or test runner may invoke the same command more than once in
    # one process. Replace only handlers owned by this module so each run gets
    # its own file and the current transcript stream.
    for handler in logger.handlers[:]:
        if getattr(handler, "_kdzwy_owned", False):
            logger.removeHandler(handler)
            handler.close()

    preferred_log_dir = log_dir
    fallback_log_dir = Path(tempfile.gettempdir()) / "KingdeeReceiptUploader" / "logs"
    file_path = None
    for candidate in (preferred_log_dir, fallback_log_dir):
        try:
            candidate.mkdir(parents=True, exist_ok=True)
            candidate_file = candidate / f"{name}_{timestamp}.log"
            test_handler = logging.FileHandler(candidate_file, encoding="utf-8")
            file_path = candidate_file
            file_handler = test_handler
            break
        except OSError:
            continue

    if file_path is None:
        file_handler = None
    file_fmt = logging.Formatter("%(asctime)s | %(levelname)-8s | %(name)s | %(message)s")
    if file_handler is not None:
        file_handler.setFormatter(file_fmt)
        file_handler._kdzwy_owned = True
        logger.addHandler(file_handler)

    if to_console:
        console = logging.StreamHandler(sys.stderr)
        console.setFormatter(_ConsoleFormatter(color=console.stream.isatty() and "NO_COLOR" not in os.environ))
        if concise:
            console.addFilter(_ConciseConsoleFilter())
        console._kdzwy_owned = True
        logger.addHandler(console)

    for handler in logger.handlers:
        if getattr(handler, "_kdzwy_owned", False):
            package_logger.addHandler(handler)
    _active_logger = logger

    if file_path is None and to_console:
        logger.warning("日志文件目录不可写，已降级为仅控制台日志。")

    return logger
