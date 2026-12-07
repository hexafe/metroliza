from __future__ import annotations

import json
import re

from metroliza.charts.dashboard_html_controls import (
    dashboard_visual_runtime_config_json,
    render_dashboard_controls_css,
    render_dashboard_semantic_css,
    render_dashboard_snapshot_metadata,
    render_dashboard_visual_dialog,
    render_dashboard_visual_runtime_js,
    render_plotly_runtime_fallback_helpers,
    resolve_dashboard_freshness,
)


def _css_block(css: str, selector: str) -> str | None:
    """Return a best-effort CSS rule block for a selector."""

    pattern = rf"(?m)^\s*{re.escape(selector)}\s*\{{.*?^\s*\}}"
    match = re.search(pattern, css, re.S)
    if not match:
        return None
    return match.group(0)


def test_dashboard_freshness_uses_live_evidence_and_preserves_report_semantics() -> None:
    current = resolve_dashboard_freshness(
        generated_at="2026-06-13T10:05:00Z",
        data_through="2026-06-13T10:04:00Z",
        live=True,
    )
    stale = resolve_dashboard_freshness(
        generated_at="2026-06-13T10:30:00Z",
        data_through="2026-06-13T10:00:00Z",
        live=True,
    )
    report = resolve_dashboard_freshness(
        generated_at="2026-07-17T10:00:00Z",
        data_through="2026-01-01T10:00:00Z",
        live=False,
    )
    source_reported_stale = resolve_dashboard_freshness(
        generated_at="",
        data_through="",
        live=True,
        source_reports_stale=True,
    )

    assert current.state == "current"
    assert current.age_seconds == 60
    assert stale.state == "stale"
    assert stale.age_seconds == 1_800
    assert report.state == "snapshot"
    assert "not a live data view" in report.detail
    assert source_reported_stale.state == "stale"
    assert "Source health reports lagging" in source_reported_stale.detail


def test_dashboard_snapshot_metadata_is_semantic_honest_and_escaped() -> None:
    freshness = resolve_dashboard_freshness(
        generated_at="2026-06-13T10:05:00Z",
        data_through="",
        live=True,
    )
    markup = render_dashboard_snapshot_metadata(
        generated_at="2026-06-13T10:05:00Z",
        data_through="<not recorded>",
        freshness=freshness,
    )

    assert '<dl class="dashboard-meta"' in markup
    assert '<time datetime="2026-06-13T10:05:00Z">' in markup
    assert "Data through" in markup
    assert "&lt;not recorded&gt;" in markup
    assert 'data-freshness="unknown"' in markup


def test_dashboard_semantic_contract_covers_accessibility_print_and_runtime_failure() -> None:
    css = render_dashboard_semantic_css()
    runtime_js = render_plotly_runtime_fallback_helpers()

    assert ":focus-visible" in css
    assert ".plotly-runtime-fallback:focus," in css
    assert "@media (prefers-reduced-motion: reduce)" in css
    assert "@media (forced-colors: active)" in css
    assert "@media print" in css
    assert ".skip-link:focus" in css
    failed_plot_selector = ':is(.plotly-chart, .lightbox-plotly-chart)[data-plotly-ready="error"]'
    assert 'display: none;' in _css_block(css, failed_plot_selector)
    assert "const showPlotlyRuntimeFallback" in runtime_js
    assert "runtime-unavailable" in runtime_js
    assert "trigger.disabled = true" in runtime_js


def test_dashboard_visual_runtime_detects_trend_before_scatter() -> None:
    runtime_js = render_dashboard_visual_runtime_js()

    assert "const traceLooksLikeTrend" in runtime_js
    assert "const traceLooksLikeModelCurve" in runtime_js
    assert "name === 'trend' && mode.includes('lines')" in runtime_js
    assert runtime_js.index("return 'trend'") < runtime_js.index("return 'scatter'")
    assert "const chartKindForTrace" in runtime_js
    assert "if (chartKind === 'trend' && traceHasMarkers(trace)) return 'scatter';" in runtime_js
    assert "dashboard_visual_role: role" in runtime_js


def test_dashboard_visual_runtime_matches_prefixed_and_unprefixed_stat_lines() -> None:
    runtime_js = render_dashboard_visual_runtime_js()

    assert (
        r"match(/^(?:\((.+?)\)\s*)?(Min|Q1|Median|Mean|Q3|Max)=/i)"
        in runtime_js
    )
    assert "return { group: match[1] ? stripGroupCount(match[1]) : '', stat: match[2] };" in runtime_js


