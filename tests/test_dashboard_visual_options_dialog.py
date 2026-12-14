from __future__ import annotations

import importlib.util
import json

import pytest

if importlib.util.find_spec("PyQt6") is None:  # pragma: no cover - optional local test runtime.
    QApplication = None
    QBuffer = None
    QColor = None
    QImage = None
    QIODevice = None
    _DIALOG_MODULE = None
    PYQT_IMPORT_ERROR = ModuleNotFoundError("PyQt6 is not installed")
    DIALOG_IMPORT_ERROR = None
else:
    from PyQt6.QtCore import QBuffer, QIODevice
    from PyQt6.QtGui import QColor, QImage
    from PyQt6.QtWidgets import QApplication

    import metroliza.ui.dashboard_visual_options_dialog as _DIALOG_MODULE  # noqa: F401
    PYQT_IMPORT_ERROR = None
    DIALOG_IMPORT_ERROR = None


_APP = None


def _qapp():
    global _APP
    if QApplication is None:
        pytest.skip(f"PyQt6 is unavailable in this environment: {PYQT_IMPORT_ERROR}")
    if DIALOG_IMPORT_ERROR is not None:
        pytest.skip(f"Dashboard visual dialog is unavailable: {DIALOG_IMPORT_ERROR}")
    _APP = QApplication.instance() or _APP or QApplication([])
    return _APP


def _stub_preview_builders(monkeypatch, dialog_module, captured_settings: list[dict] | None = None):
    monkeypatch.setattr(
        dialog_module,
        "build_dashboard_visual_preview_spec",
        lambda settings, *, chart_type, **_kwargs: {"data": [], "layout": {}, "config": {}},
    )
    monkeypatch.setattr(
        dialog_module,
        "build_dashboard_visual_preview_html",
        lambda _spec, **_kwargs: "",
    )

    def fake_preview_png(settings, *, chart_type, **_kwargs):
        if captured_settings is not None:
            captured_settings.append(settings)
        return None

    monkeypatch.setattr(dialog_module, "build_dashboard_visual_preview_png", fake_preview_png)


def test_dashboard_visual_dialog_preview_uses_current_palette_color(monkeypatch) -> None:
    _qapp()
    import metroliza.ui.dashboard_visual_options_dialog as dialog_module

    captured_palette: list[str] = []

    _stub_preview_builders(monkeypatch, dialog_module)
    monkeypatch.setattr(
        dialog_module,
        "build_dashboard_visual_preview_png",
        lambda settings, *, chart_type, **_kwargs: captured_palette.append(settings["palette"][0])
        or None,
    )
    dialog = dialog_module.DashboardVisualOptionsDialog(
        settings={
            "preset": "custom",
            "palette": ["#111111", "#222222", "#333333", "#444444", "#555555", "#666666"],
        },
        persist_on_accept=False,
    )
    try:
        dialog._preview_timer.stop()
        dialog._set_button_color(dialog._palette_buttons[0], "#abcdef")
        dialog._handle_control_changed()

        assert dialog._preview_timer.isActive()
        dialog._preview_timer.stop()
        dialog._refresh_preview()
        assert captured_palette[-1] == "#abcdef"
    finally:
        dialog.close()
        dialog.deleteLater()


def test_dashboard_visual_dialog_preserves_per_reference_widths_when_unchanged(monkeypatch) -> None:
    _qapp()
    import metroliza.ui.dashboard_visual_options_dialog as dialog_module

    _stub_preview_builders(monkeypatch, dialog_module)
    dialog = dialog_module.DashboardVisualOptionsDialog(
        settings={
            "preset": "custom",
            "reference_lines": {
                "lsl": {"color": "#111111", "dash": "dash", "width": 1.0},
                "usl": {"color": "#222222", "dash": "dot", "width": 3.0},
                "nominal": {"color": "#333333", "dash": "solid", "width": 5.0},
            },
        },
        persist_on_accept=False,
    )
    try:
        dialog._preview_timer.stop()
        settings = dialog.visual_settings()
        assert settings["reference_lines"]["lsl"]["width"] == 1.0
        assert settings["reference_lines"]["usl"]["width"] == 3.0
        assert settings["reference_lines"]["nominal"]["width"] == 5.0

        dialog.reference_width_spin.setValue(2.0)
        settings = dialog.visual_settings()
        assert settings["reference_lines"]["lsl"]["width"] == 2.0
        assert settings["reference_lines"]["usl"]["width"] == 2.0
        assert settings["reference_lines"]["nominal"]["width"] == 2.0
    finally:
        dialog.close()
        dialog.deleteLater()


def test_dashboard_visual_dialog_uses_real_preview_group_names(monkeypatch) -> None:
    _qapp()
    import metroliza.ui.dashboard_visual_options_dialog as dialog_module

    _stub_preview_builders(monkeypatch, dialog_module)
    dialog = dialog_module.DashboardVisualOptionsDialog(
        preview_group_names=("DUPA", "TEST123"),
        persist_on_accept=False,
    )
    try:
        dialog._preview_timer.stop()
        assert dialog._preview_series_labels == (
            "POPULATION",
            "DUPA",
            "TEST123",
            "Group 3",
            "Group 4",
        )
        assert "DUPA" in dialog._preview_color_buttons[1].toolTip()
        assert "TEST123" in dialog._preview_color_buttons[2].toolTip()
    finally:
        dialog.close()
        dialog.deleteLater()


def test_dashboard_visual_dialog_recipe_updates_controls_and_preview_swatches(monkeypatch) -> None:
    _qapp()
    import metroliza.ui.dashboard_visual_options_dialog as dialog_module

    _stub_preview_builders(monkeypatch, dialog_module)
    dialog = dialog_module.DashboardVisualOptionsDialog(persist_on_accept=False)
    try:
        dialog._preview_timer.stop()
        initial_swatches = [button.property("color") for button in dialog._preview_color_buttons]

        dialog._set_combo_data(dialog.preset_combo, "print")
        print_settings = dialog.visual_settings()
        print_swatches = [button.property("color") for button in dialog._preview_color_buttons]
        assert print_settings["preset"] == "print"
        assert dialog.palette_preset_combo.currentData() == "custom"
        assert dialog.distinguish_combo.currentData() == "always"
        assert print_swatches == [
            style["color"]
            for style in dialog_module.dashboard_visual_effective_series_styles(
                print_settings,
                labels=dialog_module._PREVIEW_SERIES_LABELS,
                chart_type="grouped_histogram",
            )
        ]
        assert print_swatches != initial_swatches

        dialog._set_combo_data(dialog.preset_combo, "colorblind_distinct")
        distinct_settings = dialog.visual_settings()
        distinct_swatches = [button.property("color") for button in dialog._preview_color_buttons]
        assert distinct_settings["recipe"] == "colorblind_distinct"
        assert distinct_settings["preset"] == "custom"
        assert dialog.palette_preset_combo.currentData() == "okabe_ito"
        assert distinct_settings["distinguish"] == "when_similar"
        assert distinct_swatches == [
            style["color"]
            for style in dialog_module.dashboard_visual_effective_series_styles(
                distinct_settings,
                labels=dialog_module._PREVIEW_SERIES_LABELS,
                chart_type="grouped_histogram",
            )
        ]
        assert distinct_swatches != print_swatches

        dialog._set_combo_data(dialog.preset_combo, "toned_report")
        toned_settings = dialog.visual_settings()
        assert toned_settings["recipe"] == "toned_report"
        assert toned_settings["preset"] == "custom"
        assert toned_settings["population_baseline"]["marker_size"] < toned_settings["comparison_focus"]["marker_size"]
    finally:
        dialog.close()
        dialog.deleteLater()


