"""Политика журналов процессов приложения: тип и место ошибки видны, тексты и данные — нет."""

import logging
import re
from pathlib import Path
from types import CodeType

PACKAGE_DIR = str(Path(__file__).resolve().parent)
MAX_CAUSES = 4
# Атрибут записи, уже прошедшей фильтр: обработчиков может быть несколько.
SAFE_MARK = "natrium_safe"


def _is_own(code: CodeType) -> bool:
    return code.co_filename.startswith(PACKAGE_DIR + "/")


def _short_path(filename: str) -> str:
    if filename.startswith(PACKAGE_DIR + "/"):
        return "natrium/" + filename[len(PACKAGE_DIR) + 1:]
    for pattern in (r".*/site-packages/(.+)", r".*/lib/python3\.\d+/(.+)"):
        if match := re.fullmatch(pattern, filename):
            return match[1]
    return Path(filename).name


def _frames(error: BaseException) -> list[tuple[CodeType, int]]:
    frames = []
    step = error.__traceback__
    while step is not None:
        frames.append((step.tb_frame.f_code, step.tb_lineno))
        step = step.tb_next
    return frames


def _place(frame: tuple[CodeType, int]) -> str:
    code, line = frame
    return f"{_short_path(code.co_filename)}:{line} {code.co_name}"


def describe_error(error: BaseException) -> str:
    """Безопасное описание ошибки: тип, место, причины. Текст, аргументы и значения не читаются."""
    result = type(error).__name__
    if frames := _frames(error):
        own = next((frame for frame in reversed(frames) if _is_own(frame[0])), None)
        result += f" в {_place(own or frames[-1])}"
        if own is not None and own != frames[-1]:
            result += f" ({_place(frames[-1])})"
    seen = {id(error)}
    for _ in range(MAX_CAUSES):
        # __context__ берём и после `from None`: там прячут текст, а тип и место безопасны.
        error = error.__cause__ or error.__context__
        if error is None or id(error) in seen:
            break
        seen.add(id(error))
        result += f" ← {type(error).__name__}"
        if frames := _frames(error):
            result += f" в {_place(frames[-1])}"
    return result


def _record_error(record: logging.LogRecord) -> BaseException | None:
    if record.exc_info and record.exc_info[1] is not None:
        return record.exc_info[1]
    # aiogram передаёт ошибку аргументом: «Failed to fetch updates - %s: %s».
    args = record.args.values() if isinstance(record.args, dict) else record.args or ()
    return next((value for value in args if isinstance(value, BaseException)), None)


class RuntimeLogFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if record.name == "uvicorn.access":
            return False
        if getattr(record, SAFE_MARK, False):
            return True
        # Библиотеки могут включать URL, запрос, Telegram update или ответ провайдера.
        if not record.name.startswith("natrium."):
            if record.levelno < logging.WARNING:
                return False
            error = _record_error(record)
            record.msg = f"Предупреждение или ошибка библиотеки {record.name}"
            if error is not None:
                record.msg += f": {describe_error(error)}"
            record.args = ()
        elif record.exc_info and record.exc_info[1] is not None:
            record.msg = f"{record.getMessage()}: {describe_error(record.exc_info[1])}"
            record.args = ()
        record.exc_info = None
        record.exc_text = None
        record.stack_info = None
        setattr(record, SAFE_MARK, True)
        return True


def protect_runtime_logs() -> None:
    if logging.lastResort is not None and not any(
        isinstance(item, RuntimeLogFilter) for item in logging.lastResort.filters
    ):
        logging.lastResort.addFilter(RuntimeLogFilter())
    loggers = [logging.getLogger(), *logging.Logger.manager.loggerDict.values()]
    for logger in loggers:
        if isinstance(logger, logging.Logger):
            for handler in logger.handlers:
                if not any(isinstance(item, RuntimeLogFilter) for item in handler.filters):
                    handler.addFilter(RuntimeLogFilter())
