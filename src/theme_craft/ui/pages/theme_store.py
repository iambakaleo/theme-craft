"""'Theme Store' page: search, tag filter, streaming download & preflight."""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk  # noqa: E402

from theme_craft.core.service import ThemeCraftService  # noqa: E402
from theme_craft.core.store_api import (  # noqa: E402
    NullStoreProvider,
    ThemeStoreProvider,
)
from theme_craft.models import (  # noqa: E402
    ImportReport,
    PreparedStoreInstall,
    StoreSource,
)
from theme_craft.ui.context import (  # noqa: E402
    UiContext,
    schedule_on_gtk_main,
)
from theme_craft.ui.dialogs import (  # noqa: E402
    present_import_preflight_dialog,
    prompt_missing_profile_extensions,
)
from theme_craft.ui.i18n import tr  # noqa: E402
from theme_craft.ui.presenters import (  # noqa: E402
    StoreCardViewModel,
    StoreDownloadProgressViewModel,
    StorePageViewModel,
    build_store_view,
    format_download_progress,
)


class _ThemeStorePageController:
    """Manage search, tag filtering, download progress and store cards."""

    def __init__(
        self,
        *,
        service: ThemeCraftService | None,
        ctx: UiContext | None,
        provider_override: ThemeStoreProvider | None,
    ) -> None:
        """Assemble the store toolbar, progress bar and card container."""
        self._service = service
        self._ctx = ctx
        self._provider_override = provider_override
        self._tags: tuple[str, ...] = ()
        self._updating_tags = False
        self._install_buttons: list[Gtk.Button] = []

        self.root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self._status_label = Gtk.Label(
            xalign=0.0,
            hexpand=True,
            wrap=True,
        )
        self._status_label.add_css_class("caption")
        self._status_label.add_css_class("dim-label")

        self._search_entry = Gtk.SearchEntry(
            placeholder_text=tr("搜索主题名称、简介、作者或风格标签…"),
            hexpand=True,
        )
        self._tag_model = Gtk.StringList.new([tr("全部风格")])
        self._tag_dropdown = Gtk.DropDown(model=self._tag_model)
        self._refresh_btn = Gtk.Button(label=tr("刷新"))

        self._progress_box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=6,
            visible=False,
        )
        self._progress_bar = Gtk.ProgressBar(show_text=True)
        self._progress_box.append(self._progress_bar)

        self._cards_host = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=12,
            vexpand=True,
        )

        self._build_layout()
        if self._ctx is not None:
            self._ctx.register_refresh(self.refresh)
            self._ctx.register_page_busy(self._on_busy_changed)
        self.refresh()

    def _build_layout(self) -> None:
        """Wire search, tag filter, refresh button and scrollable body."""
        self._search_entry.connect("search-changed", self._on_filter_changed)
        self._tag_dropdown.connect("notify::selected", self._on_tag_selected)
        self._refresh_btn.connect("clicked", self._on_refresh_clicked)

        filter_row = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=8,
        )
        filter_row.append(self._search_entry)
        filter_row.append(self._tag_dropdown)
        filter_row.append(self._refresh_btn)

        header_box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=8,
            margin_top=16,
            margin_bottom=4,
            margin_start=12,
            margin_end=12,
        )
        header_box.append(self._status_label)
        header_box.append(filter_row)
        header_box.append(self._progress_box)

        body_box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=12,
            margin_top=8,
            margin_bottom=24,
            margin_start=12,
            margin_end=12,
        )
        body_box.append(self._cards_host)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        content.append(Adw.Clamp(maximum_size=720, child=header_box))
        content.append(Adw.Clamp(maximum_size=720, child=body_box))

        scrolled = Gtk.ScrolledWindow(
            hscrollbar_policy=Gtk.PolicyType.NEVER,
            vexpand=True,
            child=content,
        )
        self.root.append(scrolled)

    def _active_target(
        self,
    ) -> ThemeCraftService | ThemeStoreProvider:
        """Return the store target (provider override or service facade)."""
        if self._provider_override is not None:
            return self._provider_override
        if self._service is not None:
            return self._service
        return NullStoreProvider()

    def _selected_tag(self) -> str | None:
        """Return the currently chosen style tag, or ``None`` for all."""
        idx = int(self._tag_dropdown.get_selected())
        if idx <= 0 or idx > len(self._tags):
            return None
        return self._tags[idx - 1]

    def _sync_tag_dropdown(self, available_tags: tuple[str, ...]) -> None:
        """Rebuild ``Gtk.StringList`` only when catalog tags change."""
        if available_tags == self._tags:
            return
        previous = self._selected_tag()
        self._updating_tags = True
        try:
            self._tags = available_tags
            self._tag_model = Gtk.StringList.new(
                [tr("全部风格"), *available_tags]
            )
            self._tag_dropdown.set_model(self._tag_model)
            if previous and previous in available_tags:
                self._tag_dropdown.set_selected(
                    available_tags.index(previous) + 1
                )
            else:
                self._tag_dropdown.set_selected(0)
        finally:
            self._updating_tags = False

    def _on_filter_changed(self, _entry: Gtk.SearchEntry) -> None:
        """Re-filter visible cards when search text changes."""
        self.refresh()

    def _on_tag_selected(
        self, _dropdown: Gtk.DropDown, _pspec: object
    ) -> None:
        """Re-filter visible cards when the tag dropdown changes."""
        if not self._updating_tags:
            self.refresh()

    def _on_refresh_clicked(self, _button: Gtk.Button) -> None:
        """Reload catalog (off-thread when remote) and show toast."""
        if self._ctx is None or self._service is None:
            self.refresh()
            return
        settings = self._service.get_settings()
        if (
            self._provider_override is None
            and settings.store_source is StoreSource.REMOTE
        ):
            self._refresh_remote_async()
            return
        self._ctx.refresh_all()
        self._ctx.show_toast(tr("已刷新主题商店目录"))

    def _refresh_remote_async(self) -> None:
        """Fetch remote HTTPS catalog on the worker thread without UI stall."""
        if self._ctx is None or self._service is None:
            return
        ctx = self._ctx
        query = self._search_entry.get_text()
        tag = self._selected_tag()

        def _work() -> StorePageViewModel:
            return build_store_view(ctx.service, query=query, tag=tag)

        def _done(view: StorePageViewModel) -> None:
            self._render_view(view)
            ctx.show_toast(tr("已从远程 HTTPS 仓库刷新主题目录"))

        ctx.run_task(tr("正在拉取远程主题商店目录"), _work, on_done=_done)

    def refresh(self) -> None:
        """Query the active store view model and rebuild card widgets."""
        installed = (
            self._service.list_profiles()
            if self._service is not None
            and self._provider_override is not None
            else None
        )
        view = build_store_view(
            self._active_target(),
            query=self._search_entry.get_text(),
            tag=self._selected_tag(),
            installed_profiles=installed,
            service=self._service,
        )
        self._render_view(view)

    def _render_view(self, view: StorePageViewModel) -> None:
        """Apply ``view`` onto status bar, tag dropdown and card host."""
        self._status_label.set_label(view.status_summary)
        self._sync_tag_dropdown(view.available_tags)
        self._install_buttons.clear()

        while (child := self._cards_host.get_first_child()) is not None:
            self._cards_host.remove(child)

        if not view.available or not view.cards:
            status_page = Adw.StatusPage(
                icon_name=view.placeholder.icon_name,
                title=view.placeholder.title,
                description=view.placeholder.description,
                vexpand=True,
            )
            self._cards_host.append(status_page)
            self._sync_sensitivity(
                self._ctx.runner.is_busy if self._ctx is not None else False
            )
            return

        for card in view.cards:
            self._cards_host.append(self._build_card_widget(card))
        self._sync_sensitivity(
            self._ctx.runner.is_busy if self._ctx is not None else False
        )

    def _build_card_widget(self, card: StoreCardViewModel) -> Gtk.Widget:
        """Construct one Libadwaita styled card for ``card``."""
        outer = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=8,
        )
        outer.add_css_class("card")

        inner = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=8,
            margin_top=14,
            margin_bottom=14,
            margin_start=16,
            margin_end=16,
        )

        top_row = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=8,
        )
        title_label = Gtk.Label(
            label=card.title,
            xalign=0.0,
            hexpand=True,
            wrap=True,
        )
        title_label.add_css_class("heading")
        top_row.append(title_label)

        for badge in card.badges:
            badge_lbl = Gtk.Label(label=badge, valign=Gtk.Align.CENTER)
            badge_lbl.add_css_class("caption")
            badge_lbl.add_css_class("accent")
            top_row.append(badge_lbl)

        if card.is_installed and card.missing_extensions:
            repair_btn = Gtk.Button(
                label=tr("补齐扩展"),
                valign=Gtk.Align.CENTER,
            )
            repair_btn.add_css_class("suggested-action")
            repair_btn.set_tooltip_text(
                tr(
                    "缺少 {count} 项配套扩展，"
                    "点击一键下载安装（无需覆盖重导方案）",
                    count=len(card.missing_extensions),
                )
            )
            repair_btn.connect(
                "clicked",
                lambda _b, vm=card: self._on_repair_extensions_clicked(vm),
            )
            self._install_buttons.append(repair_btn)
            top_row.append(repair_btn)

        install_btn = Gtk.Button(
            label=card.action_label,
            valign=Gtk.Align.CENTER,
        )
        if not card.is_installed:
            install_btn.add_css_class("suggested-action")
        install_btn.connect(
            "clicked", lambda _b, vm=card: self._on_install_clicked(vm)
        )
        self._install_buttons.append(install_btn)
        top_row.append(install_btn)

        desc_label = Gtk.Label(
            label=card.description,
            xalign=0.0,
            wrap=True,
        )

        footer = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=6,
        )
        meta_label = Gtk.Label(
            label=card.metadata_line,
            xalign=0.0,
            hexpand=True,
            wrap=True,
        )
        meta_label.add_css_class("caption")
        meta_label.add_css_class("dim-label")
        footer.append(meta_label)

        for tag in card.tags:
            tag_lbl = Gtk.Label(label=f"#{tag}", valign=Gtk.Align.CENTER)
            tag_lbl.add_css_class("caption")
            tag_lbl.add_css_class("dim-label")
            footer.append(tag_lbl)

        inner.append(top_row)
        inner.append(desc_label)
        inner.append(footer)
        outer.append(inner)
        return outer

    def _apply_progress_on_main(
        self, vm: StoreDownloadProgressViewModel
    ) -> None:
        """Update ``Gtk.ProgressBar`` on the GTK main loop."""
        self._progress_box.set_visible(True)
        self._progress_bar.set_text(vm.label)
        if vm.indeterminate:
            self._progress_bar.pulse()
        else:
            self._progress_bar.set_fraction(vm.fraction)

    def _on_repair_extensions_clicked(self, card: StoreCardViewModel) -> None:
        """Open missing-extension install prompt directly for ``card``."""
        if self._ctx is None:
            return
        prompt_missing_profile_extensions(self._ctx, card.item_id, card.title)

    def _on_install_clicked(self, card: StoreCardViewModel) -> None:
        """Download & SHA-256-verify in worker thread, then open preflight."""
        if self._ctx is None:
            return
        ctx = self._ctx
        initial = format_download_progress(card.title, 0, 0)
        self._apply_progress_on_main(initial)

        def _on_progress(downloaded: int, total: int) -> None:
            prog_vm = format_download_progress(card.title, downloaded, total)
            schedule_on_gtk_main(
                lambda vm=prog_vm: self._apply_progress_on_main(vm)
            )

        def _work() -> PreparedStoreInstall:
            return ctx.service.prepare_store_install(
                card.item_id,
                on_progress=_on_progress,
            )

        def _on_imported(imported: ImportReport) -> None:
            prompt_missing_profile_extensions(
                ctx,
                imported.profile.profile_id,
                imported.profile.name,
            )

        def _done(prepared: PreparedStoreInstall) -> None:
            self._progress_box.set_visible(False)
            present_import_preflight_dialog(
                ctx,
                prepared.inspection,
                cleanup_archive=lambda: ctx.service.cleanup_prepared_install(
                    prepared
                ),
                on_imported=_on_imported,
            )

        started = ctx.run_task(
            tr("正在下载并校验「{title}」", title=card.title),
            _work,
            on_done=_done,
        )
        if not started:
            self._progress_box.set_visible(False)

    def _on_busy_changed(self, is_busy: bool, _label: str) -> None:
        """Hide stale progress bar when idle and toggle control sensitivity."""
        if not is_busy:
            self._progress_box.set_visible(False)
        self._sync_sensitivity(is_busy)

    def _sync_sensitivity(self, is_busy: bool) -> None:
        """Enable or disable controls according to active task state."""
        can_filter = not is_busy
        can_install = not is_busy and self._ctx is not None
        self._search_entry.set_sensitive(can_filter)
        self._tag_dropdown.set_sensitive(can_filter)
        self._refresh_btn.set_sensitive(can_filter)
        for btn in self._install_buttons:
            btn.set_sensitive(can_install)


