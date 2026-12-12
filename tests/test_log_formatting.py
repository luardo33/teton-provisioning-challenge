import logging
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "device"))

from app import ColorLogFormatter


def _make_record(level: int, levelname: str) -> logging.LogRecord:
    return logging.LogRecord(
        name="teton.test",
        level=level,
        pathname=__file__,
        lineno=1,
        msg="something happened",
        args=(),
        exc_info=None,
    )


def test_error_lines_are_colored():
    formatter = ColorLogFormatter("%(levelname)s: %(message)s")
    record = _make_record(logging.ERROR, "ERROR")
    output = formatter.format(record)

    assert "\033[31m" in output  # red
    assert "\033[0m" in output
    assert "something happened" in output


def test_each_known_level_gets_a_distinct_color():
    formatter = ColorLogFormatter("%(message)s")
    colors_used = set()
    for level, levelname in [
        (logging.DEBUG, "DEBUG"),
        (logging.INFO, "INFO"),
        (logging.WARNING, "WARNING"),
        (logging.ERROR, "ERROR"),
        (logging.CRITICAL, "CRITICAL"),
    ]:
        record = _make_record(level, levelname)
        output = formatter.format(record)
        color = output.split("something happened")[0]
        assert color  # every known level adds some color prefix
        colors_used.add(color)
    assert len(colors_used) == 5  # all distinct, no two levels look the same


def test_an_unknown_level_name_is_left_uncolored():
    """Defensive: a custom/unexpected level name must not crash
    formatting, it should just pass through without color codes."""
    formatter = ColorLogFormatter("%(message)s")
    record = _make_record(25, "NOTICE")
    output = formatter.format(record)
    assert output == "something happened"
