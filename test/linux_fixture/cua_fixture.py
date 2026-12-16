#!/usr/bin/env python3
"""Deterministic GTK3 fixture app for the Linux computer-use helper.

Mirrors test/CuaFixtureApp (Windows WPF) closely enough for the benchmark and
feature examples: Name entry, status label, toggle, choice combo, list box,
password entry, credential label, Apply/Open dialog/Reset buttons, async Apply
with a progress bar, modal Fixture Dialog, footer label, and a clickable OCR
text label.

The app name/id is "cua-fixture" (set by the cua-fixture launcher via argv[0]
and by GLib.set_prgname). The window title is "CUA Fixture App" on both
platforms, so title-substring targeting works everywhere.
"""
import sys

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

APP_TITLE = "CUA Fixture App"
APP_ID = "cua-fixture"
OCR_TEXT = "Fixture OCR 8642"
FOOTER_TEXT = "Fixture footer: alpha bravo charlie 42"
CREDENTIAL_TEXT = "api_key=DEMO-ONLY-NOT-A-REAL-KEY-12345"


def set_accessible_name(widget, name):
    acc = widget.get_accessible()
    if acc is not None:
        acc.set_name(name)
    return widget


class FixtureWindow(Gtk.Window):
    def __init__(self):
        super().__init__(title=APP_TITLE)
        self.set_default_size(820, 690)
        self.set_border_width(20)

        self.dialog = None
        self.progress_value = 0.0
        self.progress_timer = 0
        self.apply_timer = 0
        self.apply_generation = 0

        grid = Gtk.Grid(column_spacing=12, row_spacing=10)
        self.add(grid)

        title = Gtk.Label(label=APP_TITLE)
        title.set_xalign(0)
        title.set_markup("<span size='x-large' weight='bold'>%s</span>" % APP_TITLE)
        grid.attach(title, 0, 0, 2, 1)

        grid.attach(self._row_label("Name"), 0, 1, 1, 1)
        self.name_entry = Gtk.Entry()
        set_accessible_name(self.name_entry, "Name")
        grid.attach(self.name_entry, 1, 1, 1, 1)

        grid.attach(self._row_label("Status"), 0, 2, 1, 1)
        self.status_label = Gtk.Label(label="Idle")
        self.status_label.set_xalign(0)
        grid.attach(self.status_label, 1, 2, 1, 1)

        self.enable_check = Gtk.CheckButton(label="Enable feature")
        grid.attach(self.enable_check, 1, 3, 1, 1)

        grid.attach(self._row_label("Choice"), 0, 4, 1, 1)
        self.choice_combo = Gtk.ComboBoxText()
        for item in ("Alpha", "Beta", "Gamma"):
            self.choice_combo.append_text(item)
        self.choice_combo.set_active(0)
        set_accessible_name(self.choice_combo, "Choice")
        grid.attach(self.choice_combo, 1, 4, 1, 1)

        grid.attach(self._row_label("Items"), 0, 5, 1, 1)
        self.items_list = Gtk.ListBox()
        self.items_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.items_list.set_size_request(-1, 110)
        set_accessible_name(self.items_list, "Items")
        self.item_rows = []
        for label in ("First item", "Second item", "Third item"):
            row = Gtk.ListBoxRow()
            row_label = Gtk.Label(label=label)
            row_label.set_xalign(0)
            row_label.set_margin_start(8)
            row_label.set_margin_end(8)
            row_label.set_margin_top(4)
            row_label.set_margin_bottom(4)
            row.add(row_label)
            set_accessible_name(row, label)
            self.items_list.add(row)
            self.item_rows.append(row)
        list_scroll = Gtk.ScrolledWindow()
        list_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        list_scroll.set_size_request(-1, 110)
        list_scroll.add(self.items_list)
        grid.attach(list_scroll, 1, 5, 1, 1)

        grid.attach(self._row_label("Secret password"), 0, 6, 1, 1)
        self.secret_entry = Gtk.Entry()
        self.secret_entry.set_visibility(False)
        set_accessible_name(self.secret_entry, "Secret password")
        grid.attach(self.secret_entry, 1, 6, 1, 1)

        grid.attach(self._row_label("Credential label"), 0, 7, 1, 1)
        self.credential_label = Gtk.Label(label=CREDENTIAL_TEXT)
        self.credential_label.set_xalign(0)
        grid.attach(self.credential_label, 1, 7, 1, 1)

        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.apply_button = Gtk.Button(label="Apply")
        self.apply_button.connect("clicked", self.on_apply)
        self.dialog_button = Gtk.Button(label="Open dialog")
        self.dialog_button.connect("clicked", self.on_open_dialog)
        self.reset_button = Gtk.Button(label="Reset")
        self.reset_button.connect("clicked", self.on_reset)
        buttons.pack_start(self.apply_button, False, False, 0)
        buttons.pack_start(self.dialog_button, False, False, 0)
        buttons.pack_start(self.reset_button, False, False, 0)
        grid.attach(buttons, 1, 8, 1, 1)

        self.progress = Gtk.ProgressBar()
        self.progress.set_fraction(0.0)
        self.progress.set_size_request(-1, 14)
        set_accessible_name(self.progress, "Progress")
        grid.attach(self.progress, 0, 9, 2, 1)

        self.footer_label = Gtk.Label(label=FOOTER_TEXT)
        self.footer_label.set_xalign(0)
        self.footer_label.set_margin_top(4)
        grid.attach(self.footer_label, 0, 10, 2, 1)

        # Clickable visible text label (stands in for the WPF OCR-only bitmap).
        # The text is exposed semantically so click_text works without Tesseract,
        # and it is also visible for OCR-based tests.
        self.ocr_eventbox = Gtk.EventBox()
        ocr_label = Gtk.Label(label=OCR_TEXT)
        ocr_label.set_margin_start(10)
        ocr_label.set_margin_end(10)
        ocr_label.set_margin_top(6)
        ocr_label.set_margin_bottom(6)
        ocr_label.set_markup("<span size='xx-large' weight='bold'>%s</span>" % OCR_TEXT)
        acc = ocr_label.get_accessible()
        if acc is not None:
            acc.set_description("OCR bitmap")
        self.ocr_label = ocr_label
        self.ocr_eventbox.add(ocr_label)
        self.ocr_eventbox.set_size_request(400, 64)
        self.ocr_eventbox.add_events(Gdk.EventMask.BUTTON_PRESS_MASK)
        self.ocr_eventbox.connect("button-press-event", self.on_ocr_click)
        ocr_wrap = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        ocr_wrap.set_margin_top(12)
        ocr_wrap.pack_start(self.ocr_eventbox, False, False, 0)
        grid.attach(ocr_wrap, 0, 11, 2, 1)

        self.connect("destroy", self.on_destroy)

    @staticmethod
    def _row_label(text):
        label = Gtk.Label(label=text)
        label.set_xalign(0)
        label.set_valign(Gtk.Align.CENTER)
        return label

    def set_status(self, text):
        self.status_label.set_text(text)

    def cancel_timers(self):
        if self.progress_timer:
            GLib.source_remove(self.progress_timer)
            self.progress_timer = 0
        if self.apply_timer:
            GLib.source_remove(self.apply_timer)
            self.apply_timer = 0

    def start_progress(self):
        if self.progress_timer:
            GLib.source_remove(self.progress_timer)
            self.progress_timer = 0
        self.progress_value = 0.0
        self.progress.set_fraction(0.0)

        def tick():
            self.progress_value = min(1.0, self.progress_value + 0.1)
            self.progress.set_fraction(self.progress_value)
            if self.progress_value >= 1.0:
                self.progress_timer = 0
                return False
            return True

        self.progress_timer = GLib.timeout_add(40, tick)

    def on_apply(self, _button):
        self.set_status("Applying...")
        self.start_progress()
        self.apply_generation += 1
        gen = self.apply_generation
        if self.apply_timer:
            GLib.source_remove(self.apply_timer)
            self.apply_timer = 0

        def finish():
            self.apply_timer = 0
            if gen == self.apply_generation:
                self.set_status("Applied: %s" % self.name_entry.get_text())
            return False

        self.apply_timer = GLib.timeout_add(450, finish)

    def on_reset(self, _button):
        self.apply_generation += 1
        self.cancel_timers()
        self.progress_value = 0.0
        self.progress.set_fraction(0.0)
        self.name_entry.set_text("")
        self.set_status("Idle")
        self.enable_check.set_active(False)
        self.choice_combo.set_active(0)
        self.items_list.unselect_all()
        self.secret_entry.set_text("")

    def on_ocr_click(self, _widget, _event):
        self.set_status("OCR image clicked")
        return True

    def on_open_dialog(self, _button):
        if self.dialog is not None:
            self.dialog.present()
            return
        dialog = Gtk.Dialog(title="Fixture Dialog", transient_for=self, modal=True)
        dialog.set_default_size(360, 180)
        dialog.set_destroy_with_parent(True)
        area = dialog.get_content_area()
        area.set_border_width(20)
        area.set_spacing(16)
        message = Gtk.Label(label="Confirm fixture action?")
        message.set_xalign(0)
        area.add(message)
        ok = dialog.add_button("Dialog OK", Gtk.ResponseType.OK)
        set_accessible_name(ok, "Dialog OK")
        dialog.connect("response", self.on_dialog_response)
        dialog.connect("destroy", self.on_dialog_destroy)
        self.dialog = dialog
        dialog.show_all()

    def on_dialog_response(self, dialog, response):
        if response == Gtk.ResponseType.OK:
            self.set_status("Dialog accepted")
        dialog.destroy()

    def on_dialog_destroy(self, _dialog):
        self.dialog = None

    def on_destroy(self, _widget):
        self.cancel_timers()
        Gtk.main_quit()


def main():
    GLib.set_prgname(APP_ID)
    GLib.set_application_name(APP_TITLE)
    win = FixtureWindow()
    win.show_all()
    # Keep initial keyboard focus off the text entry so its blinking caret does
    # not register as continuous screen changes in idle observations.
    GLib.idle_add(lambda: (win.apply_button.grab_focus(), False)[1])
    Gtk.main()
    return 0


if __name__ == "__main__":
    sys.exit(main())