def test_dashboard_visual_dialog_recipe_refreshes_selected_element_controls(monkeypatch) -> None:
    _qapp()
    import metroliza.ui.dashboard_visual_options_dialog as dialog_module

    _stub_preview_builders(monkeypatch, dialog_module)
    dialog = dialog_module.DashboardVisualOptionsDialog(
        settings={
            "preset": "custom",
            "palette": ["#123456", "#222222", "#333333", "#444444", "#555555", "#666666"],
            "series_overrides": {"Group 1": {"color": "#123456"}},
        },
        persist_on_accept=False,
    )
    try:
        dialog._preview_timer.stop()
        dialog._selected_target = {
            "target": "series:group 1",
            "role": "series",
            "label": "Group 1",
            "chart_kind": "grouped_histogram",
            "capabilities": ["color", "opacity", "pattern_shape"],
            "style": {"color": "#123456", "opacity": 0.50},
        }
        dialog._load_selected_element_controls()
        assert dialog.element_color_button.property("color") == "#123456"

        dialog._set_combo_data(dialog.preset_combo, "toned_report")
        dialog._handle_preset_changed()

        expected = next(
            style
            for style in dialog_module.dashboard_visual_effective_series_styles(
                dialog.visual_settings(),
                labels=dialog._preview_series_labels,
                chart_type="grouped_histogram",
            )
            if style["label"] == "Group 1"
        )
        assert dialog.element_color_button.property("color") == expected["color"]
        assert dialog.element_color_button.property("color") != "#123456"
    finally:
        dialog.close()
        dialog.deleteLater()


def test_dashboard_visual_dialog_manual_edit_switches_recipe_to_custom(monkeypatch) -> None:
    _qapp()
    import metroliza.ui.dashboard_visual_options_dialog as dialog_module

    _stub_preview_builders(monkeypatch, dialog_module)
    dialog = dialog_module.DashboardVisualOptionsDialog(
        settings={"preset": "print"},
        persist_on_accept=False,
    )
    try:
        dialog._preview_timer.stop()
        assert dialog.visual_settings()["preset"] == "print"
        print_swatches = [button.property("color") for button in dialog._preview_color_buttons]

        dialog.marker_size_spin.setValue(dialog.marker_size_spin.value() + 0.5)

        assert dialog.preset_combo.currentData() == "custom"
        assert dialog.visual_settings()["preset"] == "custom"
        assert dialog.palette_preset_combo.currentData() == "custom"
        assert [button.property("color") for button in dialog._preview_color_buttons] == print_swatches
        assert dialog._preview_timer.isActive()
    finally:
        dialog.close()
        dialog.deleteLater()


def test_dashboard_visual_dialog_group_color_edit_updates_palette_and_chips(monkeypatch) -> None:
    _qapp()
    import metroliza.ui.dashboard_visual_options_dialog as dialog_module

    _stub_preview_builders(monkeypatch, dialog_module)
    dialog = dialog_module.DashboardVisualOptionsDialog(
        settings={"recipe": "toned_report"},
        persist_on_accept=False,
    )
    try:
        dialog._preview_timer.stop()
        dialog._selected_target = {
            "target": "series:group 2",
            "role": "series",
            "label": "Group 2",
            "capabilities": ["color", "opacity", "pattern_shape"],
            "style": {"color": "#d66e2f", "opacity": 0.50},
        }
        dialog._load_selected_element_controls()
        dialog._set_button_color(dialog.element_color_button, "#abcdef")

        dialog._apply_selected_element_style()

        settings = dialog.visual_settings()
        assert dialog.preset_combo.currentData() == "custom"
        assert settings["palette"][1] == "#abcdef"
        assert dialog._palette_buttons[1].property("color") == "#abcdef"
        assert dialog._preview_color_buttons[2].property("color") == "#abcdef"
        assert settings["population_baseline"]["draw_first"] is True
        assert settings["population_baseline"]["color"] == "#8a949e"
        assert settings["comparison_focus"]["outline_width"] > 0

        dialog._set_button_color(dialog._palette_buttons[0], "#010203")
        dialog._reset_selected_element_style()

        reset_settings = dialog.visual_settings()
        assert reset_settings["palette"][0] == "#010203"
        assert reset_settings["palette"][1] == "#d66e2f"
        assert dialog._palette_buttons[1].property("color") == "#d66e2f"
        assert dialog._preview_color_buttons[2].property("color") == "#d66e2f"
        assert "group 2" not in reset_settings["series_overrides"]
    finally:
        dialog.close()
        dialog.deleteLater()


def test_dashboard_visual_dialog_population_color_edit_updates_baseline_not_palette(
    monkeypatch,
) -> None:
    _qapp()
    import metroliza.ui.dashboard_visual_options_dialog as dialog_module

    _stub_preview_builders(monkeypatch, dialog_module)
    dialog = dialog_module.DashboardVisualOptionsDialog(
        settings={"recipe": "toned_report"},
        persist_on_accept=False,
    )
    try:
        dialog._preview_timer.stop()
        original_palette = [button.property("color") for button in dialog._palette_buttons]
        dialog._selected_target = {
            "target": "series:population",
            "role": "series",
            "label": "POPULATION",
            "chart_kind": "scatter",
            "capabilities": ["color", "opacity", "marker_size", "marker_symbol"],
            "style": {"color": "#8a949e", "opacity": 0.32, "marker_size": 4.5},
        }
        dialog._load_selected_element_controls()
        dialog._set_button_color(dialog.element_color_button, "#aabbcc")
        dialog.element_opacity_slider.setValue(41)

        dialog._apply_selected_element_style()

        settings = dialog.visual_settings()
        assert settings["population_baseline"]["color"] == "#aabbcc"
        assert settings["population_baseline"]["opacity"]["scatter"] == 0.41
        assert settings["population_baseline"]["opacity"]["grouped_histogram"] == 0.32
        assert settings["population_baseline"]["draw_first"] is True
        assert [button.property("color") for button in dialog._palette_buttons] == original_palette
        assert dialog._preview_color_buttons[0].property("color") == "#aabbcc"
        assert "population" not in settings["series_overrides"]
    finally:
        dialog.close()
        dialog.deleteLater()


def test_dashboard_visual_dialog_group_edit_keeps_population_first_in_histogram(
    monkeypatch,
) -> None:
    _qapp()
    from metroliza.charts import dashboard_visual_options as visual_options
    import metroliza.ui.dashboard_visual_options_dialog as dialog_module

    _stub_preview_builders(monkeypatch, dialog_module)
    dialog = dialog_module.DashboardVisualOptionsDialog(
        settings={"recipe": "toned_report"},
        persist_on_accept=False,
    )
    try:
        dialog._preview_timer.stop()
        dialog._selected_target = {
            "target": "series:group 1",
            "role": "series",
            "label": "Group 1",
            "capabilities": ["color", "opacity"],
            "style": {"color": "#245a5a", "opacity": 0.50},
        }
        dialog._load_selected_element_controls()
        dialog._set_button_color(dialog.element_color_button, "#ff0000")
        dialog._apply_selected_element_style()

        spec = visual_options.build_dashboard_visual_preview_spec(
            dialog.visual_settings(),
            chart_type="histogram",
        )

        series_traces = [
            trace
            for trace in spec["data"]
            if trace.get("meta", {}).get("dashboard_visual_role") == "series"
        ]
        assert series_traces[0]["name"] == "POPULATION"
        assert series_traces[0]["marker"]["color"] == "#8a949e"
        assert next(trace for trace in series_traces if trace["name"] == "Group 1")[
            "marker"
        ]["color"] == "#ff0000"
    finally:
        dialog.close()
        dialog.deleteLater()