def test_dashboard_visual_runtime_preserves_trace_visibility_before_plotly_react() -> None:
    runtime_js = render_dashboard_visual_runtime_js()

    assert "const preservePlotlyTraceVisibility" in runtime_js
    assert "const preservePlotlyLayoutImageVisibility" in runtime_js
    assert "const traceVisibilityKey" in runtime_js
    assert "const isRawLayerProxyTrace" in runtime_js
    assert "const isStaticPopulationLayerProxyTrace" in runtime_js
    assert "const isStaticImageLayerProxyTrace" in runtime_js
    assert "visibilityByKey" in runtime_js
    assert "meta.metroliza_target_id" in runtime_js
    assert "trace.uid" in runtime_js
    assert "image.metroliza_raw_layer_label" in runtime_js
    assert "trace.metroliza_static_population_layer_label" in runtime_js
    assert "image.metroliza_static_population_layer_label" in runtime_js
    assert "const allCurrentTracesHidden = currentData.every((trace) => traceIsHidden(trace));" in runtime_js
    assert "trace.visible = 'legendonly';" in runtime_js
    assert "delete trace.visible;" in runtime_js
    assert "preservePlotlyTraceVisibility(container, data);" in runtime_js
    assert "preservePlotlyLayoutImageVisibility(container, layout);" in runtime_js
    assert "if (isStaticImageLayerProxyTrace(trace)) return;" in runtime_js
    assert "if (isStaticImageLayerProxyTrace(trace)) return null;" in runtime_js
    assert "window.Plotly.react = patchedReact;" in runtime_js


def test_dashboard_visual_runtime_supports_palettes_themes_and_element_selection() -> None:
    runtime_js = render_dashboard_visual_runtime_js()

    assert "palettePresets" in runtime_js
    assert "okabe_ito" in runtime_js
    assert "visualThemeStorageKey" in runtime_js
    assert "readVisualThemeLibrary" in runtime_js
    assert "series_overrides" in runtime_js
    assert "stat_line_overrides" in runtime_js
    assert "window.metrolizaInstallVisualSelectionHandlers" in runtime_js
    assert "plotly_click" in runtime_js
    assert "dashboard_visual_target" in runtime_js
    assert "__metrolizaVisualSelectionHandlers" in runtime_js


def test_dashboard_visual_dialog_uses_live_recipe_and_group_color_chips() -> None:
    dialog_html = render_dashboard_visual_dialog()

    assert "Visual preset" in dialog_html
    assert 'id="dashboard-visual-preset"' in dialog_html
    assert "data-visual-group-chip" in dialog_html
    assert "Executive report" in dialog_html
    assert "Dense group scan" in dialog_html
    assert "Group 1" in dialog_html
    assert "POPULATION" in dialog_html
    assert 'id="dashboard-visual-customize-open"' in dialog_html
    assert 'id="dashboard-visual-customize" class="visual-customize" hidden' in dialog_html
    assert "Palette" in dialog_html
    assert "Palette mode" in dialog_html
    assert "Default marker size" in dialog_html
    assert "Selection inspector" in dialog_html
    assert "Clear selected style" in dialog_html
    assert "dashboard-visual-element-marker-symbol" in dialog_html
    assert "dashboard-visual-element-outline-enabled" in dialog_html
    assert "dashboard-visual-element-outline-color-mode" in dialog_html
    assert '<option value="when_similar" selected>When similar</option>' in dialog_html
    assert 'id="dashboard-visual-apply"' not in dialog_html


def test_dashboard_visual_dialog_and_runtime_embed_real_preview_labels() -> None:
    labels = ("DUPA", "TEST123")
    dialog_html = render_dashboard_visual_dialog(preview_labels=labels)
    config = json.loads(dashboard_visual_runtime_config_json(preview_labels=labels))
    runtime_js = render_dashboard_visual_runtime_js(preview_labels=labels)

    assert config["previewLabels"] == ["POPULATION", "DUPA", "TEST123", "Group 3", "Group 4"]
    assert "DUPA" in dialog_html
    assert "TEST123" in dialog_html
    assert '"previewLabels":["POPULATION","DUPA","TEST123","Group 3","Group 4"]' in runtime_js
    assert "const orderSeriesTargetsPopulationFirst" in runtime_js
    assert "paletteIndexForPreviewLabel(" in runtime_js


