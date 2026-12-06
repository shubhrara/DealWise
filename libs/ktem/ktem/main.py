import gradio as gr
from decouple import config
from ktem.app import BaseApp
from ktem.pages.chat import ChatPage
from ktem.pages.help import HelpPage
from ktem.pages.resources import ResourcesTab
from ktem.pages.settings import SettingsPage
from ktem.pages.setup import SetupPage
from theflow.settings import settings as flowsettings

KH_DEMO_MODE = getattr(flowsettings, "KH_DEMO_MODE", False)
KH_SSO_ENABLED = getattr(flowsettings, "KH_SSO_ENABLED", False)
KH_ENABLE_FIRST_SETUP = getattr(flowsettings, "KH_ENABLE_FIRST_SETUP", False)
KH_APP_DATA_EXISTS = getattr(flowsettings, "KH_APP_DATA_EXISTS", True)

# DealWise (fork): contract-intelligence layer. Set DEALWISE_ENABLED=false to run
# the stock Kotaemon UI. If the dealwise package is not installed the app falls
# back to the stock UI as well.
DEALWISE_ENABLED = config("DEALWISE_ENABLED", default=True, cast=bool)
if DEALWISE_ENABLED:
    try:
        import dealwise  # noqa: F401
    except ImportError:
        print(
            "DealWise is enabled but the 'dealwise' package is not installed "
            "(pip install -e libs/dealwise). Running the stock Kotaemon UI."
        )
        DEALWISE_ENABLED = False

# The inherited Chat/Files workspace is hidden under DealWise unless explicitly enabled
# (see dealwise/ui/tabs.py for why). Stock Kotaemon behaviour is unchanged when DealWise is off.
LEGACY_WORKSPACE = (
    config("DEALWISE_LEGACY_WORKSPACE", default=False, cast=bool) if DEALWISE_ENABLED else True
)

# override first setup setting
if config("KH_FIRST_SETUP", default=False, cast=bool):
    KH_APP_DATA_EXISTS = False


def toggle_first_setup_visibility():
    global KH_APP_DATA_EXISTS
    is_first_setup = not KH_DEMO_MODE and not KH_APP_DATA_EXISTS
    KH_APP_DATA_EXISTS = True
    return gr.update(visible=is_first_setup), gr.update(visible=not is_first_setup)


