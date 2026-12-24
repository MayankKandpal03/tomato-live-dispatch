import logging

import structlog

logger = structlog.get_logger("app")


def configure_logging(level: str) -> None:
    # ADDED: Raw access logs include query tokens, even when the route fails.
    logging.getLogger("uvicorn.access").disabled = True
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.basicConfig(format="%(message)s")
    logging.getLogger("app").setLevel(level)
    structlog.configure(
        logger_factory=structlog.stdlib.LoggerFactory(),
        processors=[
            structlog.stdlib.filter_by_level,
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.JSONRenderer(),
        ],
    )
