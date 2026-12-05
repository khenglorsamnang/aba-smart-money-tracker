import json
import logging

from app.logging_config import JSONLogFormatter


def test_json_log_formatter_emits_structured_credential_safe_fields():
    record = logging.LogRecord(
        name="app.database",
        level=logging.ERROR,
        pathname=__file__,
        lineno=12,
        msg="MongoDB connection failed (%s)",
        args=("ServerSelectionTimeoutError",),
        exc_info=None,
    )

    formatted = json.loads(JSONLogFormatter().format(record))

    assert formatted["level"] == "ERROR"
    assert formatted["logger"] == "app.database"
    assert formatted["message"] == "MongoDB connection failed (ServerSelectionTimeoutError)"
    assert formatted["timestamp"].endswith("+00:00")
    assert set(formatted) == {"timestamp", "level", "logger", "message"}