def test_dashboard_visual_runtime_escapes_script_closing_sequence_in_json() -> None:
    labels = ("</script><script>alert(1)</script>",)
    config_json = dashboard_visual_runtime_config_json(preview_labels=labels)
    runtime_js = render_dashboard_visual_runtime_js(preview_labels=labels)

    config = json.loads(config_json)

    assert config["previewLabels"][1] == "</script><script>alert(1)</script>"
    assert "</script>" not in config_json
    assert "<\\/script>" in config_json
    assert "</script>" not in runtime_js
    assert "<\\/script>" in runtime_js


def test_dashboard_visual_dialog_pairs_ranges_with_number_readouts() -> None:
    dialog_html = render_dashboard_visual_dialog()

    assert dialog_html.index("Visual preset") < dialog_html.index("Palette")
    assert dialog_html.index("Palette") < dialog_html.index("Fine tuning")
    assert dialog_html.index("Fine tuning") < dialog_html.index("Selection inspector")
    assert dialog_html.count('class="visual-range-number"') >= 6
    assert 'data-visual-range-value-for="dashboard-visual-marker-size"' in dialog_html
    assert 'data-visual-range-value-for="dashboard-visual-stat-width"' in dialog_html
    assert 'data-visual-range-value-for="dashboard-visual-element-opacity"' in dialog_html
    assert 'data-visual-range-value-for="dashboard-visual-element-width"' in dialog_html
    assert 'data-visual-range-value-for="dashboard-visual-element-marker-size"' in dialog_html
    assert 'data-visual-range-value-for="dashboard-visual-element-outline-width"' in dialog_html
    assert 'aria-label="Element opacity value"' in dialog_html
    assert 'type="number"' in dialog_html


def test_dashboard_visual_runtime_scopes_storage_and_uses_initial_settings() -> None:
    initial_settings = {
        "preset": "custom",
        "palette_preset": "custom",
        "palette_mode": "fixed",
        "palette": ["#123456", "#abcdef"],
    }
    config = json.loads(dashboard_visual_runtime_config_json(initial_settings))
    runtime_js = render_dashboard_visual_runtime_js(initial_settings=initial_settings)

    assert config["storageVersion"] == 1
    assert "toned_report" in config["recipes"]
    assert "population_baseline" in config["recipes"]["toned_report"]
    assert config["recipes"]["toned_report"]["population_baseline"]["marker_size"] < config["recipes"]["toned_report"]["comparison_focus"]["marker_size"]
    assert config["initialSettings"]["preset"] == "custom"
    assert config["initialSettings"]["palette_preset"] == "custom"
    assert config["initialSettings"]["palette"][:2] == ["#123456", "#abcdef"]
    assert config["initialSettings"] != config["defaults"]
    assert config["initialSettingsSignature"] != config["defaultSettingsSignature"]
    assert "const visualStorageBaseKey" in runtime_js
    assert "const visualStorageKey = `${visualStorageBaseKey}:${dashboardVisualScope()}`;" in runtime_js
    assert "window.metrolizaDashboardVisualStorageKey = visualStorageKey;" in runtime_js
    assert "parsed.initialSettingsSignature === currentSignature" in runtime_js
    assert "initialSettingsSignature" in runtime_js
    assert "initialSettings || dashboardVisualConfig.defaults" in runtime_js
    assert '"initialSettings":{' in runtime_js
    assert '"preset":"custom"' in runtime_js
    assert "#123456" in runtime_js


