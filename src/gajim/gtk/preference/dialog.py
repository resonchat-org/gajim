# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

from __future__ import annotations

from typing import Any
from typing import cast

import logging

from gi.repository import Adw
from gi.repository import Gdk
from gi.repository import GObject
from gi.repository import Gtk

from gajim.common import app
from gajim.common import ged
from gajim.common.events import AccountCreated
from gajim.common.events import AccountRemoved
from gajim.common.ged import EventHelper
from gajim.common.i18n import _
from gajim.common.setting_values import AllSettingsT

from gajim.gtk.alert import AlertDialog
from gajim.gtk.alert import DialogResponse
from gajim.gtk.const import MIN_WINDOW_HEIGHT
from gajim.gtk.const import MIN_WINDOW_WIDTH
from gajim.gtk.preference.account import AccountAdvancedPage
from gajim.gtk.preference.account import AccountArchivingPage
from gajim.gtk.preference.account import AccountBlockedContactsPage
from gajim.gtk.preference.account import AccountConnectionCertificatePage
from gajim.gtk.preference.account import AccountConnectionDetailsPage
from gajim.gtk.preference.account import AccountConnectionPage
from gajim.gtk.preference.account import AccountGeneralPage
from gajim.gtk.preference.account import AccountManageRosterPage
from gajim.gtk.preference.account import AccountOmemoPage
from gajim.gtk.preference.account import AccountOpenPGPPage
from gajim.gtk.preference.account import AccountPrivacyPage
from gajim.gtk.preference.account import HostnamePage
from gajim.gtk.preference.account import LoginPage
from gajim.gtk.preference.app import AdvancedPage
from gajim.gtk.preference.app import AudioVideoPage
from gajim.gtk.preference.app import AutoAwayPage
from gajim.gtk.preference.app import AutoExtendedAwayPage
from gajim.gtk.preference.app import ChatsPage
from gajim.gtk.preference.app import GeneralPage
from gajim.gtk.preference.app import MiscellaneousGroup
from gajim.gtk.preference.app import PluginsPage
from gajim.gtk.preference.app import StatusPage
from gajim.gtk.preference.app import StylePage
from gajim.gtk.preference.app import VisualNotificationsPage
from gajim.gtk.preference.server_info import AccountProviderContactsPage
from gajim.gtk.preference.server_info import AccountProviderPage
from gajim.gtk.preference.shortcuts import ShortcutsPage
from gajim.gtk.settings import GajimPreferencePage
from gajim.gtk.sidebar_switcher import SideBarMenuItem
from gajim.gtk.sidebar_switcher import SideBarSwitcher
from gajim.gtk.window import GajimAppWindow

log = logging.getLogger("gajim.gtk.preferences")


ACCOUNT_PAGES = [
    AccountGeneralPage,
    AccountPrivacyPage,
    AccountOmemoPage,
    AccountOpenPGPPage,
    AccountConnectionPage,
    AccountProviderPage,
    AccountManageRosterPage,
    AccountBlockedContactsPage,
    AccountArchivingPage,
    AccountAdvancedPage,
    # Subpages
    LoginPage,
    HostnamePage,
    AccountConnectionDetailsPage,
    AccountConnectionCertificatePage,
    AccountProviderContactsPage,
]


