"""'Import & Security' placeholder page displaying safety red lines."""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk  # noqa: E402

from theme_craft.core.service import ThemeCraftService  # noqa: E402
from theme_craft.ui.presenters import build_import_security_view  # noqa: E402


def build_import_security_page(
    service: ThemeCraftService | None = None,
) -> Gtk.Widget:
    """Build the 'Import & Security' ``Adw.StatusPage`` with red lines.

    Args:
        service: Optional facade instance providing safety metadata.

    Returns:
        Root GTK widget for the import and security page.
    """
    view = build_import_security_view(service)
    status = Adw.StatusPage(
        icon_name=view.icon_name,
        title=view.title,
        description=view.description,
    )

    group = Adw.PreferencesGroup(title="核心安全红线")
    for line in view.red_lines:
        row = Adw.ActionRow()
        row.set_use_markup(False)
        row.set_title(line)
        group.add(row)

    clamp = Adw.Clamp(maximum_size=640, child=group)
    status.set_child(clamp)
    return status