def test_dashboard_visual_runtime_supports_persistent_point_marks() -> None:
    dialog_html = render_dashboard_visual_dialog()
    config = json.loads(dashboard_visual_runtime_config_json())
    runtime_js = render_dashboard_visual_runtime_js()

    assert config["pointMarkStorageKey"] == "metroliza-dashboard-point-marks"
    assert "Point marks" in dialog_html
    assert 'id="dashboard-visual-point-search"' in dialog_html
    assert '<option value="record">TraceCode / record key</option>' in dialog_html
    assert 'id="dashboard-visual-point-search-prev"' in dialog_html
    assert 'id="dashboard-visual-point-search-next"' in dialog_html
    assert 'id="dashboard-visual-point-search-results"' in dialog_html
    assert 'id="dashboard-visual-point-summary"' in dialog_html
    assert 'id="dashboard-visual-point-color"' in dialog_html
    assert 'id="dashboard-visual-point-mark"' in dialog_html
    assert 'id="dashboard-visual-point-clear"' in dialog_html
    assert 'id="dashboard-visual-point-clear-all"' in dialog_html
    assert "const pointMarkStorageKey = `${pointMarkStorageBaseKey}:${dashboardVisualScope()}`;" in runtime_js
    assert "window.metrolizaDashboardPointMarkStorageKey = pointMarkStorageKey;" in runtime_js
    assert "const readStoredPointMarks" in runtime_js
    assert "const persistPointMarks" in runtime_js
    assert "const selectedPointFromPlotlyClick" in runtime_js
    assert "chartKey: dashboardChartKeyForContainer(container)" in runtime_js
    assert "curveNumber: sanitizePointIndex(value.curveNumber ?? value.curve_number)" in runtime_js
    assert "pointNumber: sanitizePointIndex(value.pointNumber ?? value.point_number)" in runtime_js
    assert "x: [cloneJsonValue(mark.x)]" in runtime_js
    assert "y: [cloneJsonValue(mark.y)]" in runtime_js
    assert "trace.customdata = [cloneJsonValue(mark.customdata)];" in runtime_js
    assert "metroliza_point_mark: true" in runtime_js
    assert "metroliza_point_search: true" in runtime_js
    assert "dashboard_visual_role: 'point_mark'" in runtime_js
    assert "dashboard_visual_role: 'point_search'" in runtime_js
    assert "const applyDashboardPointMarksToPlotlySpec" in runtime_js
    assert "const buildPointSearchIndex" in runtime_js
    assert "const syncPointSearchDefaultScope" in runtime_js
    assert "const movePointSearch" in runtime_js
    assert "fields.record" in runtime_js
    assert "isMetrolizaPointOverlayTrace(trace)" in runtime_js
    assert "dashboardPointSearchSelectedId === dashboardVisualSelectedPoint.id" in runtime_js
    assert "if (isMetrolizaPointOverlayTrace(trace)) return null;" in runtime_js
    assert "dashboardVisualSelectedPoint = selectedPointFromPlotlyClick(target, point);" in runtime_js


def test_dashboard_visual_runtime_injects_inline_chart_point_controls() -> None:
    css = render_dashboard_controls_css()
    runtime_js = render_dashboard_visual_runtime_js()

    assert ".plotly-point-controls" in css
    assert "const ensureInlinePointControls" in runtime_js
    assert "window.metrolizaEnsureInlinePointControls = ensureInlinePointControls;" in runtime_js
    assert "controls.dataset.dashboardPointControls = '1';" in runtime_js
    assert "data-dashboard-point-search-input" in runtime_js
    assert "data-dashboard-point-search-prev" in runtime_js
    assert "data-dashboard-point-search-next" in runtime_js
    assert "data-dashboard-point-color" in runtime_js
    assert "data-dashboard-point-mark" in runtime_js
    assert "data-dashboard-point-clear" in runtime_js
    assert "buildPointSearchIndex(chartKey)" in runtime_js
    assert "root: controls" in runtime_js
    assert "markSelectedPoint(color);" in runtime_js
    assert "clearSelectedPointMark();" in runtime_js
    assert "ensureInlinePointControls();" in runtime_js


def test_dashboard_visual_runtime_range_readouts_use_existing_update_path() -> None:
    runtime_js = render_dashboard_visual_runtime_js()

    assert "const initializeVisualRangeReadouts" in runtime_js
    assert "const syncRangeNumberReadouts" in runtime_js
    assert (
        "const customizeButton = document.getElementById('dashboard-visual-customize-open')"
        in runtime_js
    )
    assert "customizePanel.toggleAttribute('hidden', !expanded)" in runtime_js
    assert "document.querySelectorAll('[data-visual-range-value]')" in runtime_js
    assert "range.dispatchEvent(new Event('input', { bubbles: true }));" in runtime_js
    assert "range.dispatchEvent(new Event('change', { bubbles: true }));" in runtime_js
    assert "syncRangeNumberReadouts();" in runtime_js
    assert "control.addEventListener('input', () => setDashboardVisualState(collectVisualStateFromControls()))" in runtime_js
    assert "window.setTimeout(() => {" in runtime_js


