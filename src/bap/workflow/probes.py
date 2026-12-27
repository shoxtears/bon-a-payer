"""Named points inside the activities where a test or the fault matrix can strike."""

from collections.abc import Awaitable, Callable
from enum import StrEnum


class Point(StrEnum):
    ADOPT_BEFORE = "adopt:before"
    ADOPT_AFTER = "adopt:after"
    RECEIVE_BEFORE = "receive:before"
    RECEIVE_AFTER = "receive:after"
    PARSE_BEFORE = "parse:before"
    PARSE_AFTER = "parse:after"
    EXTRACT_BEFORE = "extract:before"
    EXTRACT_AFTER = "extract:after"
    VERIFY_BEFORE = "verify:before"
    VERIFY_AFTER = "verify:after"
    MATCH_BEFORE = "match:before"
    MATCH_AFTER = "match:after"
    DECIDE_BEFORE = "decide:before"
    DECIDE_AFTER = "decide:after"
    RECORD_BEFORE = "record:before"
    RECORD_AFTER = "record:after"
    PREPARE_BEFORE = "prepare:before"
    PREPARE_AFTER = "prepare:after"
    DISPATCH_BEFORE = "dispatch:before"
    AFTER_MARK = "after_mark"
    BEFORE_SEND = "before_send"
    AFTER_SEND = "after_send"
    BEFORE_SETTLE = "before_settle"
    DISPATCH_AFTER = "dispatch:after"
    CLOSE_BEFORE = "close:before"
    CLOSE_AFTER = "close:after"
    RECONCILE_BEFORE = "reconcile:before"
    RECONCILE_AFTER = "reconcile:after"
    RESOLVE_BEFORE = "resolve:before"
    RESOLVE_AFTER = "resolve:after"


Probe = Callable[[str], Awaitable[None]]


async def no_probe(point: str) -> None:
    pass
