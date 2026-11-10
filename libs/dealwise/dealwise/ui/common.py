"""Helpers shared by DealWise Gradio pages."""

import gradio as gr
from dealwise.db import get_engine
from dealwise.security.context import Unauthenticated, UserContext, resolve_user
from dealwise.security.logging import get_logger
from dealwise.services.errors import DealWiseError
from sqlalchemy import text

log = get_logger("dealwise.ui")

SIGN_IN_MSG = "Please sign in to use DealWise."


def get_ctx(app, user_id) -> UserContext:
    """Resolve the signed-in user from the DB on every call (raises Unauthenticated)."""
    return resolve_user(get_engine(), user_id, bool(app.f_user_management))


def usernames(ids: set[str]) -> dict[str, str]:
    if not ids:
        return {}
    try:
        with get_engine().connect() as conn:
            rows = conn.execute(text('SELECT id, username FROM "user"')).all()
        return {r[0]: r[1] for r in rows if r[0] in ids}
    except Exception:
        return {}


def warn(exc: Exception) -> None:
    """Show a user-safe message; log only the exception type (never content)."""
    if isinstance(exc, DealWiseError):
        gr.Warning(str(exc))
    elif isinstance(exc, Unauthenticated):
        gr.Warning(SIGN_IN_MSG)
    else:
        log.error("unexpected error: %s", type(exc).__name__)
        gr.Warning("Something went wrong. Check the server log for the error type.")


def fmt_date(d) -> str:
    return d.isoformat() if d else ""


def table_rows(rows: list, ncols: int) -> list:
    """Gradio 4's Dataframe frontend crashes on a zero-row table, so an empty result is
    sent as one blank row (the same convention the upstream Kotaemon tables use)."""
    return rows if rows else [[""] * ncols]


def clicked_ref(table, evt) -> str | None:
    """Reference (first column) of the row the user clicked.

    Gradio 4.39's ``SelectData`` has no ``row_value``, so the row is looked up in the
    table's current data. That data is what the browser shows, so this stays correct when
    the user sorts a column.
    """
    try:
        row = evt.index[0] if isinstance(evt.index, (list, tuple)) else evt.index
        if hasattr(table, "iloc"):  # pandas DataFrame
            ref = table.iloc[row, 0]
        else:
            if isinstance(table, dict):
                table = table.get("data", [])
            ref = table[row][0]
        ref = str(ref).strip()
        return ref or None
    except (IndexError, TypeError, AttributeError, KeyError, ValueError):
        return None


def selection_is_current(selected_id: str | None, visible_ids) -> bool:
    """A selected record stays selected only while it is still in the visible result set.

    Used after every list refresh (filter, delete, merge, sign-in/out) so a panel never keeps
    showing a record that is filtered out, deleted, or belongs to a previous user.
    """
    return bool(selected_id) and selected_id in set(visible_ids)