def test_dashboard_visual_dialog_generic_opacity_controls_are_removed(
    monkeypatch,
) -> None:
    _qapp()
    import metroliza.ui.dashboard_visual_options_dialog as dialog_module

    _stub_preview_builders(monkeypatch, dialog_module)
    dialog = dialog_module.DashboardVisualOptionsDialog(
        settings={"preset": "custom", "opacity": {"histogram": 0.42}},
        persist_on_accept=False,
    )
    try:
        dialog._preview_timer.stop()

        assert not hasattr(dialog, "histogram_opacity_slider")
        assert not hasattr(dialog, "histogram_opacity_spin")
        assert "opacity" not in dialog.visual_settings()
        assert dialog.element_opacity_slider is not None
        assert dialog.element_opacity_spin is not None
    finally:
        dialog.close()
        dialog.deleteLater()


def test_dashboard_visual_dialog_selection_inspector_sits_below_preview_and_starts_disabled(
    monkeypatch,
) -> None:
    _qapp()
    import metroliza.ui.dashboard_visual_options_dialog as dialog_module

    _stub_preview_builders(monkeypatch, dialog_module)
    dialog = dialog_module.DashboardVisualOptionsDialog(persist_on_accept=False)
    try:
        dialog._preview_timer.stop()
        body_layout = dialog.layout().itemAt(0).layout()
        preview_layout = body_layout.itemAt(1).layout()

        assert preview_layout.itemAt(1).widget() is dialog.preview_tabs
        assert preview_layout.itemAt(2).widget() is dialog.selection_group
        assert dialog.selection_group.objectName() == "selectionInspector"
        assert dialog.customize_button.text() == "Customize..."
        assert dialog.customize_controls_container.isHidden()
        assert dialog.selection_group.isHidden()

        dialog.customize_button.setChecked(True)

        assert dialog.customize_button.text() == "Hide customization"
        assert not dialog.customize_controls_container.isHidden()
        assert not dialog.selection_group.isHidden()
        assert not dialog.element_opacity_slider.isEnabled()
        assert not dialog.element_opacity_spin.isEnabled()
        assert dialog.element_opacity_slider.parentWidget().isHidden()
        assert dialog.reset_element_button.text() == "Clear selected style"
        assert not dialog.reset_element_button.isEnabled()
    finally:
        dialog.close()
        dialog.deleteLater()


def test_dashboard_visual_dialog_selection_opacity_numeric_syncs_and_writes_override(
    monkeypatch,
) -> None:
    _qapp()
    import metroliza.ui.dashboard_visual_options_dialog as dialog_module

    _stub_preview_builders(monkeypatch, dialog_module)
    dialog = dialog_module.DashboardVisualOptionsDialog(
        settings={"preset": "custom"},
        persist_on_accept=False,
    )
    try:
        dialog._preview_timer.stop()
        dialog._selected_target = {
            "target": "series:measurements",
            "role": "series",
            "label": "Measurements",
            "capabilities": ["color", "opacity", "marker_size"],
            "style": {"color": "#123456", "opacity": 0.55, "marker_size": 8},
        }
        dialog._load_selected_element_controls()

        assert dialog.element_opacity_slider.value() == 55
        assert dialog.element_opacity_spin.value() == 55

        dialog.element_opacity_spin.setValue(73)
        assert dialog.element_opacity_slider.value() == 73
        assert dialog.visual_settings()["series_overrides"]["measurements"]["opacity"] == 0.73

        dialog.element_opacity_slider.setValue(64)
        assert dialog.element_opacity_spin.value() == 64
        assert dialog.visual_settings()["series_overrides"]["measurements"]["opacity"] == 0.64
    finally:
        dialog.close()
        dialog.deleteLater()


def test_dashboard_visual_dialog_selection_accessibility_and_tab_order(monkeypatch) -> None:
    _qapp()
    import metroliza.ui.dashboard_visual_options_dialog as dialog_module

    _stub_preview_builders(monkeypatch, dialog_module)
    dialog = dialog_module.DashboardVisualOptionsDialog(persist_on_accept=False)
    try:
        dialog._preview_timer.stop()

        assert dialog.element_combo.accessibleName() == "Dashboard visual selected element"
        assert dialog.element_opacity_slider.accessibleName() == "Selected element opacity"
        assert dialog.element_opacity_spin.accessibleName() == "Selected element opacity percent"
        assert dialog.element_opacity_slider.nextInFocusChain() is dialog.element_opacity_spin
    finally:
        dialog.close()
        dialog.deleteLater()


def test_dashboard_visual_dialog_static_preview_rescales_existing_pixmap(monkeypatch) -> None:
    _qapp()
    import metroliza.ui.dashboard_visual_options_dialog as dialog_module

    image = QImage(320, 160, QImage.Format.Format_RGB32)
    image.fill(0x245A5A)
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, "PNG")
    png_bytes = bytes(buffer.data())

    _stub_preview_builders(monkeypatch, dialog_module)
    monkeypatch.setattr(
        dialog_module,
        "build_dashboard_visual_preview_png",
        lambda _settings, *, chart_type, **_kwargs: png_bytes,
    )
    dialog = dialog_module.DashboardVisualOptionsDialog(persist_on_accept=False)
    try:
        dialog._preview_timer.stop()
        dialog.preview_image_label.resize(700, 400)
        dialog._refresh_preview()

        assert dialog._preview_source_pixmap is not None
        assert dialog._preview_source_pixmap.size().width() == 320
        assert dialog.preview_image_label.pixmap().size().width() <= 700

        dialog.preview_image_label.resize(560, 360)
        dialog._update_static_preview_pixmap()

        assert dialog.preview_image_label.pixmap().size().width() <= 560
        assert dialog.preview_image_label.pixmap().size().height() <= 360
    finally:
        dialog.close()
        dialog.deleteLater()


