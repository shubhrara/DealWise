"""Tab visibility policy for the DealWise application shell.

Kept free of Gradio/ktem imports so it can be unit-tested. The rules:

* signed-out users see only the login tab;
* the Resources tab (user management) is admin-only;
* the INHERITED Kotaemon workspace (Chat, Files and the file/graph collection tabs) is hidden
  unless ``DEALWISE_LEGACY_WORKSPACE=true``. That workspace uses a shared index that does not
  enforce DealWise contract visibility. DealWise never writes contract content into it, but
  hiding it by default also removes the temptation to upload restricted contracts there.
"""

LOGIN_TAB = "login-tab"
ADMIN_ONLY_TABS = frozenset({"resources-tab"})


def tab_visible(key: str, *, is_admin: bool, legacy_keys, legacy_enabled: bool) -> bool:
    """Whether the tab ``key`` is shown to a SIGNED-IN user."""
    if key == LOGIN_TAB:
        return False
    if key in ADMIN_ONLY_TABS:
        return bool(is_admin)
    if key in legacy_keys and not legacy_enabled:
        return False
    return True


def initial_visibility(*, user_management: bool, legacy: bool, legacy_enabled: bool) -> bool:
    """Initial ``visible=`` of a tab at construction time (before anyone signs in)."""
    if user_management:
        return False
    return (not legacy) or legacy_enabled