def test_dashboard_visual_runtime_reference_reset_uses_embedded_initial_settings() -> None:
    initial_settings = {
        "reference_lines": {
            "lsl": {"color": "#123456", "width": 4.5, "dash": "dot", "opacity": 0.42},
        }
    }
    config = json.loads(dashboard_visual_runtime_config_json(initial_settings))
    runtime_js = render_dashboard_visual_runtime_js(initial_settings=initial_settings)

    assert config["initialSettings"]["reference_lines"]["lsl"]["color"] == "#123456"
    assert config["initialSettings"]["reference_lines"]["lsl"]["width"] == 4.5
    assert config["initialSettings"]["reference_lines"]["lsl"]["opacity"] == 0.42
    assert config["initialSettings"]["reference_lines"]["lsl"] != config["defaults"]["reference_lines"]["lsl"]
    assert "const embeddedInitialVisualState" in runtime_js
    assert "const embedded = embeddedInitialVisualState();" in runtime_js
    assert "state.reference_lines[target.key] = clonePlotlySpec(embedded.reference_lines[target.key]);" in runtime_js
    assert (
        "state.reference_lines[target.key] = "
        "clonePlotlySpec(dashboardVisualConfig.defaults.reference_lines[target.key]);"
        not in runtime_js
    )


def test_dashboard_visual_runtime_keeps_defaults_when_sanitizing_partial_state() -> None:
    runtime_js = render_dashboard_visual_runtime_js(
        initial_settings={
            "reference_lines": {
                "lsl": {"color": "#123456"},
            }
        }
    )

    assert "const state = Object.assign({}, defaults, source);" in runtime_js
    assert "const state = Object.assign(defaults, source);" not in runtime_js
    assert "defaults.reference_lines[key]" in runtime_js


def test_dashboard_visual_runtime_recipes_update_controls_and_palette_preview() -> None:
    runtime_js = render_dashboard_visual_runtime_js()

    assert "const applyVisualRecipe" in runtime_js
    assert "const configuredRecipes = dashboardVisualConfig.recipes || {};" in runtime_js
    assert "sanitizeVisualState(Object.assign({}, defaults, configured || {}, preservedTheme))" in runtime_js
    assert "state.recipe = visualChoice(state.recipe || state.visual_recipe || state.preset" in runtime_js
    assert "const refreshResolvedPalettePreview" in runtime_js
    assert "const effectiveSeriesColors" in runtime_js
    assert "visualPreviewLabels" in runtime_js
    assert "document.querySelectorAll('[data-visual-group-chip]')" in runtime_js
    assert "selectVisualTargetByChipIndex" in runtime_js
    assert "const presetSelect = document.getElementById('dashboard-visual-preset');" in runtime_js
    assert "setDashboardVisualState(applyVisualRecipe(presetSelect.value || 'auto'))" in runtime_js


def test_dashboard_visual_runtime_selected_element_controls_are_role_aware() -> None:
    runtime_js = render_dashboard_visual_runtime_js()

    assert "const traceStyleForSelection" in runtime_js
    assert "const traceCapabilitiesForSelection" in runtime_js
    assert "style: traceStyleForSelection(trace)" in runtime_js
    assert "capabilities: traceCapabilitiesForSelection(trace, roleFromMeta)" in runtime_js
    assert "const syncSelectedElementControls" in runtime_js
    assert "field.hidden = !enabled;" in runtime_js
    assert "data-visual-selected-field" in render_dashboard_visual_dialog()
    assert "dashboard-visual-element-marker-size" in runtime_js
    assert "dashboard-visual-element-marker-symbol" in runtime_js
    assert "dashboard-visual-element-outline-width" in runtime_js
    assert "contrastOutlineColor" in runtime_js
    assert "dashboard-visual-element-pattern" in runtime_js
    assert "outline_width: markerLike," in runtime_js
    assert "pattern_shape: patternLike" in runtime_js
    assert "const resolvedSelectedSeriesStyle" in runtime_js
    assert "const rehydrateSelectedVisualTarget" in runtime_js
    assert "if (dashboardVisualSelectedTarget) rehydrateSelectedVisualTarget();" in runtime_js
    assert "normalizeMarkerSymbol(marker.symbol, 'circle')" in runtime_js
    assert "const shouldResetMarkerSymbol" in runtime_js
    assert "kind.startsWith('time_series')" in runtime_js
    assert "shouldResetMarkerSymbol(trace, traceChartKind)" in runtime_js
    assert "trace.marker.symbol = 'circle';" in runtime_js
    assert "trace.marker.pattern.shape = '';" in runtime_js
    assert "rightIndex = leftIndex + 1" in runtime_js


