"""One-time per-Database schema initialization without ``executescript()``.

``sqlite3.Connection.executescript()`` implicitly commits any active caller
transaction and acquires a write lock on every call. Running DDL statements via
individual ``execute()`` calls once per ``Database`` instance eliminates both
accidental transaction commits and repeated write-lock contention.
"""

from __future__ import annotations

import threading
import weakref
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

_LOCK = threading.Lock()
_INITIALIZED: weakref.WeakKeyDictionary[Any, set[str]] = weakref.WeakKeyDictionary()


def ensure_schema_once(
    database: Any,
    schema_key: str,
    statements: Sequence[str],
    *,
    pre_init: Callable[[Any], None] | None = None,
    post_init: Callable[[Any], None] | None = None,
) -> bool:
    """Execute DDL *statements* via ``conn.execute`` at most once per *database*.

    Returns ``True`` when initialization ran for this *database* and
    *schema_key*, or ``False`` when it was already initialized.
    """
    with _LOCK:
        try:
            seen = _INITIALIZED.get(database)
        except TypeError:
            seen = None
        if seen is not None and schema_key in seen:
            return False

    conn = database.conn
    participating = bool(getattr(conn, "in_transaction", False))
    if pre_init is not None:
        pre_init(conn)
    for statement in statements:
        sql = statement.strip()
        if sql:
            conn.execute(sql)
    if post_init is not None:
        post_init(conn)
    if not participating:
        conn.commit()

    with _LOCK:
        try:
            seen = _INITIALIZED.get(database)
            if seen is None:
                seen = set()
                _INITIALIZED[database] = seen
            seen.add(schema_key)
        except TypeError:
            pass
    return True