def test_dashboard_visual_dialog_selected_controls_are_role_aware(monkeypatch) -> None:
    _qapp()
    import metroliza.ui.dashboard_visual_options_dialog as dialog_module

    _stub_preview_builders(monkeypatch, dialog_module)
    dialog = dialog_module.DashboardVisualOptionsDialog(
        settings={"preset": "custom"},
        persist_on_accept=False,
    )
    try:
        dialog._preview_timer.stop()
        dialog._preview_targets = [
            {
                "target": "series:histogram",
                "role": "series",
                "label": "Histogram",
                "capabilities": ["color", "opacity", "pattern_shape"],
                "style": {"color": "#123456", "opacity": 0.5},
            },
            {
                "target": "model_curve:kde",
                "role": "model_curve",
                "label": "KDE",
                "capabilities": ["color", "opacity", "width", "dash"],
                "style": {"color": "#654321", "opacity": 0.75, "width": 3.0, "dash": "dot"},
            },
            {
                "target": "stat:group 1::mean",
                "role": "stat",
                "group": "Group 1",
                "stat": "mean",
                "label": "(Group 1) Mean=6.5",
                "capabilities": ["color", "opacity", "width", "dash"],
                "style": {"color": "#abcdef"},
            },
        ]
        dialog._populate_element_combo()

        dialog._set_combo_data(dialog.element_combo, "series:histogram")
        assert dialog.element_color_button.property("color") == "#123456"
        assert not dialog.element_width_spin.isEnabled()
        assert dialog.element_width_spin.isHidden()
        assert not dialog.element_dash_combo.isEnabled()
        assert dialog.element_dash_combo.isHidden()
        assert not dialog.element_marker_size_spin.isEnabled()
        assert dialog.element_marker_size_spin.isHidden()
        assert dialog.element_outline_checkbox.isHidden()
        assert dialog.element_pattern_combo.isEnabled()
        assert not dialog.element_pattern_combo.isHidden()

        dialog._set_combo_data(dialog.element_combo, "model_curve:kde")
        assert dialog.element_color_button.property("color") == "#654321"
        assert dialog.element_width_spin.isEnabled()
        assert not dialog.element_width_spin.isHidden()
        assert dialog.element_dash_combo.isEnabled()
        assert not dialog.element_marker_size_spin.isEnabled()
        assert dialog.element_marker_size_spin.isHidden()
        assert not dialog.element_pattern_combo.isEnabled()
        assert dialog.element_pattern_combo.isHidden()

        dialog._set_combo_data(dialog.element_combo, "stat:group 1::mean")
        assert dialog.element_stat_accent_checkbox.isEnabled()
    finally:
        dialog.close()
        dialog.deleteLater()


def test_dashboard_visual_dialog_selected_series_override_only_writes_supported_styles(
    monkeypatch,
) -> None:
    _qapp()
    import metroliza.ui.dashboard_visual_options_dialog as dialog_module

    _stub_preview_builders(monkeypatch, dialog_module)
    dialog = dialog_module.DashboardVisualOptionsDialog(
        settings={"preset": "custom"},
        persist_on_accept=False,
    )
    try:
        dialog._preview_timer.stop()
        dialog._selected_target = {
            "target": "series:histogram",
            "role": "series",
            "label": "Histogram",
            "capabilities": ["color", "opacity", "pattern_shape"],
            "style": {"color": "#123456"},
        }
        dialog._load_selected_element_controls()
        dialog._sync_custom_controls()
        dialog._set_button_color(dialog.element_color_button, "#abcdef")
        dialog.element_width_spin.setValue(4.0)
        dialog._set_combo_data(dialog.element_dash_combo, "dash")
        dialog.element_marker_size_spin.setValue(12.0)
        dialog._set_combo_data(dialog.element_pattern_combo, "/")

        dialog._apply_selected_element_style()

        override = dialog.visual_settings()["series_overrides"]["histogram"]
        assert override["color"] == "#abcdef"
        assert override["pattern_shape"] == "/"
        assert "width" not in override
        assert "dash" not in override
        assert "marker_size" not in override
    finally:
        dialog.close()
        dialog.deleteLater()


def test_dashboard_visual_dialog_selected_marker_controls_write_series_outline(
    monkeypatch,
) -> None:
    _qapp()
    import metroliza.ui.dashboard_visual_options_dialog as dialog_module

    _stub_preview_builders(monkeypatch, dialog_module)
    dialog = dialog_module.DashboardVisualOptionsDialog(
        settings={"preset": "custom"},
        persist_on_accept=False,
    )
    try:
        dialog._preview_timer.stop()
        dialog._selected_target = {
            "target": "series:measurements",
            "role": "series",
            "label": "Measurements",
            "capabilities": [
                "color",
                "opacity",
                "marker_size",
                "marker_symbol",
                "outline_width",
                "outline_color",
                "outline_color_mode",
            ],
            "style": {
                "color": "#123456",
                "marker_size": 9,
                "marker_symbol": "square",
                "outline_width": 1.25,
                "outline_color": "#ffffff",
            },
        }
        dialog._load_selected_element_controls()
        dialog._sync_custom_controls()

        assert dialog.element_marker_size_spin.isEnabled()
        assert not dialog.element_marker_size_spin.isHidden()
        assert dialog.element_marker_symbol_combo.isEnabled()
        assert dialog.element_outline_checkbox.isEnabled()
        assert not dialog.element_outline_checkbox.isHidden()
        assert dialog.element_outline_width_spin.isEnabled()
        assert dialog.element_outline_color_mode_combo.isEnabled()
        assert dialog.element_marker_symbol_combo.currentData() == "square"

        dialog.element_marker_size_spin.setValue(14.0)
        dialog._set_combo_data(dialog.element_marker_symbol_combo, "diamond")
        dialog.element_outline_checkbox.setChecked(True)
        dialog.element_outline_width_spin.setValue(2.0)
        dialog._set_combo_data(dialog.element_outline_color_mode_combo, "custom")
        dialog._set_button_color(dialog.element_outline_color_button, "#abcdef")
        dialog._apply_selected_element_style()

        override = dialog.visual_settings()["series_overrides"]["measurements"]
        assert override["marker_size"] == 14.0
        assert override["marker_symbol"] == "diamond"
        assert override["outline_width"] == 2.0
        assert override["outline_color_mode"] == "custom"
        assert override["outline_color"] == "#abcdef"
    finally:
        dialog.close()
        dialog.deleteLater()


def test_dashboard_visual_dialog_bridge_emits_normalized_payload() -> None:
    _qapp()
    import metroliza.ui.dashboard_visual_options_dialog as dialog_module

    bridge = dialog_module._PreviewSelectionBridge()
    captured: list[str] = []
    bridge.target_selected.connect(captured.append)

    bridge.selectTarget(None)
    bridge.selectTarget('{"target":"series:group 1"}')

    assert captured == ["", '{"target":"series:group 1"}']


def test_dashboard_visual_dialog_accept_persists_when_enabled(monkeypatch) -> None:
    _qapp()
    import metroliza.ui.dashboard_visual_options_dialog as dialog_module

    saved_settings: list[dict] = []
    _stub_preview_builders(monkeypatch, dialog_module)
    monkeypatch.setattr(dialog_module, "save_dashboard_visual_settings", saved_settings.append)
    dialog = dialog_module.DashboardVisualOptionsDialog(
        settings={"preset": "custom", "palette": ["#101010", "#202020", "#303030"]},
        persist_on_accept=True,
    )
    try:
        dialog._preview_timer.stop()
        dialog._set_button_color(dialog._palette_buttons[0], "#abcdef")

        dialog.accept()

        assert saved_settings
        assert saved_settings[-1]["palette"][0] == "#abcdef"
        assert dialog.result() == dialog.DialogCode.Accepted
    finally:
        dialog.close()
        dialog.deleteLater()