class App(BaseApp):
    """The main app of Kotaemon

    The main application contains app-level information:
        - setting state
        - user id

    App life-cycle:
        - Render
        - Declare public events
        - Subscribe public events
        - Register events
    """

    def __init__(self):
        super().__init__()
        self._default_tab = "chat-tab"
        self._legacy_tab_keys: set[str] = set()
        if DEALWISE_ENABLED:
            from dealwise.ui import apply_branding

            apply_branding(self)

    def _initial_visible(self, legacy: bool = False) -> bool:
        """Initial visibility of a tab before anyone has signed in."""
        if DEALWISE_ENABLED:
            from dealwise.ui.tabs import initial_visibility

            return initial_visibility(
                user_management=bool(self.f_user_management),
                legacy=legacy,
                legacy_enabled=LEGACY_WORKSPACE,
            )
        return not self.f_user_management

    def _tab_visible(self, key: str, is_admin: bool) -> bool:
        """Visibility of a tab for a signed-in user."""
        if DEALWISE_ENABLED:
            from dealwise.ui.tabs import tab_visible

            return tab_visible(
                key,
                is_admin=is_admin,
                legacy_keys=self._legacy_tab_keys,
                legacy_enabled=LEGACY_WORKSPACE,
            )
        if key == "login-tab":
            return False
        return is_admin if key == "resources-tab" else True

    def ui(self):
        """Render the UI"""
        self._tabs = {}

        with gr.Tabs() as self.tabs:
            if self.f_user_management:
                from ktem.pages.login import LoginPage

                with gr.Tab(
                    "Welcome", elem_id="login-tab", id="login-tab"
                ) as self._tabs["login-tab"]:
                    self.login_page = LoginPage(self)

            if DEALWISE_ENABLED:
                from dealwise.ui import build_tabs

                build_tabs(self)

            # DealWise's visibility model applies only to its own contract store.
            # Do not merely hide the inherited shared workspace: when disabled it
            # must not construct components or register their Gradio endpoints.
            build_legacy_workspace = not DEALWISE_ENABLED or LEGACY_WORKSPACE
            if build_legacy_workspace:
                with gr.Tab(
                    "Chat",
                    elem_id="chat-tab",
                    id="chat-tab",
                    visible=self._initial_visible(legacy=True),
                ) as self._tabs["chat-tab"]:
                    self.chat_page = ChatPage(self)
                self._legacy_tab_keys.add("chat-tab")

                if len(self.index_manager.indices) == 1:
                    for index in self.index_manager.indices:
                        with gr.Tab(
                            f"{index.name}",
                            elem_id="indices-tab",
                            elem_classes=[
                                "fill-main-area-height",
                                "scrollable",
                                "indices-tab",
                            ],
                            id="indices-tab",
                            visible=self._initial_visible(legacy=True) and not KH_DEMO_MODE,
                        ) as self._tabs[f"{index.id}-tab"]:
                            page = index.get_index_page_ui()
                            setattr(self, f"_index_{index.id}", page)
                        self._legacy_tab_keys.add(f"{index.id}-tab")
                elif len(self.index_manager.indices) > 1:
                    with gr.Tab(
                        "Files",
                        elem_id="indices-tab",
                        elem_classes=["fill-main-area-height", "scrollable", "indices-tab"],
                        id="indices-tab",
                        visible=self._initial_visible(legacy=True) and not KH_DEMO_MODE,
                    ) as self._tabs["indices-tab"]:
                        self._legacy_tab_keys.add("indices-tab")
                        for index in self.index_manager.indices:
                            with gr.Tab(
                                index.name,
                                elem_id=f"{index.id}-tab",
                            ) as self._tabs[f"{index.id}-tab"]:
                                page = index.get_index_page_ui()
                                setattr(self, f"_index_{index.id}", page)
                            self._legacy_tab_keys.add(f"{index.id}-tab")

            if not KH_DEMO_MODE:
                if not KH_SSO_ENABLED:
                    with gr.Tab(
                        "Resources",
                        elem_id="resources-tab",
                        id="resources-tab",
                        visible=not self.f_user_management,
                        elem_classes=["fill-main-area-height", "scrollable"],
                    ) as self._tabs["resources-tab"]:
                        self.resources_page = ResourcesTab(self)

                with gr.Tab(
                    "Settings",
                    elem_id="settings-tab",
                    id="settings-tab",
                    visible=not self.f_user_management,
                    elem_classes=["fill-main-area-height", "scrollable"],
                ) as self._tabs["settings-tab"]:
                    self.settings_page = SettingsPage(self)

            if DEALWISE_ENABLED:
                from dealwise.ui import build_security_tab

                build_security_tab(self)

            with gr.Tab(
                "Help",
                elem_id="help-tab",
                id="help-tab",
                visible=not self.f_user_management,
                elem_classes=["fill-main-area-height", "scrollable"],
            ) as self._tabs["help-tab"]:
                self.help_page = HelpPage(self)

        if KH_ENABLE_FIRST_SETUP:
            with gr.Column(visible=False) as self.setup_page_wrapper:
                self.setup_page = SetupPage(self)

        if DEALWISE_ENABLED:
            from dealwise.bootstrap import run_startup_checks

            run_startup_checks(bool(self.f_user_management))

    def on_register_events(self):
        if DEALWISE_ENABLED and self.f_user_management:
            from dealwise.bootstrap import apply_admin_guards
            apply_admin_guards(self)

    def on_subscribe_public_events(self):
        if self.f_user_management:
            from ktem.db.engine import engine
            from ktem.db.models import User
            from sqlmodel import Session, select

            def toggle_login_visibility(user_id):
                if not user_id:
                    return list(
                        (
                            gr.update(visible=True)
                            if k == "login-tab"
                            else gr.update(visible=False)
                        )
                        for k in self._tabs.keys()
                    ) + [gr.update(selected="login-tab")]

                with Session(engine) as session:
                    user = session.exec(select(User).where(User.id == user_id)).first()
                    if user is None:
                        return list(
                            (
                                gr.update(visible=True)
                                if k == "login-tab"
                                else gr.update(visible=False)
                            )
                            for k in self._tabs.keys()
                        )

                    is_admin = user.admin

                tabs_update = [
                    gr.update(visible=self._tab_visible(k, bool(is_admin)))
                    for k in self._tabs.keys()
                ]

                tabs_update.append(gr.update(selected=self._default_tab))

                return tabs_update

            self.subscribe_event(
                name="onSignIn",
                definition={
                    "fn": toggle_login_visibility,
                    "inputs": [self.user_id],
                    "outputs": list(self._tabs.values()) + [self.tabs],
                    "show_progress": "hidden",
                },
            )

            self.subscribe_event(
                name="onSignOut",
                definition={
                    "fn": toggle_login_visibility,
                    "inputs": [self.user_id],
                    "outputs": list(self._tabs.values()) + [self.tabs],
                    "show_progress": "hidden",
                },
            )

        if KH_ENABLE_FIRST_SETUP:
            self.subscribe_event(
                name="onFirstSetupComplete",
                definition={
                    "fn": toggle_first_setup_visibility,
                    "inputs": [],
                    "outputs": [self.setup_page_wrapper, self.tabs],
                    "show_progress": "hidden",
                },
            )

    def _on_app_created(self):
        """Called when the app is created"""

        if KH_ENABLE_FIRST_SETUP:
            self.app.load(
                toggle_first_setup_visibility,
                inputs=[],
                outputs=[self.setup_page_wrapper, self.tabs],
            )