def test_dashboard_visual_runtime_carries_population_focus_contract() -> None:
    runtime_js = render_dashboard_visual_runtime_js()
    config = json.loads(dashboard_visual_runtime_config_json())

    assert "population_baseline" in config["defaults"]
    assert "comparison_focus" in config["defaults"]
    assert "sanitizePopulationBaseline" in runtime_js
    assert "population_baseline: clonePlotlySpec(state.population_baseline || {})" in runtime_js
    assert "comparison_focus: clonePlotlySpec(state.comparison_focus || {})" in runtime_js
    assert "const isPopulationLabel" in runtime_js
    assert "const comparisonLabelsForPalette" in runtime_js
    assert "const paletteIndexForLabel" in runtime_js
    assert "mergeRoleStyle(Object.assign(style, override), roleStyle, override)" in runtime_js
    assert "&& !populationLike && useDistinguishers && markerSymbols.length" in runtime_js
    assert "state.opacity" not in runtime_js
    assert "data-visual-opacity" not in render_dashboard_visual_dialog()
    assert "opacity[selectedTargetChartKind(target)] = populationStyle.opacity;" in runtime_js
    assert "if (kind === 'histogram' && histogramCount > 1) return 'grouped_histogram';" in runtime_js
    assert "if (['histogram', 'grouped_histogram', 'distribution', 'iqr', 'scatter', 'trend', 'model_curve'].includes(raw))" in runtime_js
    assert "const resetSelectedSeriesPaletteEntry" in runtime_js
    assert "resetSelectedSeriesPaletteEntry(state, embedded, target);" in runtime_js
    assert "nextPalette[paletteIndex] = resetPalette[paletteIndex] || '#245a5a';" in runtime_js
    assert (
        "state.population_baseline = Object.assign({}, state.population_baseline || {}, populationStyle);"
        in runtime_js
    )
    assert "state.palette[paletteIndex] = style.color;" in runtime_js


def test_dashboard_controls_css_bounds_fixed_overlays_and_inline_point_controls_layout() -> None:
    css = render_dashboard_controls_css()

    point_controls_block = _css_block(css, ".plotly-point-controls")
    assert point_controls_block is not None
    assert "display: grid;" in point_controls_block
    assert "gap: 8px;" in point_controls_block
    assert "padding: 10px;" in point_controls_block
    assert "grid-template-columns:" in point_controls_block
    assert "position:" not in point_controls_block

    assert ".plotly-point-controls input[type=\"search\"]" in css
    assert "min-width: 0;" in css


def test_dashboard_controls_css_supports_short_viewport_control_rules() -> None:
    css = render_dashboard_controls_css()

    assert "@media (max-width: 780px)" in css
    media_rules_match = re.search(
        r"@media \(max-width: 780px\)\s*\{([\s\S]*?)\n\s*\}\s*$",
        css,
        re.S,
    )
    assert media_rules_match is not None
    media_rules = media_rules_match.group(0)
    assert ".dashboard-control-bar" in media_rules
    assert "width: 100%;" in media_rules
    assert "justify-content: space-between;" in media_rules
    assert ".plotly-point-controls" in media_rules
    assert "grid-template-columns: 1fr 1fr;" in media_rules
    assert ".plotly-point-search-field" in media_rules
    assert ".plotly-point-actions" in media_rules


def test_dashboard_visual_runtime_injects_inline_point_controls_next_to_each_chart() -> None:
    runtime_js = render_dashboard_visual_runtime_js()

    assert "createInlinePointControls = (chartKey) => {" in runtime_js
    assert "insertAdjacentElement('afterend', controls);" in runtime_js
    assert "controls.dataset.dashboardPointControls = '1';" in runtime_js
    assert "bindInlinePointControls(controls);" in runtime_js
    assert ".find((candidate) => dashboardPointControlChartKey(candidate) === chartKey);" in runtime_js


def test_dashboard_visual_dialog_and_runtime_guard_text_overflow_controls() -> None:
    runtime_js = render_dashboard_visual_runtime_js()
    css = render_dashboard_controls_css()

    dialog = render_dashboard_visual_dialog()
    assert "aria-label=\"Plot visual settings\"" in dialog
    assert "style=\\\"display: none;\\\"" not in dialog
    assert "Plot point" not in runtime_js

    assert "text-overflow: ellipsis" in css
    assert "white-space: nowrap" in css