def test_dashboard_visual_dialog_theme_select_save_update_and_delete(monkeypatch) -> None:
    _qapp()
    import metroliza.ui.dashboard_visual_options_dialog as dialog_module

    library = {
        "themes": [
            "ignored",
            {
                "id": "theme-1",
                "name": "Muted report",
                "settings": {
                    "preset": "custom",
                    "palette": ["#010101", "#020202", "#030303"],
                    "theme_name": "Muted report",
                },
            },
        ]
    }
    saved_libraries: list[dict] = []

    _stub_preview_builders(monkeypatch, dialog_module)
    monkeypatch.setattr(dialog_module, "load_dashboard_visual_theme_library", lambda: library)

    def fake_save(next_library):
        saved_libraries.append(next_library)
        return next_library

    monkeypatch.setattr(dialog_module, "save_dashboard_visual_theme_library", fake_save)
    dialog = dialog_module.DashboardVisualOptionsDialog(persist_on_accept=False)
    try:
        dialog._preview_timer.stop()
        assert dialog.theme_combo.findData("theme-1") >= 0

        dialog._set_combo_data(dialog.theme_combo, "theme-1")
        dialog._handle_theme_selected()
        assert dialog.theme_name_edit.text() == "Muted report"
        assert dialog._palette_buttons[0].property("color") == "#010101"
        assert dialog._preview_timer.isActive()
        dialog._preview_timer.stop()

        dialog._set_combo_data(dialog.theme_combo, "")
        dialog._handle_theme_selected()
        assert not dialog._preview_timer.isActive()

        dialog.theme_name_edit.setText("Saved copy")
        dialog._save_theme_as()
        created_id = str(dialog.theme_combo.currentData())
        assert created_id
        assert dialog.theme_name_edit.text() == "Saved copy"
        assert saved_libraries[-1]["themes"][-1]["name"] == "Saved copy"

        dialog.theme_name_edit.setText("Updated copy")
        from PyQt6.QtWidgets import QMessageBox
        monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Yes)
        dialog._update_theme()
        assert any(theme.get("name") == "Updated copy" for theme in saved_libraries[-1]["themes"])

        dialog._delete_theme()
        assert dialog.theme_combo.findData(created_id) < 0
        assert dialog.theme_name_edit.text() == ""
        assert dialog._preview_timer.isActive()
    finally:
        dialog.close()
        dialog.deleteLater()


@pytest.fixture
def theme_transfer_dialog(monkeypatch, tmp_path, qapplication_session):
    import metroliza.charts.dashboard_visual_options as visual_options
    import metroliza.ui.dashboard_visual_options_dialog as dialog_module

    monkeypatch.setattr(
        visual_options, "default_dashboard_visual_theme_library_path", lambda: tmp_path / "library.json"
    )
    monkeypatch.setattr(
        visual_options, "default_dashboard_visual_config_path", lambda: tmp_path / "workspace.json"
    )
    monkeypatch.setattr(dialog_module, "QWebEngineView", None)
    warnings = []
    monkeypatch.setattr(dialog_module.QMessageBox, "warning", lambda *args: warnings.append(args[2]))
    _stub_preview_builders(monkeypatch, dialog_module)
    yield dialog_module
    assert not warnings


def test_visual_theme_transfer_round_trip(theme_transfer_dialog, monkeypatch, tmp_path):
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest

    import metroliza.charts.dashboard_visual_options as visual_options

    dialog_module = theme_transfer_dialog
    theme_path = tmp_path / "shared.json"
    settings = {
        "recipe": "custom",
        "preset": "custom",
        "palette_preset": "custom",
        "palette": ["#112233", "#334455", "#556677", "#778899", "#99aabb", "#bbccdd"],
        "distinguish": "always",
        "marker_size": 9.0,
        "population_baseline": {
            "aliases": ["Private production group"],
            "color": "#8899aa",
            "opacity": {"scatter": 0.21},
            "marker_symbol": "diamond",
        },
        "comparison_focus": {"marker_size": 10.0, "opacity": {"scatter": 0.92}},
        "series_overrides": {"Private series": {"color": "#344454"}},
        "stat_line_overrides": {"Private statistic line": {"width": 4.0}},
        "reference_lines": {"nominal": {"color": "#334455", "width": 3.0, "opacity": 0.75}},
    }
    library, theme = visual_options.upsert_dashboard_visual_theme(
        None, name="Private library name", settings=settings
    )
    visual_options.save_dashboard_visual_theme_library(library)
    current = visual_options.save_dashboard_visual_settings({"recipe": "print"})
    library_on_disk = (tmp_path / "library.json").read_bytes()

    monkeypatch.setattr(
        dialog_module.QFileDialog,
        "getSaveFileName",
        lambda *_args, **_kwargs: (str(theme_path.with_suffix("")), ""),
    )
    monkeypatch.setattr(dialog_module.QFileDialog, "getOpenFileName", lambda *_args: (str(theme_path), ""))
    source = dialog_module.DashboardVisualOptionsDialog(persist_on_accept=False)
    destination = dialog_module.DashboardVisualOptionsDialog(settings=current)
    try:
        source.theme_combo.setCurrentIndex(source.theme_combo.findData(theme["id"]))
        assert source.export_theme_button.accessibleName() == "Export dashboard visual theme"
        assert destination.import_theme_button.accessibleName() == "Import dashboard visual theme"
        QTest.keyClick(source.export_theme_button, Qt.Key.Key_Space)
        canonical_bytes = theme_path.read_bytes()
        document = json.loads(canonical_bytes)
        assert document["format"] == "metroliza-dashboard-visual-theme"
        assert document["version"] == 1
        assert b"Private" not in canonical_bytes
        document["settings"]["marker_size"] = 9
        theme_path.write_text(json.dumps(document), encoding="utf-8")

        QTest.keyClick(destination.import_theme_button, Qt.Key.Key_Space)
        assert destination.theme_combo.currentData() == ""
        assert destination.theme_name_edit.text() == ""
        assert destination._preview_timer.isActive()
        imported = destination.visual_settings()
        for field in ("palette", "distinguish", "marker_size", "comparison_focus", "reference_lines"):
            assert imported[field] == source.visual_settings()[field]
        assert imported["population_baseline"]["opacity"] == {"scatter": 0.21}
        assert imported["population_baseline"]["aliases"] == list(visual_options.DEFAULT_POPULATION_ALIASES)
        assert imported["series_overrides"] == {}
        assert imported["stat_line_overrides"] == {}
        assert visual_options.load_dashboard_visual_settings() == current
        assert (tmp_path / "library.json").read_bytes() == library_on_disk

        reexport_path = tmp_path / "reexport.json"
        monkeypatch.setattr(
            dialog_module.QFileDialog, "getSaveFileName", lambda *_args, **_kwargs: (str(reexport_path), "")
        )
        destination.export_theme_button.click()
        assert reexport_path.read_bytes() == canonical_bytes
        destination.accept()
        assert visual_options.load_dashboard_visual_settings() == imported
        assert (tmp_path / "library.json").read_bytes() == library_on_disk
    finally:
        source.close()
        destination.close()
        source.deleteLater()
        destination.deleteLater()


def test_visual_theme_transfer_keeps_visible_recipes(theme_transfer_dialog, monkeypatch, tmp_path):
    from metroliza.charts.dashboard_visual_options import dashboard_visual_recipe_choices

    dialog_module = theme_transfer_dialog
    path = tmp_path / "recipe.json"
    monkeypatch.setattr(
        dialog_module.QFileDialog, "getSaveFileName", lambda *_args, **_kwargs: (str(path), "")
    )
    monkeypatch.setattr(dialog_module.QFileDialog, "getOpenFileName", lambda *_args: (str(path), ""))
    source = dialog_module.DashboardVisualOptionsDialog(persist_on_accept=False)
    destination = dialog_module.DashboardVisualOptionsDialog(persist_on_accept=False)
    try:
        for _, recipe in dashboard_visual_recipe_choices():
            path.unlink(missing_ok=True)
            source.preset_combo.setCurrentIndex(source.preset_combo.findData(recipe))
            source.export_theme_button.click()
            destination.import_theme_button.click()
            assert source.visual_settings() == destination.visual_settings(), recipe
    finally:
        source.close()
        destination.close()
        source.deleteLater()
        destination.deleteLater()


