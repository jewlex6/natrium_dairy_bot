"""Политика журналов процессов приложения."""

import logging


class RuntimeLogFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if record.name == "uvicorn.access":
            return False
        # Библиотеки могут включать URL, запрос, Telegram update или ответ провайдера.
        if not record.name.startswith("natrium."):
            if record.levelno < logging.WARNING:
                return False
            record.msg = "Предупреждение или ошибка библиотеки"
            record.args = ()
        record.exc_info = None
        record.exc_text = None
        record.stack_info = None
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
