# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

from __future__ import annotations

from typing import Any
from typing import cast
from typing import Literal
from typing import overload
from typing import TYPE_CHECKING

from collections.abc import Callable

from gi.repository import Adw
from gi.repository import GObject
from gi.repository import Gtk
from gi.repository import Pango

from gajim.common import app
from gajim.common.ged import EventHelper

from gajim.gtk.builder import get_builder
from gajim.gtk.const import MIN_WINDOW_HEIGHT
from gajim.gtk.const import MIN_WINDOW_WIDTH
from gajim.gtk.util.classes import SignalManager
from gajim.gtk.window import GajimAppWindow

_ASSISTANT_SIGNALS = {
    "button-clicked": (
        GObject.SignalFlags.RUN_LAST | GObject.SignalFlags.ACTION,
        None,
        (str,),
    ),
    "page-changed": (
        GObject.SignalFlags.RUN_LAST | GObject.SignalFlags.ACTION,
        None,
        (str,),
    ),
}


class AssistantController(SignalManager):
    if TYPE_CHECKING:
        # Provided by the GObject the controller is mixed into
        def emit(self, signal_name: str, /, *args: object) -> Any: ...
        def set_title(self, title: str, /) -> None: ...
        def set_default_widget(
            self, default_widget: Gtk.Widget | None = None, /
        ) -> None: ...

    def setup_assistant(
        self, padding_class: str, *, transition_duration: int = 200
    ) -> None:
        self._pages: dict[str, AssistantPage] = {}
        self._buttons: dict[str, tuple[Gtk.Button, bool]] = {}
        self._button_visible_func: Callable[..., list[str]] | None = None
        self._get_current_page_name: str | None = None
        self._last_page_name: str | None = None

        self._ui = get_builder("assistant.ui")
        self._ui.main_box.add_css_class(padding_class)

        toolbar_view = Adw.ToolbarView(content=self._ui.main_box)
        toolbar_view.add_top_bar(Adw.HeaderBar())
        self._set_assistant_widget(toolbar_view)

        self._ui.stack.set_transition_duration(transition_duration)
        self._connect(
            self._ui.stack, "notify::visible-child-name", self._on_visible_child_name
        )

    def _set_assistant_widget(self, toolbar: Adw.ToolbarView) -> None:
        raise NotImplementedError

    def show_first_page(self) -> None:
        page_name = self._ui.stack.get_visible_child_name()
        self.emit("page-changed", page_name)

    def _update_page_complete(self, *args: Any) -> None:
        page_widget = cast(AssistantPage, self._ui.stack.get_visible_child())
        for button, complete in self._buttons.values():
            if complete:
                button.set_sensitive(page_widget.complete)

    def update_title(self) -> None:
        page_widget = cast(AssistantPage, self._ui.stack.get_visible_child())
        self.set_title(page_widget.title)

    def _hide_buttons(self) -> None:
        self.set_default_widget(None)
        for button, _complete in self._buttons.values():
            button.set_visible(False)

    def _set_buttons_visible(self) -> None:
        page_name = self._ui.stack.get_visible_child_name()
        assert page_name is not None
        default = None
        if self._button_visible_func is None:
            buttons = self._pages[page_name].get_visible_buttons()
            if buttons is not None:
                if len(buttons) == 1:
                    default = buttons[0]
                else:
                    default = self._pages[page_name].get_default_button()
        else:
            buttons = self._button_visible_func(self, page_name)

        self._update_page_complete()

        if buttons is None:
            return

        for button_name in buttons:
            button, _complete = self._buttons[button_name]
            button.set_visible(True)

        if default is not None:
            self.set_default_button(default)

    def set_button_visible_func(self, func: Callable[..., list[str]]) -> None:
        self._button_visible_func = func

    def set_default_button(self, button_name: str) -> None:
        button, _complete = self._buttons[button_name]
        self.set_default_widget(button)

    def add_button(
        self,
        name: str,
        label: str,
        css_class: str | None = None,
        complete: bool = False,
    ) -> None:
        button = Gtk.Button(label=label, visible=False)
        self._connect(button, "clicked", self.__on_button_clicked)
        if css_class is not None:
            button.add_css_class(css_class)
        self._buttons[name] = (button, complete)
        self._ui.action_area.append(button)

    def add_pages(self, pages: dict[str, AssistantPage]):
        for name, widget in pages.items():
            self._pages[name] = widget
            self._connect(widget, "update-page-complete", self._update_page_complete)
            self._ui.stack.add_named(widget, name)

    @overload
    def add_default_page(self, name: Literal["success"]) -> AssistantSuccessPage: ...

    @overload
    def add_default_page(self, name: Literal["error"]) -> AssistantErrorPage: ...

    @overload
    def add_default_page(self, name: Literal["progress"]) -> AssistantProgressPage: ...

    def add_default_page(self, name: str) -> AssistantPage:
        if name == "success":
            page = AssistantSuccessPage()
        elif name == "error":
            page = AssistantErrorPage()
        elif name == "progress":
            page = AssistantProgressPage()
        else:
            raise ValueError("Unknown page: %s" % name)

        self._pages[name] = page
        self._ui.stack.add_named(page, name)
        return page

    def get_current_page(self) -> str:
        name = self._ui.stack.get_visible_child_name()
        assert name is not None
        return name

    def show_last_page(self) -> None:
        if self._last_page_name is None:
            return
        self.show_page(self._last_page_name, Gtk.StackTransitionType.SLIDE_RIGHT)

    def show_page(
        self,
        name: str,
        transition: Gtk.StackTransitionType = Gtk.StackTransitionType.NONE,
    ) -> None:
        if self._ui.stack.get_visible_child_name() == name:
            return
        self._hide_buttons()
        self._ui.stack.set_visible_child_full(name, transition)

    def _on_visible_child_name(self, stack: Gtk.Stack, _param: str) -> None:
        if stack.get_visible_child_name() is None:
            # Happens for some reason when adding the first page
            return

        self._last_page_name = self._get_current_page_name
        self._get_current_page_name = stack.get_visible_child_name()

        self.update_title()
        self._set_buttons_visible()
        self.emit("page-changed", self._get_current_page_name)

    def __on_button_clicked(self, button: Gtk.Button) -> None:
        for button_name, button_data in self._buttons.items():
            button_ = button_data[0]
            if button_ == button:
                self.emit("button-clicked", button_name)
                return

    def _release_pages(self) -> None:
        for page in self._pages.values():
            page.run_destroy()
        self._pages.clear()