@pytest.mark.parametrize(
    "edit", ("none", "opacity", "dash", "color", "selected-width", "shared-width", "selected-after-shared")
)
def test_visual_theme_transfer_keeps_reference_width_precision(
    theme_transfer_dialog, monkeypatch, tmp_path, edit
):
    from PyQt6.QtWidgets import QDialogButtonBox

    import metroliza.charts.dashboard_visual_options as visual_options

    dialog_module = theme_transfer_dialog
    path = tmp_path / "precise.json"
    expected = {"lsl": 1.234, "usl": 2.345, "nominal": 3.456}
    settings = {
        "preset": "custom",
        "reference_lines": {key: {"width": width} for key, width in expected.items()},
    }
    workspace_path = tmp_path / "workspace.json"
    workspace_path.write_text(json.dumps(settings), encoding="utf-8")
    workspace_before = workspace_path.read_bytes()

    def widths(visual_settings):
        return {key: value["width"] for key, value in visual_settings["reference_lines"].items()}

    plotted_widths = {}

    def build_preview(settings, **kwargs):
        spec = visual_options.build_dashboard_visual_preview_spec(settings, **kwargs)
        plotted_widths.clear()
        for trace in visual_options._preview_reference_traces(spec):
            key = visual_options._preview_reference_key(trace["name"])
            plotted_widths[key] = trace["line"]["width"]
        return spec

    monkeypatch.setattr(dialog_module, "build_dashboard_visual_preview_spec", build_preview)
    monkeypatch.setattr(
        dialog_module.QFileDialog, "getSaveFileName", lambda *_args, **_kwargs: (str(path), "")
    )
    monkeypatch.setattr(dialog_module.QFileDialog, "getOpenFileName", lambda *_args: (str(path), ""))
    legacy = dialog_module.DashboardVisualOptionsDialog(
        settings=visual_options.load_dashboard_visual_settings(), persist_on_accept=False
    )
    receiver = dialog_module.DashboardVisualOptionsDialog(settings={"recipe": "print"})
    try:
        legacy.export_theme_button.click()
        document = json.loads(path.read_bytes())
        assert widths(document["settings"]) == expected

        receiver.import_theme_button.click()
        assert receiver.reference_width_spin.value() == 1.23
        assert widths(receiver.visual_settings()) == expected
        assert workspace_path.read_bytes() == workspace_before

        receiver._refresh_preview()
        assert plotted_widths == expected
        selection = receiver.element_combo.findData("reference:usl")
        assert selection >= 0
        receiver.element_combo.setCurrentIndex(selection)
        assert receiver.element_width_spin.value() == 2.35

        if edit == "opacity":
            receiver.element_opacity_slider.setValue(67)
            assert receiver.visual_settings()["reference_lines"]["usl"]["opacity"] == 0.67
        elif edit == "dash":
            receiver.element_dash_combo.setCurrentIndex(receiver.element_dash_combo.findData("dot"))
            assert receiver.visual_settings()["reference_lines"]["usl"]["dash"] == "dot"
        elif edit == "color":
            monkeypatch.setattr(dialog_module.QColorDialog, "getColor", lambda *_args: QColor("#812345"))
            receiver.element_color_button.click()
            assert receiver.visual_settings()["reference_lines"]["usl"]["color"] == "#812345"
        elif edit in {"shared-width", "selected-after-shared"}:
            receiver.reference_width_spin.setValue(2.5)
            expected = dict.fromkeys(expected, 2.5)
            assert widths(receiver.visual_settings()) == expected
        if edit in {"selected-width", "selected-after-shared"}:
            receiver.element_width_spin.setValue(4.0)
            expected["usl"] = 4.0

        receiver._refresh_preview()
        assert plotted_widths == expected
        receiver.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Ok).click()
        assert widths(visual_options.load_dashboard_visual_settings()) == expected

        reexport = tmp_path / "reexport.json"
        monkeypatch.setattr(
            dialog_module.QFileDialog, "getSaveFileName", lambda *_args, **_kwargs: (str(reexport), "")
        )
        receiver.export_theme_button.click()
        assert widths(json.loads(reexport.read_bytes())["settings"]) == expected
    finally:
        legacy.close()
        receiver.close()
        legacy.deleteLater()
        receiver.deleteLater()


@pytest.mark.parametrize("palette_change", ("explicit-swatch", "print-catalog", "named-gradient-catalog"))
def test_visual_theme_transfer_applies_v1_swatches_when_a_named_palette_differs(
    theme_transfer_dialog, monkeypatch, tmp_path, palette_change
):
    import metroliza.charts.dashboard_visual_options as visual_options

    dialog_module = theme_transfer_dialog
    path = tmp_path / "snapshot.json"
    source_settings = {
        "explicit-swatch": {"preset": "custom", "palette_preset": "metroliza"},
        "print-catalog": {"recipe": "print"},
        "named-gradient-catalog": {
            "preset": "custom", "palette_preset": "cividis", "palette_mode": "auto_gradient",
        },
    }[palette_change]
    monkeypatch.setattr(
        dialog_module.QFileDialog, "getSaveFileName", lambda *_args, **_kwargs: (str(path), "")
    )
    monkeypatch.setattr(dialog_module.QFileDialog, "getOpenFileName", lambda *_args: (str(path), ""))
    source = dialog_module.DashboardVisualOptionsDialog(settings=source_settings, persist_on_accept=False)
    receiver = dialog_module.DashboardVisualOptionsDialog()
    try:
        source.export_theme_button.click()
        document = json.loads(path.read_bytes())
        expected = document["settings"]["palette"]
        if palette_change == "explicit-swatch":
            expected[0] = "#112233"
            path.write_text(json.dumps(document), encoding="utf-8")
        elif palette_change == "print-catalog":
            monkeypatch.setattr(visual_options, "PRINT_DASHBOARD_PALETTE", ("#222222", *expected[1:]))
        else:
            monkeypatch.setitem(visual_options._PALETTE_PRESETS["cividis"], "colors", ("#222222", *expected[1:]))

        receiver.import_theme_button.click()
        assert receiver.preset_combo.currentData() == "custom"
        assert receiver.palette_preset_combo.currentData() == "custom"
        assert receiver.palette_mode_combo.currentData() == "fixed"
        assert visual_options.dashboard_visual_swatch_palette(receiver.visual_settings()) == expected
        receiver.accept()
        saved = visual_options.load_dashboard_visual_settings()
        assert visual_options.dashboard_visual_settings_to_plotly_settings(saved)["resolved_palette"] == expected
        assert saved["reference_lines"] == document["settings"]["reference_lines"]
        assert saved["stat_lines"] == document["settings"]["stat_lines"]
    finally:
        source.close()
        receiver.close()
        source.deleteLater()
        receiver.deleteLater()


