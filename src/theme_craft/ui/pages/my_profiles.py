"""'My Profiles' page: read-only list of profiles from ThemeCraftService."""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk  # noqa: E402

from theme_craft.core.service import ThemeCraftService  # noqa: E402
from theme_craft.ui.presenters import (  # noqa: E402
    ProfileRowViewModel,
    build_my_profiles_view,
)


def build_my_profiles_page(service: ThemeCraftService) -> Gtk.Widget:
    """Build the 'My Profiles' page widget.

    Shows an ``Adw.StatusPage`` guiding the user to run ``backup-native``
    when no profiles exist, or a read-only ``Adw.PreferencesPage`` listing
    every profile with active/locked badges.

    Args:
        service: Facade used to query stored profiles.

    Returns:
        Root GTK widget for the stack page.
    """
    view = build_my_profiles_view(service)
    if view.empty_state is not None:
        return Adw.StatusPage(
            icon_name=view.empty_state.icon_name,
            title=view.empty_state.title,
            description=view.empty_state.description,
        )

    page = Adw.PreferencesPage()
    group = Adw.PreferencesGroup(
        title="已保存的主题方案",
        description=(
            "第一期仅提供只读展示；"
            "请使用 theme-craft 命令行工具执行切换或回滚。"
        ),
    )
    for row_vm in view.rows:
        group.add(_build_action_row(row_vm))
    page.add(group)
    return page


def _build_action_row(row_vm: ProfileRowViewModel) -> Adw.ActionRow:
    """Create one read-only ``Adw.ActionRow`` with status badges."""
    row = Adw.ActionRow()
    row.set_use_markup(False)
    row.set_title(row_vm.title)
    row.set_subtitle(row_vm.subtitle)
    for badge in row_vm.badges:
        label = Gtk.Label(label=badge, valign=Gtk.Align.CENTER)
        label.add_css_class("caption")
        label.add_css_class(_badge_css_class(badge))
        row.add_suffix(label)
    return row


def _badge_css_class(badge: str) -> str:
    """Choose a semantic Libadwaita style class for ``badge``."""
    if badge == "当前":
        return "accent"
    if badge == "损坏":
        return "error"
    return "dim-label"
