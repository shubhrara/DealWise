"""Server-side admin guards for inherited ktem admin handlers.

Gradio registers every handler as an API endpoint. DealWise hides admin tabs
for non-admin users, but anyone who can reach the server can call the endpoint
by its index number. This module wraps admin-only handler functions so they
check the caller's identity from Gradio server-side state before proceeding.

The approach: monkey-patch each management page's ``on_register_events`` so
that when ``.click()`` is called, the handler is wrapped with an admin guard
AND ``app.user_id`` is prepended to the inputs list.

Usage: call ``patch_resources_tab(app)`` after ``app.ui()`` has built the UI
but before ``register_events()`` runs (which calls ``on_register_events()``
on each page). The DealWise ``App.on_register_events`` override in ``main.py``
does this at the right time.
"""

from __future__ import annotations

import functools
import logging

import gradio as gr
from ktem.db.models import User, engine
from sqlmodel import Session, select

log = logging.getLogger("dealwise.admin_guards")


def _is_admin(user_id) -> bool:
    if user_id is None:
        return False
    try:
        with Session(engine) as session:
            user = session.exec(select(User).where(User.id == user_id)).first()
            return bool(user and user.admin)
    except Exception:
        return False


def _wrap_handler(original, handler_name: str):
    """Wrap a handler to take ``user_id`` as the first arg and check admin."""

    @functools.wraps(original)
    def guarded(user_id, *args, **kwargs):
        if not _is_admin(user_id):
            log.warning("blocked non-admin call to %s", handler_name)
            gr.Warning("Only administrators can perform this action.")
            return None
        return original(*args, **kwargs)

    guarded._dealwise_guarded = True
    return guarded


def patch_resources_tab(app) -> int:
    """Patch inherited management pages so their mutating handlers check admin.

    For each management page (LLM, embedding, etc.), wraps the ``on_register_events``
    method so that when it runs, every ``.click()`` call uses a guarded handler
    with ``app.user_id`` prepended to its inputs.

    Returns the number of handlers patched.
    """
    resources = getattr(app, "resources_page", None)
    if resources is None:
        return 0

    count = 0
    for sub_name, methods in [
        ("index_management", ["create_index", "update_index", "delete_index"]),
        ("llm_management", ["create_llm", "delete_llm"]),
        ("emb_management", ["create_emb", "delete_emb"]),
        ("rerank_management", ["create_rerank", "delete_rerank"]),
        ("mcp_management", ["create_server"]),
    ]:
        page = getattr(resources, sub_name, None)
        if page is None:
            continue
        for name in methods:
            original = getattr(page, name, None)
            if original is None or getattr(original, "_dealwise_guarded", False):
                continue
            guarded = _wrap_handler(original, f"{type(page).__name__}.{name}")
            setattr(page, name, guarded)
            count += 1

    # Now patch the btn.click registrations. The on_register_events methods
    # have already been defined (they're methods on the class). We need to
    # intercept the .click() calls to prepend app.user_id to inputs.
    # The cleanest way: wrap each page's on_register_events to intercept
    # the btn.click calls for the guarded methods.
    _inject_user_id_in_btn_clicks(app, resources)

    return count


def _inject_user_id_in_btn_clicks(app, resources):
    """Monkey-patch the button objects on each management page so their .click()
    method automatically prepends app.user_id to inputs when the handler is guarded."""
    for sub_name in ("index_management", "llm_management", "emb_management",
                     "rerank_management", "mcp_management"):
        page = getattr(resources, sub_name, None)
        if page is None:
            continue
        # Find all Button attributes on the page and wrap their .click() methods
        for attr_name in dir(page):
            obj = getattr(page, attr_name, None)
            if isinstance(obj, gr.Button) and not getattr(obj, "_dealwise_patched", False):
                _patch_button_click(app, obj)


def _patch_button_click(app, btn):
    """Wrap btn.click() so that if the handler has _dealwise_guarded, user_id is prepended."""
    original_click = btn.click

    @functools.wraps(original_click)
    def patched_click(fn=None, inputs=None, **kwargs):
        if fn is not None and getattr(fn, "_dealwise_guarded", False):
            inputs = [app.user_id] + (list(inputs) if inputs else [])
        return original_click(fn=fn, inputs=inputs, **kwargs)

    btn.click = patched_click
    btn._dealwise_patched = True