@pytest.mark.parametrize(
    ("failure", "message"),
    (
        ("invalid-json", "valid UTF-8 JSON"),
        ("duplicate", "duplicate JSON field"),
        ("wrong-format", "dashboard visual theme"),
        ("unknown-version", "unsupported"),
        ("bool-version", "unsupported"),
        ("missing-field", "invalid or unsupported"),
        ("unknown-field", "invalid or unsupported"),
        ("invalid-style", "invalid or unsupported"),
        ("invalid-color", "invalid or unsupported"),
        ("inactive-dash", "invalid or unsupported"),
        ("recipe-conflict", "invalid or unsupported"),
        ("generated-gradient-conflict", "gradient"),
        ("automatic-palette-conflict", "automatic palette"),
        ("actual-statistics", "invalid or unsupported"),
        ("unreadable", "could not read"),
        ("oversize", "16 KiB"),
        ("cancel", None),
    ),
)
def test_visual_theme_transfer_rejects_bad_import_before_applying(
    theme_transfer_dialog, monkeypatch, tmp_path, failure, message
):
    dialog_module = theme_transfer_dialog
    path = tmp_path / "import.json"
    warnings = []
    monkeypatch.setattr(dialog_module.QMessageBox, "warning", lambda *args: warnings.append(args[2]))
    monkeypatch.setattr(
        dialog_module.QFileDialog, "getSaveFileName", lambda *_args, **_kwargs: (str(path), "")
    )
    monkeypatch.setattr(
        dialog_module.QFileDialog, "getOpenFileName", lambda *_args: ("" if failure == "cancel" else str(path), "")
    )
    recipe = {
        "generated-gradient-conflict": "highlight_gradient",
        "automatic-palette-conflict": "auto",
    }.get(failure, "print")
    dialog = dialog_module.DashboardVisualOptionsDialog(settings={"recipe": recipe})
    try:
        dialog.export_theme_button.click()
        document = json.loads(path.read_bytes())
        if failure == "wrong-format":
            document["format"] = "dashboard-settings"
        elif failure == "unknown-version":
            document["version"] = 2
        elif failure == "bool-version":
            document["version"] = True
        elif failure == "missing-field":
            del document["settings"]["palette"]
        elif failure == "unknown-field":
            document["settings"]["reference_lines"]["nominal"]["transform"] = "log"
        elif failure == "invalid-style":
            document["settings"]["stat_lines"]["accent_by_stat"] = 1
        elif failure == "invalid-color":
            document["settings"]["reference_lines"]["nominal"]["color"] = "#-1fa01"
        elif failure == "inactive-dash":
            document["settings"]["reference_lines"]["nominal"]["dash"] = "longdash"
        elif failure == "recipe-conflict":
            document["settings"]["stat_lines"]["width"] = 5.0
        elif failure in {"generated-gradient-conflict", "automatic-palette-conflict"}:
            document["settings"]["palette"][0] = "#112233"
        elif failure == "actual-statistics":
            document["settings"]["filters"] = {"include": ["A"]}
        path.write_text(json.dumps(document), encoding="utf-8")
        if failure == "invalid-json":
            path.write_bytes(b'{"settings": "\xff"}')
        elif failure == "duplicate":
            path.write_bytes(path.read_bytes().replace(b'{"format":', b'{"version": 1, "format":', 1))
        elif failure == "unreadable":
            path.unlink()
        elif failure == "oversize":
            path.write_bytes(b" " * (16 * 1024 + 1))

        dialog._preview_timer.stop()
        before = dialog.visual_settings()
        dialog.import_theme_button.click()
        assert dialog.visual_settings() == before
        assert not dialog._preview_timer.isActive()
        assert not (tmp_path / "workspace.json").exists()
        assert not (tmp_path / "library.json").exists()
        if message is None:
            assert warnings == []
        else:
            assert len(warnings) == 1
            assert message.casefold() in warnings[0].casefold()
    finally:
        dialog.close()
        dialog.deleteLater()


def test_visual_theme_transfer_refuses_existing_export_path(
    theme_transfer_dialog, monkeypatch, tmp_path
):
    dialog_module = theme_transfer_dialog
    path = tmp_path / "existing.json"
    path.write_bytes(b"keep this file")
    warnings = []
    monkeypatch.setattr(dialog_module.QMessageBox, "warning", lambda *args: warnings.append(args[2]))
    monkeypatch.setattr(
        dialog_module.QFileDialog, "getSaveFileName", lambda *_args, **_kwargs: (str(path), "")
    )
    dialog = dialog_module.DashboardVisualOptionsDialog(persist_on_accept=False)
    try:
        dialog.export_theme_button.click()
        assert path.read_bytes() == b"keep this file"
        assert len(warnings) == 1 and "already exists" in warnings[0]
        assert list(tmp_path.iterdir()) == [path]
    finally:
        dialog.close()
        dialog.deleteLater()


def test_dashboard_visual_dialog_target_extraction_handles_meta_fallbacks_and_duplicates(
    monkeypatch,
) -> None:
    _qapp()
    import metroliza.ui.dashboard_visual_options_dialog as dialog_module

    _stub_preview_builders(monkeypatch, dialog_module)
    dialog = dialog_module.DashboardVisualOptionsDialog(persist_on_accept=False)
    try:
        dialog._preview_timer.stop()
        spec = {
            "data": [
                "ignored",
                {
                    "name": "Raw target",
                    "type": "scatter",
                    "mode": "lines+markers",
                    "opacity": 0.44,
                    "line": {"color": "#111111", "width": 2, "dash": "dash"},
                    "marker": {"size": 7, "symbol": "diamond"},
                    "meta": {
                        "dashboard_visual_target": "series:raw",
                        "dashboard_visual_role": "series",
                        "dashboard_visual_chart_kind": "scatter",
                        "dashboard_visual_capabilities": ["color", "opacity"],
                    },
                },
                {
                    "name": "Duplicate",
                    "meta": {"dashboard_visual_target": "series:raw"},
                },
                {"name": "LSL=1.0", "line": {"color": "#aa0000"}},
                {"name": "(Group 1 (n=4)) Mean=3.0", "line": {"color": "#00aa00"}},
                {"name": "KDE curve", "line": {"color": "#0000aa"}},
                {"name": "Group 2 (n=8)", "type": "bar", "marker": {"pattern": {"shape": "/"}}},
                {"name": ""},
            ]
        }

        assert dialog._extract_visual_targets(None) == []
        assert dialog._extract_visual_targets({"data": "bad"}) == []
        targets = dialog._extract_visual_targets(spec)

        assert [target["target"] for target in targets] == [
            "series:raw",
            "reference:lsl",
            "stat:group 1::mean",
            "model_curve:kde curve",
            "series:group 2",
        ]
        assert targets[0]["capabilities"] == ["color", "opacity"]
        assert targets[1]["role"] == "reference"
        assert targets[2]["group"] == "Group 1 (n=4)"
        assert dialog._stat_override_key(targets[2]) == "group 1::mean"
        assert targets[3]["role"] == "model_curve"
        assert "pattern_shape" in targets[4]["capabilities"]
    finally:
        dialog.close()
        dialog.deleteLater()


