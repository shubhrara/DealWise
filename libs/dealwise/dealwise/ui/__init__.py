"""DealWise UI: tabs, theme and branding applied on top of the Kotaemon app."""

from pathlib import Path

import gradio as gr
from dealwise import config
from dealwise.ui.storage_js import patch_storage_js

ASSETS = Path(__file__).parent / "assets"
DEFAULT_TAB = "dw-overview-tab"

def apply_branding(app) -> None:
    """Theme, CSS, favicon and session-only credential storage."""
    from gradio.themes.utils import colors
    from ktem.assets import KotaemonTheme

    ink = colors.Color(
        name="dealwise_ink", c50="#f1f4fb", c100="#e1e7f5", c200="#c6d1ec", c300="#9fb1de",
        c400="#7189c9", c500="#4d66b3", c600="#3a4f95", c700="#2f4078", c800="#263360",
        c900="#1f2a44", c950="#141b2e",
    )  # fmt: skip

    class DealWiseTheme(KotaemonTheme):
        def __init__(self):
            super().__init__(
                primary_hue=ink,
                font=("ui-sans-serif", "system-ui", "-apple-system", "Segoe UI", "Roboto", "Helvetica Neue", "Arial", "sans-serif"),
                font_mono=("ui-monospace", "SFMono-Regular", "Menlo", "Consolas", "monospace"),
            )
            self.name = "dealwise"

    app._theme = DealWiseTheme()
    app._css = app._css + "\n" + (ASSETS / "dealwise.css").read_text()
    app._favicon = str(ASSETS / "favicon.svg")
    if not config.persist_login():
        app._js = patch_storage_js(app._js)


def build_tabs(app) -> None:
    """Create the DealWise tabs. Must be called inside ``with gr.Tabs()``."""
    from .contracts import ContractsPage
    from .evaluation import EvaluationPage
    from .intelligence import IntelligencePage
    from .outcomes import OutcomesPage
    from .overview import OverviewPage
    from .security_page import SecurityPage
    from .vendors import VendorsPage

    visible = not app.f_user_management
    app._default_tab = DEFAULT_TAB
    specs = [
        ("dw-overview-tab", "Overview", "dw_overview", OverviewPage),
        ("dw-contracts-tab", "Contracts", "dw_contracts", ContractsPage),
        ("dw-vendors-tab", "Vendors", "dw_vendors", VendorsPage),
        ("dw-intelligence-tab", "Contract Intelligence", "dw_intelligence", IntelligencePage),
        ("dw-evaluation-tab", "Deal Evaluation", "dw_evaluation", EvaluationPage),
        ("dw-outcomes-tab", "Outcomes", "dw_outcomes", OutcomesPage),
    ]
    for tab_id, label, attr, page_cls in specs:
        with gr.Tab(label, elem_id=tab_id, id=tab_id, visible=visible) as tab:
            app._tabs[tab_id] = tab
            setattr(app, attr, page_cls(app, tab))


def build_security_tab(app) -> None:
    """Security & Privacy sits next to Settings; call inside ``gr.Tabs()``."""
    from .security_page import SecurityPage

    with gr.Tab("Security & Privacy", elem_id="dw-security-tab", id="dw-security-tab",
                visible=not app.f_user_management) as tab:
        app._tabs["dw-security-tab"] = tab
        app.dw_security = SecurityPage(app, tab)