class Preferences(GajimAppWindow, EventHelper):  # ty: ignore[invalid-method-override]
    def __init__(self) -> None:
        GajimAppWindow.__init__(
            self,
            name="Preferences",
            title=_("Preferences"),
            default_width=900,
            default_height=650,
        )
        EventHelper.__init__(self)

        self._need_relogin: dict[str, list[AllSettingsT]] = {}
        self._account_menu_items: dict[str, SideBarMenuItem] = {}
        self._pages: list[GajimPreferencePage] = []

        self._side_bar_switcher = SideBarSwitcher()
        self._connect(self._side_bar_switcher, "prepare", self._on_prepare)

        menu: list[SideBarMenuItem] = []
        self._nav_view = Adw.NavigationView()

        preferences = [
            GeneralPage(),
            ChatsPage(),
            VisualNotificationsPage(),
            StatusPage(),
            StylePage(),
            AudioVideoPage(),
            ShortcutsPage(),
            PluginsPage(),
            AdvancedPage(),
            # Subpages
            AutoAwayPage(),
            AutoExtendedAwayPage(),
        ]

        for page in preferences:
            if page.label:
                menu.append(SideBarMenuItem.from_pref_page(page=page))
            self._add_page(page)

        menu.append(
            SideBarMenuItem(
                "add-account",
                _("Add Account…"),
                group=_("Accounts"),
                icon_name="lucide-plus-symbolic",
                action="add-account",
            )
        )

        self._side_bar_switcher.set_with_menu(self._nav_view, menu)

        scrolled = Gtk.ScrolledWindow(
            hscrollbar_policy=Gtk.PolicyType.NEVER,
            vscrollbar_policy=Gtk.PolicyType.AUTOMATIC,
        )
        scrolled.set_child(self._side_bar_switcher)

        toolbar = Adw.ToolbarView(content=scrolled)
        toolbar.add_top_bar(Adw.HeaderBar())

        self._sidebar_nav = Adw.NavigationView()
        self._sidebar_nav.add(
            Adw.NavigationPage(title=_("Preferences"), tag="categories", child=toolbar)
        )

        for account in app.get_accounts_sorted():
            self._add_account(account)

        sidebar_page = Adw.NavigationPage(
            title=_("Preferences"), tag="sidebar", child=self._sidebar_nav
        )

        content_page = Adw.NavigationPage(
            title=" ", tag="content", child=self._nav_view
        )

        self._split_view = Adw.NavigationSplitView(
            sidebar=sidebar_page, content=content_page
        )
        self.set_child(self._split_view)

        self.set_size_request(MIN_WINDOW_WIDTH, MIN_WINDOW_HEIGHT)
        condition = Adw.BreakpointCondition.parse("max-width: 560sp")
        assert condition is not None
        narrow_breakpoint = Adw.Breakpoint.new(condition)
        narrow_breakpoint.add_setter(
            self._split_view,
            "collapsed",
            GObject.Value(GObject.TYPE_BOOLEAN, True),
        )
        self.add_breakpoint(narrow_breakpoint)

        self._connect(self, "close-request", self._on_close_request)

        self.register_events(
            [
                ("account-created", ged.GUI2, self._on_account_state_changed),
                ("account-removed", ged.GUI2, self._on_account_state_changed),
            ]
        )

    def _cleanup(self) -> None:
        self.unregister_events()
        self._need_relogin.clear()
        self._account_menu_items.clear()
        for page in self._pages:
            page.run_destroy()
        self._pages.clear()
        self._side_bar_switcher.run_destroy()
        del self._side_bar_switcher
        del self._nav_view
        del self._split_view
        del self._sidebar_nav

    def _add_page(self, page: GajimPreferencePage) -> None:
        self._pages.append(page)
        self._nav_view.add(page)

    def update_proxy_list(self) -> None:
        page = cast(AdvancedPage, self._nav_view.find_page("advanced"))
        group = page.get_group("miscellaneous")
        assert isinstance(group, MiscellaneousGroup)
        group.update_proxy_list()

    def show_page(self, name: str) -> None:
        self._side_bar_switcher.activate_item(name)

    def _add_account(self, account: str) -> None:
        label = app.get_account_label(account)
        account_menu = SideBarMenuItem(account, label, group=_("Accounts"))

        for page_cls in ACCOUNT_PAGES:
            if page_cls.label:
                account_menu.append_menu(
                    SideBarMenuItem.from_pref_page(
                        page=page_cls, tag_prefix=f"{account}-", user_data=account
                    )
                )

        self._side_bar_switcher.append_menu(account_menu)
        self._account_menu_items[account] = account_menu

        app.settings.connect_signal(
            "account_label", self._on_account_label_changed, account
        )

        self._need_relogin[account] = self._get_relogin_settings(account)

    def _remove_account(self, account: str) -> None:
        del self._need_relogin[account]
        menu = self._account_menu_items.pop(account)
        self._side_bar_switcher.remove_menu(menu.key)

        for page_cls in ACCOUNT_PAGES:
            page = self._nav_view.find_page(f"{account}-{page_cls.key}")
            assert isinstance(page, GajimPreferencePage)
            self._pages.remove(page)
            page.run_destroy()
            self._nav_view.remove(page)

    def _on_prepare(self, switcher: SideBarSwitcher, item: SideBarMenuItem) -> None:
        if item.children:
            # Collapsed, the submenu is the whole sidebar, so let the user pick
            if not self._split_view.get_collapsed():
                switcher.activate_item(item.children[0].key)
        elif item.action is None:
            self._split_view.set_show_content(True)

        if not item.user_data:
            return

        account = item.user_data

        if self._nav_view.find_page(f"{account}-general"):
            # Pages where already added
            return

        for page_cls in ACCOUNT_PAGES:
            self._add_page(page_cls(account))

    def _check_relogin(self) -> bool:
        for account, r_settings in self._need_relogin.items():
            settings = self._get_relogin_settings(account)
            active = app.settings.get_account_setting(account, "active")
            if settings != r_settings:
                self._need_relogin[account] = settings
                if active:
                    self._relog(account)
                    return True
                break

        return False

    def _relog(self, account: str) -> None:
        def _on_response(response_id: str) -> None:
            if response_id == "accept":
                client = app.get_client(account)
                client.start_disconnect(
                    gracefully=True, reconnect=True, destroy_client=True
                )

            self.close()

        AlertDialog(
            _("Re-Login Now?"),
            _("To apply all changes instantly, you have to re-login."),
            responses=[
                DialogResponse("cancel", _("_Later")),
                DialogResponse(
                    "accept", _("_Re-Login"), is_default=True, appearance="suggested"
                ),
            ],
            callback=_on_response,
        )

    @staticmethod
    def _get_relogin_settings(account: str) -> list[AllSettingsT]:
        values: list[AllSettingsT] = []
        values.append(app.settings.get_account_setting(account, "client_cert"))
        values.append(app.settings.get_account_setting(account, "proxy"))
        values.append(app.settings.get_account_setting(account, "resource"))
        values.append(app.settings.get_account_setting(account, "use_custom_host"))
        values.append(app.settings.get_account_setting(account, "custom_host"))
        values.append(app.settings.get_account_setting(account, "custom_port"))
        return values

    def _on_account_label_changed(
        self, label: str, _setting: str, account: str | None, *args: Any
    ) -> None:
        assert account is not None
        self._account_menu_items[account].set_label(label)
        page = self._sidebar_nav.find_page(account)
        if page is not None:
            page.set_title(label)

    def _on_account_state_changed(self, event: AccountCreated | AccountRemoved) -> None:
        if isinstance(event, AccountCreated):
            self._add_account(event.account)
        else:
            self._remove_account(event.account)

    def _on_close_request(self, _widget: Gtk.ApplicationWindow) -> bool:
        if self._check_relogin():
            return Gdk.EVENT_STOP
        return Gdk.EVENT_PROPAGATE