class DialogAssistant(Adw.Dialog, EventHelper, AssistantController):
    __gsignals__ = _ASSISTANT_SIGNALS.copy()

    def __init__(self, name: str, content_width: int, content_height: int) -> None:
        Adw.Dialog.__init__(
            self,
            content_width=content_width,
            content_height=content_height,
            follows_content_size=False,
        )
        SignalManager.__init__(self)
        EventHelper.__init__(self)
        self.set_size_request(MIN_WINDOW_WIDTH, MIN_WINDOW_HEIGHT)
        self.set_name(name)
        self._destroyed = False
        self.setup_assistant("dialog-margin")
        # Runs after any handler a subclass connects to "closed"
        self._connect_after(self, "closed", self._on_dialog_closed)

    def _set_assistant_widget(self, toolbar: Adw.ToolbarView) -> None:
        self.set_child(toolbar)

    def _on_dialog_closed(self, _dialog: Adw.Dialog) -> None:
        self._destroyed = True
        self.unregister_events()
        self._disconnect_all()
        self._release_pages()
        app.check_finalize(self)


class Assistant(GajimAppWindow, EventHelper, AssistantController):  # ty: ignore[invalid-method-override]
    __gsignals__ = _ASSISTANT_SIGNALS.copy()

    def __init__(
        self,
        name: str = "Assistant",
        transient_for: Gtk.Window | None = None,
        width: int = 550,
        height: int = 400,
        transition_duration: int = 200,
        modal: bool = False,
    ) -> None:
        GajimAppWindow.__init__(
            self,
            name=name,
            transient_for=transient_for,
            default_width=width,
            default_height=height,
            modal=modal,
        )

        EventHelper.__init__(self)
        self.setup_assistant("window-padding", transition_duration=transition_duration)

    def _set_assistant_widget(self, toolbar: Adw.ToolbarView) -> None:
        self.set_content(toolbar)

    def _cleanup(self) -> None:
        self.unregister_events()
        self._release_pages()
        del self._pages
        self._buttons.clear()
        del self._buttons
        del self._button_visible_func
        self.run_dispose()