def test_dashboard_visual_dialog_preview_payload_and_chip_selection_paths(monkeypatch) -> None:
    _qapp()
    import metroliza.ui.dashboard_visual_options_dialog as dialog_module

    _stub_preview_builders(monkeypatch, dialog_module)
    dialog = dialog_module.DashboardVisualOptionsDialog(persist_on_accept=False)
    try:
        dialog._preview_timer.stop()
        dialog._preview_targets = [
            {
                "target": "reference:lsl",
                "role": "reference",
                "key": "lsl",
                "label": "LSL=1.0",
                "capabilities": ["color", "opacity", "width", "dash"],
                "style": {"color": "#aa0000", "opacity": 0.5, "width": 2.0, "dash": "dash"},
            },
            {
                "target": "series:group 1",
                "role": "series",
                "label": "Group 1",
                "chart_kind": "histogram",
                "capabilities": ["color", "opacity", "pattern_shape"],
                "style": {"color": "#123456", "opacity": 0.6},
            },
        ]
        dialog._populate_element_combo()

        dialog._handle_preview_target_payload("{not json")
        assert dialog._selected_target is None
        dialog._handle_preview_target_payload("[]")
        assert dialog._selected_target is None
        dialog._handle_preview_target_payload('{"role":"series"}')
        assert dialog._selected_target is None

        dialog._handle_preview_target_payload('{"target":"series:group 1","label":"Wrong"}')
        assert dialog._selected_target["label"] == "Group 1"
        assert dialog.element_color_button.property("color") == "#123456"

        dialog._handle_element_combo_changed()
        assert dialog._selected_target["target"] == "series:group 1"
        dialog._set_combo_data(dialog.element_combo, "")
        dialog._handle_element_combo_changed()
        assert dialog._selected_target is None

        dialog._handle_preview_target_payload(
            '{"target":"series:ad hoc","role":"series","label":"Ad hoc",'
            '"capabilities":["color","opacity"],"style":{"color":"#654321"}}'
        )
        assert dialog._selected_target["target"] == "series:ad hoc"
        assert dialog.element_color_button.property("color") == "#654321"

        dialog._selected_target = None
        dialog._select_preview_series(0)
        assert dialog._selected_target["target"] == "series:group 1"
        dialog._selected_target = None
        dialog._select_preview_series(5)
        assert dialog._selected_target is None

        dialog._preview_targets = [dialog._preview_targets[0]]
        dialog._selected_target = None
        dialog._select_preview_series(0)
        assert dialog._selected_target["target"] == "reference:lsl"
    finally:
        dialog.close()
        dialog.deleteLater()


def test_dashboard_visual_dialog_reference_and_stat_apply_reset_flows(monkeypatch) -> None:
    _qapp()
    import metroliza.ui.dashboard_visual_options_dialog as dialog_module

    _stub_preview_builders(monkeypatch, dialog_module)
    dialog = dialog_module.DashboardVisualOptionsDialog(
        settings={"preset": "custom", "stat_lines": {"accent_by_stat": False, "width": 1.5}},
        persist_on_accept=False,
    )
    try:
        dialog._preview_timer.stop()
        dialog._selected_target = {
            "target": "reference:usl",
            "role": "reference",
            "key": "usl",
            "label": "USL=9.0",
            "capabilities": ["color", "opacity", "width", "dash"],
            "style": {"color": "#b91c1c", "opacity": 1.0, "width": 1.5, "dash": "dash"},
        }
        dialog._load_selected_element_controls()
        dialog._set_button_color(dialog.element_color_button, "#fedcba")
        dialog.element_opacity_slider.setValue(62)
        dialog.element_width_spin.setValue(3.25)
        dialog._set_combo_data(dialog.element_dash_combo, "dot")
        dialog._apply_selected_element_style()

        settings = dialog.visual_settings()
        assert settings["reference_lines"]["usl"] == {
            "color": "#fedcba",
            "dash": "dot",
            "width": 3.25,
            "opacity": 0.62,
        }

        dialog._reset_selected_element_style()
        reset_settings = dialog.visual_settings()
        assert (
            reset_settings["reference_lines"]["usl"]
            == dialog_module.default_dashboard_visual_settings()["reference_lines"]["usl"]
        )

        dialog._selected_target = {
            "target": "stat:mean",
            "role": "stat",
            "group": "",
            "stat": "mean",
            "label": "Mean=5.0",
            "capabilities": ["color", "opacity", "width", "dash"],
            "style": {"color": "#111111", "opacity": 0.5, "width": 1.5, "dash": "solid"},
        }
        dialog._load_selected_element_controls()
        dialog._set_button_color(dialog.element_color_button, "#102030")
        dialog.element_opacity_slider.setValue(74)
        dialog.element_width_spin.setValue(2.75)
        dialog._set_combo_data(dialog.element_dash_combo, "dashdot")
        dialog.element_stat_accent_checkbox.setChecked(True)
        dialog._apply_selected_element_style()

        assert dialog.stat_accent_combo.currentData() == "accent"
        assert dialog.visual_settings()["stat_line_overrides"]["mean"] == {
            "color": "#102030",
            "opacity": 0.74,
            "width": 2.75,
            "dash": "dashdot",
        }

        dialog._reset_selected_element_style()
        assert "mean" not in dialog.visual_settings()["stat_line_overrides"]

        dialog._selected_target = None
        dialog._apply_selected_element_style()
        dialog._reset_selected_element_style()
    finally:
        dialog.close()
        dialog.deleteLater()


def test_dashboard_visual_dialog_choose_color_and_reset_defaults(monkeypatch) -> None:
    _qapp()
    import metroliza.ui.dashboard_visual_options_dialog as dialog_module

    _stub_preview_builders(monkeypatch, dialog_module)
    dialog = dialog_module.DashboardVisualOptionsDialog(
        settings={"preset": "custom", "palette": ["#101010", "#202020", "#303030"]},
        persist_on_accept=False,
    )
    try:
        dialog._preview_timer.stop()
        monkeypatch.setattr(
            dialog_module.QColorDialog,
            "getColor",
            lambda *_args, **_kwargs: QColor("#abcdef"),
        )
        dialog._choose_color(dialog._palette_buttons[0])
        assert dialog._palette_buttons[0].property("color") == "#abcdef"
        assert dialog._preview_timer.isActive()
        dialog._preview_timer.stop()

        dialog._selected_target = {
            "target": "series:measurements",
            "role": "series",
            "label": "Measurements",
            "capabilities": ["color", "opacity"],
            "style": {"color": "#101010", "opacity": 0.5},
        }
        dialog._load_selected_element_controls()
        dialog._choose_color(dialog.element_color_button)
        assert dialog.visual_settings()["series_overrides"]["measurements"]["color"] == "#abcdef"

        monkeypatch.setattr(
            dialog_module.QColorDialog,
            "getColor",
            lambda *_args, **_kwargs: QColor(),
        )
        dialog._preview_timer.stop()
        dialog._choose_color(dialog.anchor_color_button)
        assert not dialog._preview_timer.isActive()

        dialog._set_button_color(dialog._palette_buttons[0], "#010203")
        dialog._reset_defaults()
        reset_settings = dialog.visual_settings()
        assert dialog._palette_buttons[0].property("color") != "#010203"
        assert reset_settings["palette"][0] == dialog._palette_buttons[0].property("color")
        assert dialog.preset_combo.currentData() == "auto"
        assert reset_settings["preset"] == "auto"
        assert reset_settings["recipe"] == "auto"
        assert reset_settings["palette_preset"] == "metroliza"
        assert reset_settings["series_overrides"] == {}
        assert dialog._preview_timer.isActive()
    finally:
        dialog.close()
        dialog.deleteLater()