def build_theme_store_page(
    provider: ThemeStoreProvider | None = None,
    *,
    service: ThemeCraftService | None = None,
    ctx: UiContext | None = None,
) -> Gtk.Widget:
    """Build the interactive 'Theme Store' page (or placeholder if disabled).

    Args:
        provider: Optional store provider override; when ``None`` and
            ``service`` is provided, resolves dynamically from store settings.
        service: Optional core service facade.
        ctx: Optional shared window UI context.

    Returns:
        Root GTK widget for Tab 2.
    """
    resolved_service = (
        service
        if service is not None
        else (ctx.service if ctx is not None else None)
    )
    if resolved_service is None and ctx is None:
        active = provider if provider is not None else NullStoreProvider()
        if not active.available:
            view = build_store_view(active)
            return Adw.StatusPage(
                icon_name=view.placeholder.icon_name,
                title=view.placeholder.title,
                description=view.placeholder.description,
            )
    if ctx is None and resolved_service is not None:
        host = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        standalone_ctx = UiContext(
            service=resolved_service, parent_widget=host
        )
        controller = _ThemeStorePageController(
            service=resolved_service,
            ctx=standalone_ctx,
            provider_override=provider,
        )
        host.append(controller.root)
        return host
    return _ThemeStorePageController(
        service=resolved_service,
        ctx=ctx,
        provider_override=provider,
    ).root