class AssistantPage(Gtk.Box, SignalManager):
    __gtype_name__ = "AssistantPage"
    __gsignals__ = {
        "update-page-complete": (GObject.SignalFlags.RUN_LAST, None, ()),
    }

    def __init__(self) -> None:
        Gtk.Box.__init__(
            self,
            orientation=Gtk.Orientation.VERTICAL,
            spacing=18,
            valign=Gtk.Align.CENTER,
        )
        SignalManager.__init__(self)

        self.title: str = ""
        self.complete: bool = True

    def run_destroy(self) -> None:
        self._disconnect_all()
        app.check_finalize(self)

    def get_visible_buttons(self) -> list[str] | None:
        return None

    def get_default_button(self) -> str | None:
        return None

    def set_complete(self, complete: bool) -> None:
        if self.complete == complete:
            return

        self.complete = complete
        self.emit("update-page-complete")

    def update_page_complete(self) -> None:
        self.emit("update-page-complete")


class DefaultPage(AssistantPage):
    __gtype_name__ = "AssistantDefaultPage"

    def __init__(
        self, icon_name: str | None = None, icon_css_class: str | None = None
    ) -> None:
        AssistantPage.__init__(self)

        # Use prepend for adding heading, icon, and label instead of append.
        # Classes inheriting from this base class may add widgets via template,
        # and these widgets would be rendered first when using append here.

        self._label = Gtk.Label(
            wrap=True,
            wrap_mode=Pango.WrapMode.WORD_CHAR,
            max_width_chars=50,
            halign=Gtk.Align.CENTER,
            justify=Gtk.Justification.CENTER,
        )
        self.prepend(self._label)

        top_box = Gtk.Box(spacing=12, halign=Gtk.Align.CENTER)
        self.prepend(top_box)
        if icon_name is not None:
            icon = Gtk.Image.new_from_icon_name(icon_name)
            icon.set_pixel_size(24)
            if icon_css_class is not None:
                icon.add_css_class(icon_css_class)
            top_box.append(icon)

        self._heading = Gtk.Label(
            max_width_chars=30,
            wrap=True,
            halign=Gtk.Align.CENTER,
            justify=Gtk.Justification.CENTER,
        )
        self._heading.add_css_class("title-1")
        top_box.append(self._heading)

    def set_heading(self, heading: str) -> None:
        self._heading.set_text(heading)

    def set_text(self, text: str) -> None:
        self._label.set_text(text)

    def set_title(self, title: str) -> None:
        self.title = title


class AssistantErrorPage(DefaultPage):
    __gtype_name__ = "AssistantErrorPage"

    def __init__(self) -> None:
        DefaultPage.__init__(
            self, icon_name="lucide-circle-x-symbolic", icon_css_class="error"
        )


class AssistantSuccessPage(DefaultPage):
    __gtype_name__ = "AssistantSuccessPage"

    def __init__(self) -> None:
        DefaultPage.__init__(
            self, icon_name="lucide-check-symbolic", icon_css_class="success"
        )


class AssistantProgressPage(AssistantPage):
    __gtype_name__ = "AssistantProgressPage"

    def __init__(self) -> None:
        AssistantPage.__init__(self)

        self._label = Gtk.Label(
            wrap=True,
            max_width_chars=50,
            halign=Gtk.Align.CENTER,
            justify=Gtk.Justification.CENTER,
        )

        spinner = Adw.Spinner()
        self.append(spinner)
        self.append(self._label)

    def set_text(self, text: str) -> None:
        self._label.set_text(text)

    def set_title(self, title: str) -> None:
        self.title = title
