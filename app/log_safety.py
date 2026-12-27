"""Describe errors for the logs without their messages.

The text of an exception can repeat request data, SQL parameters or a provider response body, so logs
only get its type, its codes and the code lines of the traceback.
"""
import logging
import traceback


def describe_error(error: BaseException) -> str:
    """``TypeName`` plus the stage, code and HTTP status the error carries, when it has them."""
    parts = [type(error).__name__]
    for name in ("stage", "code"):
        value = getattr(error, name, None)
        if name == "code" and not hasattr(error, "stage"):
            continue
        if isinstance(value, str):
            parts.append(f"{name}={value}")
    for owner, attribute in (("resp", "status"), ("response", "status_code"), (None, "provider_status")):
        source = getattr(error, owner, None) if owner else error
        status = getattr(source, attribute, None)
        if isinstance(status, int):
            parts.append(f"status={status}")
            break
    return " ".join(parts)


def safe_traceback(error: BaseException) -> str:
    """The stack of ``error`` and of its causes, with every exception message left out."""
    blocks: list[str] = []
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        frames = "".join(traceback.format_tb(current.__traceback__))
        nested = "".join(safe_traceback(inner) for inner in getattr(current, "exceptions", ()))
        blocks.append(f"{frames}{describe_error(current)}\n{nested}")
        current = current.__cause__ or (None if current.__suppress_context__ else current.__context__)
    return "Caused by:\n".join(blocks)


class RedactExceptionMessages(logging.Filter):
    """Replace ``exc_info`` of a record with :func:`safe_traceback`."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.exc_info and record.exc_info[1] is not None:
            record.msg = f"{record.getMessage().rstrip()}\n{safe_traceback(record.exc_info[1]).rstrip()}"
            record.args = None
            record.exc_info = None
            record.exc_text = None
        return True
