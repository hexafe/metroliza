import html
import json
from concurrent.futures import ThreadPoolExecutor
from multiprocessing import get_context
import os
import re
import tempfile
from threading import Barrier, Event, Thread
import unittest

import pytest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from metroliza.charts.export_html_dashboard import (
    _bounded_dashboard_component,
    _build_group_analysis_plotly_spec,
    _build_group_analysis_plotly_spec_bundle,
    _build_plotly_chart_spec,
    _build_plotly_chart_spec_bundle,
    _dashboard_publication_lock,
    _dashboard_visual_preview_labels_from_manifest,
    extract_dashboard_chart_details,
    _render_overview_cards,
    _render_plotly_shell,
    resolve_html_dashboard_assets_dir,
    resolve_html_dashboard_path,
    summarize_dashboard_chart_payload,
    write_export_html_dashboard,
)
from metroliza.exporting.export_summary_utils import resolve_histogram_bin_count


def _hold_dashboard_publication_lock_in_process(
    output_path: str,
    acquired,
    release,
) -> None:
    dashboard_path = Path(output_path)
    with _dashboard_publication_lock(dashboard_path):
        acquired.set()
        if not release.wait(10):
            raise TimeoutError("Timed out waiting to release dashboard publication lock")


def _embedded_plotly_specs(html_text: str) -> list[dict]:
    specs = []
    for match in re.finditer(r'data-plotly-spec-light="([^"]+)"', html_text):
        specs.append(json.loads(html.unescape(match.group(1))))
    return specs


def test_combined_sample_html_preserves_existing_tables_and_missing_values(tmp_path):
    pair = {'group_a': 'Combined sample', 'group_b': 'Other', 'delta_mean': -6.0}
    metric = {
        'group_count': 2,
        'descriptive_stats': [
            {'group': 'Combined sample', 'n': 2, 'mean': 3.0},
            {'group': 'Other', 'n': 4, 'mean': 9.0},
        ],
        'pairwise_rows': [pair],
    }
    pair_without_counts = {**pair, 'n_a': None, 'n_b': None}
    summary = {'n': 6, 'mean': 7.0, 'std': None, 'min': 1.0, 'max': 9.0}
    dashboard = tmp_path / 'reports.html'
    write_export_html_dashboard(
        output_path=dashboard,
        assets_dir=resolve_html_dashboard_assets_dir(dashboard),
        sections=[],
        dashboard_mode='html_only',
        group_analysis_payload={
            'status': 'ready',
            'metric_rows': [
                {**metric, 'metric': 'Legacy'},
                {**metric, 'metric': 'Summary', 'pooled_descriptive_stats': summary},
                {**metric, 'metric': 'Tiny spread', 'pooled_descriptive_stats': {
                    'n': 6, 'mean': 0.0, 'std': 1e-200, 'min': -1e-200, 'max': 1e-200,
                }},
                {**metric, 'metric': 'No counts', 'pairwise_rows': [pair_without_counts]},
                {**metric, 'metric': 'Mixed counts', 'group_count': 3, 'pairwise_rows': [
                    pair_without_counts,
                    {'group_a': 'Other', 'group_b': 'Third', 'n_a': 0, 'n_b': 4, 'delta_mean': 1.0},
                ]},
            ],
        },
    )
    output = dashboard.read_text(encoding='utf-8')

    def tables(metric_index):
        article = output.split(f'<article id="group-metric-{metric_index:03d}"', 1)[1]
        return article.split('<summary>Detailed tables</summary>', 1)[1].split('</details>', 1)[0]

    title = '<div class="subsection-title">Combined sample</div>'
    legacy = tables(1)
    assert title not in legacy
    assert '<tr><td>Combined sample</td><td>2</td><td>3</td></tr>' in legacy
    assert '<tr><td>Combined sample</td><td>Other</td><td>-6</td>' in legacy
    assert '<th>N A</th>' not in legacy and '<th>N B</th>' not in legacy
    assert tables(4) == legacy
    mixed = tables(5)
    assert '<th>Group A</th><th>Group B</th><th>N A</th><th>N B</th><th>Delta mean</th>' in mixed
    assert '<tr><td>Combined sample</td><td>Other</td><td></td><td></td><td>-6</td>' in mixed
    assert '<tr><td>Other</td><td>Third</td><td>0</td><td>4</td><td>1</td>' in mixed
    for metric_index, row in (
        (2, '<tr><td>6</td><td>7</td><td></td><td>1</td><td>9</td></tr>'),
        (3, '<tr><td>6</td><td>0</td><td>1e-200</td><td>-1e-200</td><td>1e-200</td></tr>'),
    ):
        before, heading, body = tables(metric_index).partition(title)
        assert heading == title
        combined, _, after = body.partition('</table></div>')
        assert before + after == legacy
        assert '<th>N</th><th>Mean</th><th>Sample SD</th><th>Min</th><th>Max</th>' in combined
        assert f'<tbody>{row}</tbody>' in combined


def _trace_by_name(spec: dict, name: str) -> dict:
    for trace in spec.get('data', []):
        if trace.get('name') == name:
            return trace
    available = [trace.get('name') for trace in spec.get('data', [])]
    raise AssertionError(f'Missing trace {name!r}; available traces: {available!r}')


def _extract_style_block(html_text: str) -> str:
    match = re.search(r"<style>(.*?)</style>", html_text, re.S)
    if not match:
        raise AssertionError("Missing style block in export HTML")
    return match.group(1)


def _write_minimal_export_dashboard(tmpdir: str | Path) -> str:
    excel_file = Path(tmpdir) / "report.xlsx"
    html_path = resolve_html_dashboard_path(excel_file)
    assets_dir = resolve_html_dashboard_assets_dir(html_path)
    result = write_export_html_dashboard(
        excel_file=excel_file,
        output_path=html_path,
        assets_dir=assets_dir,
        sections=[
            {
                "header": "Diameter / X",
                "subtitle": "Regression smoke",
                "reference": "R-100",
                "axis": "X",
                "grouping_applied": True,
                "sample_size": 2,
                "limits": {"nominal": 10.0, "lsl": 9.8, "usl": 10.2},
                "metadata_rows": [
                    {"label": "Data through", "value": "2026-06-13T10:04:00Z"},
                ],
                "charts": [
                    {
                        "chart_type": "distribution",
                        "title": "Diameter / X",
                        "backend": "native",
                        "image_buffer": BytesIO(b"png-bytes"),
                        "payload": {
                            "type": "distribution",
                            "render_mode": "violin",
                            "labels": ["All"],
                            "series": [[9.9, 10.0]],
                            "x_label": "Measurement set",
                            "y_label": "Measurement",
                            "limits": {"nominal": 10.0, "lsl": 9.8, "usl": 10.2},
                        },
                        "note": "Violin distribution view",
                    }
                ],
            }
        ],
        chart_observability_summary={"chart_backend_distribution": {"counts": {"native": 1, "matplotlib": 0}}},
    )
    return Path(result["html_dashboard_path"]).read_text(encoding="utf-8")


def test_dashboard_visual_preview_labels_derive_from_export_plotly_specs() -> None:
    labels = _dashboard_visual_preview_labels_from_manifest(
        [
            {
                "charts": [
                    {
                        "plotly_spec": {
                            "data": [
                                {"type": "histogram", "name": "POPULATION"},
                                {"type": "histogram", "name": "DUPA"},
                                {"type": "histogram", "name": "TEST123"},
                                {"type": "scatter", "mode": "lines", "name": "LSL=1.0"},
                                {"type": "scatter", "mode": "lines", "name": "(DUPA) Mean=6.5"},
                            ],
                            "layout": {},
                        }
                    }
                ]
            }
        ],
        {},
    )

    assert labels == ("POPULATION", "DUPA", "TEST123", "Group 3", "Group 4")


def test_render_plotly_shell_exposes_chart_key_for_point_marks() -> None:
    html_markup = _render_plotly_shell(
        {
            "chart_type": "trend",
            "title": "Diameter trend",
            "plotly_chart_key": "section-001:chart-02",
            "plotly_spec": {
                "data": [{"type": "scatter", "mode": "markers", "x": [1], "y": [2]}],
                "layout": {},
            },
        }
    )

    assert 'data-dashboard-chart-key="section-001:chart-02"' in html_markup
    assert 'data-plotly-spec-light=' in html_markup
    assert 'class="plotly-runtime-fallback" role="status"' in html_markup
    assert "saved dashboard" in html_markup


def test_bounded_components_distinguish_full_identity_and_windows_case_aliases(monkeypatch):
    import ntpath

    labels = ["L" * 240, "L" * 239 + "X", "測定", "測定😀", "A/B", "A:B"]
    names = [_bounded_dashboard_component("same-slug", suffix=".png", identity=label) for label in labels]
    assert len(set(name.casefold() for name in names)) == len(labels)
    assert all(re.fullmatch(r"same-slug-[a-f0-9]{24}\.png", name) for name in names)
    assert all(re.fullmatch(r"[A-Za-z0-9_.-]+", _bounded_dashboard_component(label)) for label in labels)
    for reserved in ("CON", "con.txt", "LPT9.log"):
        assert _bounded_dashboard_component(reserved).startswith("_")
    monkeypatch.setattr("metroliza.charts.export_html_dashboard.os.path.normcase", ntpath.normcase)
    upper = _bounded_dashboard_component("R" * 235, suffix=".publish.lock")
    lower = _bounded_dashboard_component("r" * 235, suffix=".publish.lock")
    assert upper.casefold() == lower.casefold()


@pytest.mark.parametrize("asset_kind", ["section", "group"])
def test_dashboard_asset_components_bound_labels_without_losing_identity(tmp_path, asset_kind):
    labels = ["L" * 240, "L" * 239 + "X", "測定😀" * 100, "A/B", "A:B"]
    sections = [
        {"header": label, "charts": [{
            "chart_type": "histogram" * 40,
            "title": label,
            "image_buffer": f"section-{index}".encode(),
        }]}
        for index, label in enumerate(labels)
    ] if asset_kind == "section" else []
    group_payload = {"metric_rows": [{"metric": label} for label in labels]}
    group_assets = {"metrics": {
        label: {key: {"image_data": f"group-{index}-{key}".encode()}
                for key in ("violin", "histogram")}
        for index, label in enumerate(labels)
    }}
    previous_names = None
    for run in range(2):
        target = tmp_path / f"dashboard-{run}.html"
        result = write_export_html_dashboard(
            output_path=target, assets_dir=resolve_html_dashboard_assets_dir(target),
            sections=sections,
            group_analysis_payload=group_payload if asset_kind == "group" else None,
            group_analysis_plot_assets=group_assets if asset_kind == "group" else None,
        )
        generation = Path(result["html_dashboard_assets_path"])
        names = sorted(path.name for path in generation.glob("*.png"))
        expected_count = len(labels) * (2 if asset_kind == "group" else 1)
        assert len(names) == expected_count == len(set(name.casefold() for name in names))
        assert all(len(name.encode("utf-8")) <= 64 for name in names)
        assert len(generation.name.encode("utf-8")) <= 80
        assert all(re.fullmatch(r"[A-Za-z0-9_.-]+", name) for name in names)
        if previous_names is not None:
            assert names == previous_names
        previous_names = names
        content = html.unescape(target.read_text(encoding="utf-8"))
        for label in labels:
            assert label in content
        sources = re.findall(r'<img[^>]+src="([^"]+)"', content)
        expected_bytes = (
            {f"section-{index}".encode() for index in range(len(labels))}
            if asset_kind == "section" else
            {f"group-{index}-{key}".encode()
             for index in range(len(labels)) for key in ("violin", "histogram")}
        )
        assert {Path(source).name for source in sources} == set(names)
        assert {target.parent.joinpath(source).read_bytes() for source in sources} == expected_bytes


@pytest.mark.parametrize("stem", ["R" * 235, "測" * 70], ids=["long-ascii", "unicode-bytes"])
def test_dashboard_generated_paths_bound_long_output_stems_and_preserve_on_failure(tmp_path, stem):
    target = tmp_path / f"{stem}.html"
    assets = resolve_html_dashboard_assets_dir(target)
    first = write_export_html_dashboard(
        output_path=target, assets_dir=assets,
        sections=[{"header": "L" * 240, "charts": [{
            "chart_type": "histogram", "image_buffer": b"last complete image",
        }]}],
    )
    old_html = target.read_bytes()
    old_generation = Path(first["html_dashboard_assets_path"])
    with patch("metroliza.charts.export_html_dashboard.os.replace", side_effect=PermissionError("locked")):
        with pytest.raises(PermissionError):
            write_export_html_dashboard(output_path=target, assets_dir=assets, sections=[])
    assert target.read_bytes() == old_html
    assert old_generation.is_dir()
    assert next(old_generation.glob("*.png")).read_bytes() == b"last complete image"
    assert all(len(path.name.encode("utf-8")) <= 80 for path in tmp_path.iterdir() if path != target)
    second = write_export_html_dashboard(output_path=target, assets_dir=assets, sections=[])
    assert not old_generation.exists()
    assert Path(second["html_dashboard_assets_path"]).is_dir()
    assert not list(tmp_path.glob("*.tmp"))


class TestExportHtmlDashboard(unittest.TestCase):
    def test_render_overview_cards_omits_timestamp_already_shown_in_header(self):
        html_markup = _render_overview_cards(
            {
                'generated_at': '2026-03-29T18:09:38+02:00',
                'section_count': 3,
                'chart_count': 7,
                'chart_observability_summary': {
                    'chart_backend_distribution': {'counts': {'native': 2, 'matplotlib': 5}},
                },
            }
        )

        self.assertNotIn('Generated', html_markup)
        self.assertIn('Sections', html_markup)
        self.assertIn('>3<', html_markup)
        self.assertIn('Charts', html_markup)
        self.assertIn('>7<', html_markup)
        self.assertNotIn('Native renders', html_markup)
        self.assertNotIn('Matplotlib renders', html_markup)

    def test_resolve_dashboard_paths_follow_workbook_stem(self):
        html_path = resolve_html_dashboard_path('reports/out.xlsx')
        assets_path = resolve_html_dashboard_assets_dir(html_path)

        self.assertEqual(html_path, Path('reports/out_dashboard.html'))
        self.assertEqual(assets_path, Path('reports/out_dashboard_assets'))

    def test_write_rejects_assets_directory_not_paired_with_output(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            html_path = Path(tmpdir) / 'report_dashboard.html'

            with self.assertRaisesRegex(
                ValueError,
                'must match resolve_html_dashboard_assets_dir',
            ):
                write_export_html_dashboard(
                    output_path=html_path,
                    assets_dir=Path(tmpdir) / 'shared_assets',
                    sections=[],
                )

            self.assertFalse(html_path.exists())

    @unittest.skipIf(os.name == 'nt', 'Symlink creation is not guaranteed on Windows CI.')
    def test_publication_lock_tracks_symlink_entry_replaced_by_dashboard(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            output_root = Path(tmpdir)
            target_path = output_root / 'previous_dashboard.html'
            dashboard_path = output_root / 'report_dashboard.html'
            target_path.write_text('previous', encoding='utf-8')
            dashboard_path.symlink_to(target_path.name)

            with _dashboard_publication_lock(dashboard_path):
                pass

            dashboard_path.unlink()
            dashboard_path.write_text('replacement', encoding='utf-8')
            with _dashboard_publication_lock(dashboard_path):
                pass

            self.assertTrue((output_root / '.report_dashboard.html.publish.lock').exists())
            self.assertFalse((output_root / '.previous_dashboard.html.publish.lock').exists())

    def test_write_export_html_dashboard_writes_html_and_assets(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            excel_file = Path(tmpdir) / 'report.xlsx'
            html_path = resolve_html_dashboard_path(excel_file)
            assets_dir = resolve_html_dashboard_assets_dir(html_path)

            result = write_export_html_dashboard(
                excel_file=excel_file,
                output_path=html_path,
                assets_dir=assets_dir,
                dashboard_visual_settings={
                    'preset': 'custom',
                    'palette_preset': 'custom',
                    'palette_mode': 'fixed',
                    'palette': ['#123456', '#abcdef'],
                },
                sections=[
                    {
                        'header': 'Diameter / X',
                        'subtitle': 'Reference R-100',
                        'reference': 'R-100',
                        'axis': 'X',
                        'grouping_applied': True,
                        'sample_size': 8,
                        'limits': {'nominal': 10.0, 'lsl': 9.8, 'usl': 10.2},
                        'metadata_rows': [
                            {'label': 'Part', 'value': 'Carrier Plate'},
                            {'label': 'Revision', 'value': 'B'},
                            {'label': 'Template family', 'value': 'metrology-v2'},
                            {'label': 'Operator', 'value': 'M. Nowak'},
                            {'label': 'Sample kind', 'value': 'production'},
                            {'label': 'Comment', 'value': 'night shift audit'},
                        ],
                        'summary_rows': [('Mean', '10.01'), ('Cpk', '1.42')],
                        'charts': [
                            {
                                'chart_type': 'histogram',
                                'title': 'Diameter / X',
                                'backend': 'native',
                                'image_buffer': BytesIO(b'png-bytes'),
                                'payload': {
                                    'type': 'histogram',
                                    'title': 'Diameter / X',
                                    'values': [9.9, 10.0, 10.1],
                                    'lsl': 9.8,
                                    'usl': 10.2,
                                    'bin_count': 8,
                                    'visual_metadata': {
                                        'annotation_rows': [{'label': 'Mean', 'text': 'Mean = 10.01'}],
                                        'summary_stats_table': {
                                            'rows': [
                                                ('Min', '9.90'),
                                                ('Max', '10.10'),
                                                ('Mean', '10.01'),
                                                ('Median', '10.00'),
                                                ('Std Dev', '0.07'),
                                                ('Cp', '1.31'),
                                                ('Cpk', '1.42'),
                                                ('NOK', '1'),
                                                ('NOK %', '12.50%'),
                                                ('Samples', '8'),
                                            ]
                                        },
                                        'specification_lines': [
                                            {'label': 'LSL', 'value': 9.8, 'enabled': True},
                                            {'label': 'USL', 'value': 10.2, 'enabled': True},
                                        ],
                                        'modeled_overlays': {'rows': [{'kind': 'curve'}, {'kind': 'curve', 'dash': [5, 4]}]},
                                    },
                                },
                                'note': 'Extended histogram',
                            }
                        ],
                    }
                ],
                chart_observability_summary={
                    'chart_backend_distribution': {
                        'counts': {'native': 1, 'matplotlib': 0},
                    },
                },
                backend_diagnostics_lines=['chart_renderer: status=native_available'],
                group_analysis_payload={
                    'status': 'ready',
                    'analysis_level': 'standard',
                    'effective_scope': 'single_reference',
                    'metric_rows': [
                        {
                            'metric': 'FEATURE_1',
                            'reference': 'R-100',
                            'group_count': 2,
                            'spec_status_label': 'Exact match',
                            'analysis_restriction_label': 'Pairwise yes; capability yes',
                            'metric_takeaway': 'Groups differ clearly after correction.',
                            'recommended_action': 'Investigate group B shift.',
                            'diagnostics_comment': 'Analyzed: exact match; pairwise and capability checks enabled.',
                            'metric_flags': 'LOW N',
                            'insights': [
                                'Group B runs higher than group A.',
                                'Status: Exact match; mode=Full analysis.',
                            ],
                            'plot_eligibility': {
                                'violin': {'eligible': True, 'skip_reason': ''},
                                'histogram': {'eligible': True, 'skip_reason': ''},
                            },
                            'chart_payload': {
                                'groups': [
                                    {'group': 'A', 'values': [9.99, 10.01, 10.02, 10.02]},
                                    {'group': 'B', 'values': [10.08, 10.11, 10.14, 10.16]},
                                ],
                                'spec_limits': {'lsl': 9.8, 'nominal': 10.0, 'usl': 10.2},
                            },
                            'descriptive_stats': [
                                {'group': 'A', 'n': 4, 'mean': 10.01, 'std': 0.02, 'median': 10.01, 'iqr': 0.03, 'min': 9.99, 'max': 10.03, 'cp': 1.3, 'capability': 1.2, 'capability_type': 'Cpk', 'capability_ci': {'cp': None, 'cpk': {'lower': 0.21250516502733194, 'upper': 0.647494834972668}}, 'best_fit_model': 'norm', 'fit_quality': 'good', 'flags': 'none'},
                                {'group': 'B', 'n': 4, 'mean': 10.12, 'std': 0.03, 'median': 10.12, 'iqr': 0.04, 'min': 10.08, 'max': 10.16, 'cp': 1.1, 'capability': 0.95, 'capability_type': 'Cpk', 'best_fit_model': 'lognorm', 'fit_quality': 'medium', 'flags': 'LOW N'},
                            ],
                            'pairwise_rows': [
                                {'group_a': 'A', 'group_b': 'B', 'delta_mean': 0.11, 'adjusted_p_value': 0.0123, 'effect_size': 0.8, 'difference': 'YES', 'comment': 'DIFFERENCE', 'takeaway': 'These groups differ clearly after correction.', 'test_rationale': 'Welch t-test'},
                            ],
                            'distribution_difference': {
                                'comment / verdict': 'clear difference',
                                'Wasserstein distance': 0.21,
                            },
                            'distribution_pairwise_rows': [
                                {'group_a': 'A', 'group_b': 'B', 'Wasserstein distance': 0.21, 'shape difference': 'YES'},
                            ],
                        }
                    ],
                    'diagnostics': {
                        'metric_count': 1,
                        'group_count': 2,
                        'reference_count': 1,
                        'warning_summary': {'count': 1, 'messages': ['FEATURE_1: LOW N']},
                        'histogram_skip_summary': {
                            'applies': True,
                            'count': 1,
                            'reason_counts': {'low_total_samples': 1},
                        },
                    },
                },
                group_analysis_plot_assets={
                    'metrics': {
                        'FEATURE_1': {
                            'violin': {'image_data': BytesIO(b'violin-bytes'), 'description': 'Violin plot with mean, min, and max annotations.'},
                            'histogram': {'image_data': BytesIO(b'group-hist-bytes'), 'description': 'Histogram with per-group means and capability callout.'},
                        }
                    }
                },
            )

            self.assertEqual(result['html_dashboard_chart_count'], 3)
            self.assertTrue(Path(result['html_dashboard_path']).exists())
            self.assertTrue(Path(result['html_dashboard_assets_path']).exists())

            html_text = Path(result['html_dashboard_path']).read_text(encoding='utf-8')
            self.assertIn('<noscript><p class="runtime-note dashboard-noscript-notice">', html_text)
            self.assertIn('<noscript><style>.dashboard-control-bar, .plotly-shell, .plotly-chart', html_text)
            self.assertIn('Diameter / X', html_text)
            self.assertIn('Extended histogram', html_text)
            self.assertIn('Report metadata', html_text)
            self.assertIn('Carrier Plate', html_text)
            self.assertIn('metrology-v2', html_text)
            self.assertIn('M. Nowak', html_text)
            self.assertIn('production', html_text)
            self.assertIn('night shift audit', html_text)
            self.assertNotIn(
                '<img src="report_dashboard_assets/section_001_diameter-x_histogram_01.png" alt="Diameter / X"><div class="detail-grid">',
                html_text,
            )
            self.assertNotIn('Backend diagnostics', html_text)
            self.assertNotIn('chart_renderer: status=native_available', html_text)
            self.assertNotIn('Embedded dashboard manifest', html_text)
            self.assertNotIn('Chart metadata', html_text)
            self.assertNotIn('"payload_summary"', html_text)
            self.assertNotIn('"payload_details"', html_text)
            self.assertNotIn('backend-badge', html_text)
            self.assertNotIn('Native renders', html_text)
            self.assertNotIn('Matplotlib renders', html_text)
            self.assertIn('Group comparison', html_text)
            self.assertIn('FEATURE_1', html_text)
            self.assertIn('Interactive chart', html_text)
            self.assertIn('plotly-chart', html_text)
            self.assertIn('Image snapshot.', html_text)
            self.assertNotIn('Workbook-matching PNG snapshot.', html_text)
            generation_name = Path(result['html_dashboard_assets_path']).name
            self.assertIn(
                f'{generation_name}/' + next(
                    Path(result['html_dashboard_assets_path']).glob('section_001_*.png')
                ).name,
                html_text,
            )
            self.assertIn('data-plotly-spec-light=', html_text)
            embedded_specs = _embedded_plotly_specs(html_text)
            self.assertEqual(len(embedded_specs), 3)
            histogram_specs = [
                spec
                for spec in embedded_specs
                if spec.get('layout', {}).get('yaxis', {}).get('title', {}).get('text') == 'Frequency (%)'
            ]
            self.assertTrue(histogram_specs)
            self.assertTrue(
                any(
                    trace.get('histnorm') == 'probability' or trace.get('type') == 'bar'
                    for spec in histogram_specs
                    for trace in spec.get('data', [])
                )
            )
            self.assertNotIn('Theme-aware Plotly colors follow the current mode.', html_text)
            self.assertIn('theme-switch', html_text)
            self.assertIn('dashboard-control-bar', html_text)
            self.assertIn('visual-settings-trigger', html_text)
            self.assertIn('dashboard-visual-dialog', html_text)
            self.assertIn('id="dashboard-visual-preset"', html_text)
            self.assertIn('id="dashboard-visual-point-search"', html_text)
            self.assertIn('id="dashboard-visual-point-mark"', html_text)
            self.assertIn('plotly-point-controls', html_text)
            self.assertIn('data-dashboard-point-controls', html_text)
            self.assertIn('window.metrolizaEnsureInlinePointControls', html_text)
            self.assertIn('<option value="auto" selected>', html_text)
            self.assertIn('data-visual-palette-index="0"', html_text)
            self.assertNotIn('data-visual-opacity', html_text)
            self.assertIn(f'{generation_name}/plotly-2.27.0.min.js', html_text)
            self.assertTrue((Path(result['html_dashboard_assets_path']) / 'plotly.min.js.LICENSE.txt').is_file())
            self.assertNotIn('cdn.plot.ly/plotly-2.27.0.min.js', html_text)
            self.assertIn('data-theme-choice="auto"', html_text)
            self.assertIn('data-theme-choice="light"', html_text)
            self.assertIn('data-theme-choice="dark"', html_text)
            self.assertIn('metroliza-dashboard-theme', html_text)
            self.assertIn('metroliza-dashboard-visuals', html_text)
            self.assertIn('metroliza-dashboard-point-marks', html_text)
            self.assertIn('prefers-color-scheme: dark', html_text)
            self.assertIn('window.Plotly.react', html_text)
            self.assertIn('delete lightboxPlotly.__metrolizaVisualSelectionHandlers;', html_text)
            self.assertIn('preservePlotlyTraceVisibility(container, data);', html_text)
            self.assertIn('applyDashboardVisualsToPlotlySpec(baseSpec)', html_text)
            self.assertIn('data-dashboard-chart-key="section-001:chart-01"', html_text)
            self.assertIn('applyDashboardPointMarksToPlotlySpec(visualSpec, chartKey)', html_text)
            self.assertIn(
                "'data-plotly-spec-light', 'data-plotly-spec-dark', 'data-plotly-spec', 'data-dashboard-chart-key'",
                html_text,
            )
            self.assertIn('"initialSettings":{', html_text)
            self.assertIn('"preset":"custom"', html_text)
            self.assertIn('"palette_preset":"custom"', html_text)
            self.assertIn('#123456', html_text)
            self.assertIn('initializeDashboardVisualControls();', html_text)
            self.assertIn('refreshOpenLightboxPlotly();', html_text)
            self.assertIn(
                "const annotationBgcolor = Object.prototype.hasOwnProperty.call(annotation, 'bgcolor')",
                html_text,
            )
            self.assertIn('plotly-expand-trigger', html_text)
            self.assertIn('Open large view', html_text)
            self.assertIn('Open larger view: Diameter / X', html_text)
            self.assertIn('<header class="hero" id="dashboard-start">', html_text)
            self.assertIn(
                '<a class="section-chip section-chip--back" href="#dashboard-start" role="button">'
                'Back to dashboard start</a>',
                html_text,
            )
            self.assertIn(
                '<a class="section-chip section-chip--back" href="#group-analysis" role="button">'
                'Back to group comparison</a>',
                html_text,
            )
            self.assertIn('<a class="section-chip" href="#group-metric-001">FEATURE_1</a>', html_text)
            self.assertIn('Recommended action', html_text)
            self.assertIn('Investigate group B shift.', html_text)
            self.assertIn('Detailed tables', html_text)
            self.assertIn('Pairwise comparisons', html_text)
            self.assertIn('Descriptive stats', html_text)
            self.assertIn('At least 6 total numeric samples are required.', html_text)
            self.assertIn('metric-summary-grid detail-grid', html_text)
            self.assertLess(html_text.index('Metric summary'), html_text.index('Detailed tables'))
            self.assertLess(html_text.index('Key takeaways'), html_text.index('Detailed tables'))
            self.assertLess(html_text.index('Recommended action'), html_text.index('Detailed tables'))
            self.assertNotIn('low_total_samples', html_text)
            self.assertNotIn('mode=Full analysis', html_text)
            self.assertNotIn('Plot eligibility', html_text)
            self.assertNotIn('Analyzed: exact match; pairwise and capability checks enabled.', html_text)
            self.assertNotIn('Capability CI', html_text)
            self.assertNotIn('Cpk: 95% CI 0.213 to 0.647', html_text)
            self.assertIn('<th>Cpk</th>', html_text)
            self.assertIn('chart-lightbox', html_text)
            self.assertIn('chart-lightbox-plotly', html_text)
            self.assertIn('data-lightbox-route="image"', html_text)
            self.assertIn('data-lightbox-route="plotly"', html_text)
            self.assertIn("const lightboxPlotly = document.getElementById('chart-lightbox-plotly');", html_text)
            self.assertIn('renderPlotlyContainer(lightboxPlotly', html_text)
            self.assertIn('window.Plotly.purge(lightboxPlotly)', html_text)
            self.assertIn('window.Plotly.Plots.resize(lightboxPlotly)', html_text)
            self.assertIn("document.querySelectorAll('.dragcover').forEach((overlay) => {", html_text)
            self.assertIn("lightbox.addEventListener('close', resetLightboxState);", html_text)
            self.assertIn('chart-image-trigger', html_text)
            self.assertIn('Open larger view: Diameter / X', html_text)
            self.assertIn(
                "document.querySelectorAll('.chart-image-trigger[data-lightbox-route=\"image\"]').forEach((trigger) => {",
                html_text,
            )
            self.assertIn('openImageLightbox(source, caption);', html_text)
            self.assertIn(
                "document.querySelectorAll('.plotly-expand-trigger[data-lightbox-route=\"plotly\"]').forEach((trigger) => {",
                html_text,
            )
            self.assertNotIn("const plotlySource = chartCard ? chartCard.querySelector('.plotly-chart') : null;", html_text)
            self.assertNotIn('if (plotlySource && window.Plotly && openPlotlyLightbox(plotlySource, caption)) {', html_text)
            self.assertNotIn('Capability type', html_text)
            self.assertNotIn('"cp": null', html_text)

            asset_files = list(Path(result['html_dashboard_assets_path']).glob('*.png'))
            self.assertEqual(len(asset_files), 3)
            self.assertIn(b'png-bytes', {path.read_bytes() for path in asset_files})
            plotly_asset = Path(result['html_dashboard_assets_path']) / 'plotly-2.27.0.min.js'
            self.assertTrue(plotly_asset.exists())
            self.assertGreater(plotly_asset.stat().st_size, 1_000_000)
            timings = result['html_dashboard_timings_s']
            self.assertIn('plotly_spec_generation', timings)
            self.assertIn('plotly_spec_generation_section_charts', timings)
            self.assertIn('plotly_spec_generation_group_analysis', timings)
            self.assertIn('plotly_json_measurement', timings)
            self.assertIn('plotly_budget_pruning', timings)
            self.assertIn('image_asset_writes_section_charts', timings)
            self.assertIn('image_asset_writes_group_analysis', timings)
            self.assertIn('html_write', timings)
            self.assertGreaterEqual(timings['total'], timings['plotly_spec_generation'])
            self.assertEqual(result['html_dashboard_plotly_spec_count'], 3)

    def test_failed_regeneration_preserves_previous_html_and_asset_generation(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            html_path = Path(tmpdir) / 'report_dashboard.html'
            assets_dir = resolve_html_dashboard_assets_dir(html_path)
            old_result = write_export_html_dashboard(
                output_path=html_path,
                assets_dir=assets_dir,
                sections=[
                    {
                        'header': 'Old',
                        'charts': [
                            {
                                'chart_type': 'histogram',
                                'title': 'Old chart',
                                'image_buffer': BytesIO(b'old-image'),
                            }
                        ],
                    }
                ],
            )
            old_html = html_path.read_bytes()
            old_generation = Path(old_result['html_dashboard_assets_path'])
            old_image = next(old_generation.glob('*.png'))

            with patch(
                'metroliza.charts.export_html_dashboard._coerce_image_bytes',
                side_effect=[b'new-image', RuntimeError('render failed')],
            ):
                with self.assertRaisesRegex(RuntimeError, 'render failed'):
                    write_export_html_dashboard(
                        output_path=html_path,
                        assets_dir=assets_dir,
                        sections=[
                            {
                                'header': 'New',
                                'charts': [
                                    {'chart_type': 'histogram', 'image_buffer': b'first'},
                                    {'chart_type': 'histogram', 'image_buffer': b'second'},
                                ],
                            }
                        ],
                    )

            self.assertEqual(old_html, html_path.read_bytes())
            self.assertEqual(b'old-image', old_image.read_bytes())
            self.assertEqual(
                [old_generation],
                list(assets_dir.parent.glob(f'{assets_dir.name}.generation-*')),
            )

    def test_successful_regeneration_removes_obsolete_asset_generation(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            html_path = Path(tmpdir) / 'report_dashboard.html'
            assets_dir = resolve_html_dashboard_assets_dir(html_path)
            old_result = write_export_html_dashboard(
                output_path=html_path,
                assets_dir=assets_dir,
                sections=[
                    {
                        'header': 'Old',
                        'charts': [
                            {'chart_type': 'histogram', 'image_buffer': b'old-1'},
                            {'chart_type': 'histogram', 'image_buffer': b'old-2'},
                        ],
                    }
                ],
            )
            old_generation = Path(old_result['html_dashboard_assets_path'])
            orphan_generation = assets_dir.with_name(
                f'{assets_dir.name}.generation-interrupted'
            )
            orphan_generation.mkdir()
            (orphan_generation / 'partial.png').write_bytes(b'partial')

            new_result = write_export_html_dashboard(
                output_path=html_path,
                assets_dir=assets_dir,
                sections=[
                    {
                        'header': 'New',
                        'charts': [
                            {'chart_type': 'histogram', 'image_buffer': b'new-only'},
                        ],
                    }
                ],
            )
            new_generation = Path(new_result['html_dashboard_assets_path'])

            self.assertFalse(old_generation.exists())
            self.assertFalse(orphan_generation.exists())
            self.assertTrue(new_generation.exists())
            self.assertEqual(
                [b'new-only'],
                [path.read_bytes() for path in new_generation.glob('*.png')],
            )
            self.assertIn(new_generation.name, html_path.read_text(encoding='utf-8'))

    def test_same_output_writers_serialize_generation_and_cleanup(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            html_path = Path(tmpdir) / 'report_dashboard.html'
            assets_dir = resolve_html_dashboard_assets_dir(html_path)
            first_entered = Event()
            second_started = Event()
            second_entered = Event()
            release_first = Event()

            def write_generation(**kwargs):
                writer = kwargs['sections'][0]['header']
                generation_directory = Path(kwargs['assets_dir'])
                generation_directory.mkdir(parents=True, exist_ok=True)
                if writer == 'First':
                    first_entered.set()
                    if not release_first.wait(5):
                        raise TimeoutError('Timed out waiting to release first dashboard writer')
                else:
                    second_entered.set()
                (generation_directory / 'writer.txt').write_text(writer, encoding='utf-8')
                Path(kwargs['output_path']).write_text(
                    f'{generation_directory.name}/writer.txt:{writer}',
                    encoding='utf-8',
                )
                return {'writer': writer}

            def publish(writer):
                return write_export_html_dashboard(
                    output_path=html_path,
                    assets_dir=assets_dir,
                    sections=[{'header': writer, 'charts': []}],
                )

            def publish_second():
                second_started.set()
                return publish('Second')

            with patch(
                'metroliza.charts.export_html_dashboard._write_export_html_dashboard_generation',
                side_effect=write_generation,
            ):
                with ThreadPoolExecutor(max_workers=2) as executor:
                    first_future = executor.submit(publish, 'First')
                    self.assertTrue(first_entered.wait(2))
                    second_future = executor.submit(publish_second)
                    self.assertTrue(second_started.wait(2))
                    second_entered_while_first_active = second_entered.wait(0.25)
                    release_first.set()
                    first_result = first_future.result(timeout=5)
                    second_result = second_future.result(timeout=5)

            self.assertFalse(second_entered_while_first_active)
            self.assertFalse(Path(first_result['html_dashboard_assets_path']).exists())
            final_generation = Path(second_result['html_dashboard_assets_path'])
            self.assertTrue(final_generation.exists())
            self.assertEqual(
                'Second',
                (final_generation / 'writer.txt').read_text(encoding='utf-8'),
            )
            self.assertIn(
                f'{final_generation.name}/writer.txt:Second',
                html_path.read_text(encoding='utf-8'),
            )
            self.assertEqual(
                [final_generation],
                list(assets_dir.parent.glob(f'{assets_dir.name}.generation-*')),
            )

    def test_publication_lock_serializes_other_processes(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            html_path = Path(tmpdir) / 'report_dashboard.html'
            process_context = get_context('spawn')
            process_acquired = process_context.Event()
            release_process = process_context.Event()
            waiter_acquired = Event()
            waiter_started = Event()
            waiter_errors = []
            process = process_context.Process(
                target=_hold_dashboard_publication_lock_in_process,
                args=(str(html_path), process_acquired, release_process),
            )
            waiter = None
            process.start()
            try:
                self.assertTrue(process_acquired.wait(10))

                def wait_for_publication_lock():
                    waiter_started.set()
                    try:
                        with _dashboard_publication_lock(html_path):
                            waiter_acquired.set()
                    except BaseException as exc:
                        waiter_errors.append(exc)

                waiter = Thread(target=wait_for_publication_lock, daemon=True)
                waiter.start()
                self.assertTrue(waiter_started.wait(2))
                waiter_acquired_while_process_active = waiter_acquired.wait(1)
            finally:
                release_process.set()
                process.join(10)
                if process.is_alive():
                    process.terminate()
                    process.join(5)
                if waiter is not None:
                    waiter.join(5)

            self.assertFalse(waiter_acquired_while_process_active)
            self.assertEqual(0, process.exitcode)
            self.assertEqual([], waiter_errors)
            self.assertTrue(waiter_acquired.is_set())
            self.assertIsNotNone(waiter)
            self.assertFalse(waiter.is_alive())

    def test_different_output_writers_can_build_in_parallel(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            dashboard_paths = [
                Path(tmpdir) / 'first_dashboard.html',
                Path(tmpdir) / 'second_dashboard.html',
            ]
            writers_inside_generation = Barrier(2)

            def write_generation(**kwargs):
                generation_directory = Path(kwargs['assets_dir'])
                generation_directory.mkdir(parents=True, exist_ok=True)
                writers_inside_generation.wait(timeout=5)
                (generation_directory / 'writer.txt').write_text('complete', encoding='utf-8')
                Path(kwargs['output_path']).write_text(
                    f'{generation_directory.name}/writer.txt',
                    encoding='utf-8',
                )
                return {}

            def publish(dashboard_path):
                return write_export_html_dashboard(
                    output_path=dashboard_path,
                    assets_dir=resolve_html_dashboard_assets_dir(dashboard_path),
                    sections=[],
                )

            with patch(
                'metroliza.charts.export_html_dashboard._write_export_html_dashboard_generation',
                side_effect=write_generation,
            ):
                with ThreadPoolExecutor(max_workers=2) as executor:
                    results = list(executor.map(publish, dashboard_paths))

            for result in results:
                self.assertTrue(Path(result['html_dashboard_path']).exists())
                self.assertTrue(Path(result['html_dashboard_assets_path']).exists())

    def test_write_export_html_dashboard_section_sample_size_is_independent_from_plot_count(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            excel_file = Path(tmpdir) / 'report.xlsx'
            html_path = resolve_html_dashboard_path(excel_file)
            assets_dir = resolve_html_dashboard_assets_dir(html_path)

            result = write_export_html_dashboard(
                excel_file=excel_file,
                output_path=html_path,
                assets_dir=assets_dir,
                sections=[
                    {
                        'header': 'Diameter / X',
                        'subtitle': 'Reference R-100',
                        'reference': 'R-100',
                        'axis': 'X',
                        'grouping_applied': False,
                        'sample_size': 25,
                        'limits': {'nominal': 10.0, 'lsl': 9.8, 'usl': 10.2},
                        'summary_rows': [('Samples', '25')],
                        'charts': [
                            {
                                'chart_type': 'distribution',
                                'title': 'Diameter / X',
                                'backend': 'native',
                                'image_buffer': BytesIO(b'png-bytes'),
                                'payload': {
                                    'type': 'distribution',
                                    'render_mode': 'violin',
                                    'labels': ['All'],
                                    'series': [[10.0 + index * 0.01 for index in range(8)]],
                                    'x_label': 'Measurement set',
                                    'y_label': 'Measurement',
                                    'limits': {'nominal': 10.0, 'lsl': 9.8, 'usl': 10.2},
                                },
                                'note': 'Violin distribution view',
                            }
                        ],
                    }
                ],
                chart_observability_summary={},
            )

            html_text = Path(result['html_dashboard_path']).read_text(encoding='utf-8')

        self.assertIn('Sample size: 25', html_text)
        embedded_specs = _embedded_plotly_specs(html_text)
        self.assertTrue(embedded_specs)
        violin_trace = next(trace for trace in embedded_specs[0]['data'] if trace.get('type') == 'violin')
        self.assertEqual(embedded_specs[0]['layout']['xaxis']['title']['text'], 'Measurement set')
        self.assertEqual(violin_trace['name'], 'All (n=8)')
        self.assertEqual(len(violin_trace['y']), 8)

    def test_write_export_html_dashboard_falls_back_to_png_only_when_plotly_bundle_missing(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            excel_file = Path(tmpdir) / 'report.xlsx'
            html_path = resolve_html_dashboard_path(excel_file)
            assets_dir = resolve_html_dashboard_assets_dir(html_path)

            with patch(
                'metroliza.charts.export_html_dashboard._resolve_bundled_plotly_js_path',
                return_value=Path(tmpdir) / 'missing-plotly.min.js',
            ):
                write_export_html_dashboard(
                    excel_file=excel_file,
                    output_path=html_path,
                    assets_dir=assets_dir,
                    sections=[
                        {
                            'header': 'Diameter / X',
                            'charts': [
                                {
                                    'chart_type': 'histogram',
                                    'title': 'Diameter / X',
                                    'backend': 'native',
                                    'image_buffer': BytesIO(b'png-bytes'),
                                    'payload': {
                                        'type': 'histogram',
                                        'values': [9.9, 10.0, 10.1],
                                        'lsl': 9.8,
                                        'usl': 10.2,
                                    },
                                }
                            ],
                        }
                    ],
                )

            html_text = html_path.read_text(encoding='utf-8')
            self.assertNotIn('<div class="plotly-shell">', html_text)
            self.assertNotIn('class="plotly-expand-trigger"', html_text)
            self.assertNotIn('data-plotly-spec-light=', html_text)
            self.assertNotIn('data-plotly-spec-dark=', html_text)
            self.assertIn('theme-switch', html_text)
            self.assertNotIn('dashboard-visual-dialog', html_text)
            self.assertNotIn('<button type="button" class="visual-settings-trigger"', html_text)
            self.assertIn('Interactive charts are unavailable in this export', html_text)
            self.assertIn('Use the available image snapshots and tables.', html_text)
            self.assertNotIn('Workbook-matching PNG snapshots are shown instead.', html_text)
            self.assertFalse((assets_dir / 'plotly-2.27.0.min.js').exists())

    def test_write_export_html_dashboard_falls_back_to_png_when_plotly_payload_exceeds_budget(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            excel_file = Path(tmpdir) / 'report.xlsx'
            html_path = resolve_html_dashboard_path(excel_file)
            assets_dir = resolve_html_dashboard_assets_dir(html_path)

            result = write_export_html_dashboard(
                excel_file=excel_file,
                output_path=html_path,
                assets_dir=assets_dir,
                sections=[
                    {
                        'header': 'Diameter / X',
                        'charts': [
                            {
                                'chart_type': 'histogram',
                                'title': 'Diameter / X',
                                'backend': 'native',
                                'image_buffer': BytesIO(b'png-bytes'),
                                'payload': {
                                    'type': 'histogram',
                                    'values': [9.9, 10.0, 10.1],
                                    'lsl': 9.8,
                                    'usl': 10.2,
                                },
                            }
                        ],
                    }
                ],
                plotly_spec_count_budget=0,
                plotly_serialized_json_bytes_budget=10_000_000,
            )

            html_text = html_path.read_text(encoding='utf-8')
            self.assertEqual(result['html_dashboard_plotly_spec_count'], 1)
            self.assertEqual(result['html_dashboard_interactive_chart_count'], 0)
            self.assertEqual(result['html_dashboard_embedded_plotly_spec_count'], 0)
            self.assertGreater(result['html_dashboard_plotly_serialized_json_bytes'], 0)
            self.assertEqual(result['html_dashboard_embedded_plotly_serialized_json_bytes'], 0)
            self.assertGreater(result['html_dashboard_html_bytes'], 0)
            self.assertEqual(result['html_dashboard_plotly_budget']['status'], 'over_budget')
            self.assertIn('spec_count>0', result['html_dashboard_plotly_budget']['reason'])
            self.assertNotIn('<div class="plotly-shell">', html_text)
            self.assertNotIn('data-plotly-spec-light=', html_text)
            self.assertIn('theme-switch', html_text)
            self.assertNotIn('dashboard-visual-dialog" aria-label=', html_text)
            self.assertIn('Interactive charts are unavailable in this export', html_text)
            self.assertFalse((assets_dir / 'plotly-2.27.0.min.js').exists())

    def test_write_export_html_dashboard_none_budget_keeps_plotly_specs(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            excel_file = Path(tmpdir) / 'report.xlsx'
            html_path = resolve_html_dashboard_path(excel_file)
            assets_dir = resolve_html_dashboard_assets_dir(html_path)

            result = write_export_html_dashboard(
                excel_file=excel_file,
                output_path=html_path,
                assets_dir=assets_dir,
                sections=[
                    {
                        'header': 'Diameter / X',
                        'charts': [
                            {
                                'chart_type': 'histogram',
                                'title': 'Diameter / X',
                                'backend': 'native',
                                'image_buffer': BytesIO(b'png-bytes'),
                                'payload': {
                                    'type': 'histogram',
                                    'values': [9.9, 10.0, 10.1],
                                    'lsl': 9.8,
                                    'usl': 10.2,
                                },
                            }
                        ],
                    }
                ],
                plotly_spec_count_budget=None,
                plotly_serialized_json_bytes_budget=None,
            )

            html_text = html_path.read_text(encoding='utf-8')
            self.assertEqual(result['html_dashboard_plotly_spec_count'], 1)
            self.assertEqual(result['html_dashboard_interactive_chart_count'], 1)
            self.assertEqual(result['html_dashboard_plotly_budget']['status'], 'within_budget')
            self.assertIsNone(result['html_dashboard_plotly_budget']['spec_count_budget'])
            self.assertIsNone(
                result['html_dashboard_plotly_budget']['serialized_json_bytes_budget']
            )
            self.assertIn('<div class="plotly-shell">', html_text)
            self.assertTrue(
                (Path(result['html_dashboard_assets_path']) / 'plotly-2.27.0.min.js').exists()
            )

    def test_write_export_html_dashboard_keeps_plotly_subset_when_budget_exceeded(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            excel_file = Path(tmpdir) / 'report.xlsx'
            html_path = resolve_html_dashboard_path(excel_file)
            assets_dir = resolve_html_dashboard_assets_dir(html_path)
            chart_payload = {
                'type': 'histogram',
                'values': [9.9, 10.0, 10.1],
                'lsl': 9.8,
                'usl': 10.2,
            }

            result = write_export_html_dashboard(
                excel_file=excel_file,
                output_path=html_path,
                assets_dir=assets_dir,
                sections=[
                    {
                        'header': 'Diameter / X',
                        'charts': [
                            {
                                'chart_type': 'histogram',
                                'title': 'Diameter / X',
                                'backend': 'native',
                                'image_buffer': BytesIO(b'png-bytes'),
                                'payload': chart_payload,
                            },
                            {
                                'chart_type': 'histogram',
                                'title': 'Diameter / Y',
                                'backend': 'native',
                                'image_buffer': BytesIO(b'png-bytes'),
                                'payload': dict(chart_payload, values=[10.2, 10.3, 10.4]),
                            },
                        ],
                    }
                ],
                plotly_spec_count_budget=1,
                plotly_serialized_json_bytes_budget=10_000_000,
            )

            html_text = html_path.read_text(encoding='utf-8')
            self.assertEqual(result['html_dashboard_plotly_spec_count'], 2)
            self.assertEqual(result['html_dashboard_interactive_chart_count'], 1)
            self.assertEqual(result['html_dashboard_embedded_plotly_spec_count'], 1)
            self.assertGreater(result['html_dashboard_embedded_plotly_serialized_json_bytes'], 0)
            self.assertLess(
                result['html_dashboard_embedded_plotly_serialized_json_bytes'],
                result['html_dashboard_plotly_serialized_json_bytes'],
            )
            self.assertEqual(result['html_dashboard_plotly_budget']['status'], 'over_budget')
            self.assertIn('spec_count>1', result['html_dashboard_plotly_budget']['reason'])
            self.assertIn('<div class="plotly-shell">', html_text)
            self.assertIn('1 interactive chart was replaced with image snapshots', html_text)
            self.assertIn('The export includes interactive data for 1 chart.', html_text)
            self.assertTrue(
                (Path(result['html_dashboard_assets_path']) / 'plotly-2.27.0.min.js').exists()
            )

    def test_plotly_chart_spec_bundle_exposes_light_and_dark_variants(self):
        with patch('metroliza.charts.export_html_dashboard.plotstats_export_charts_enabled', return_value=False):
            bundle = _build_plotly_chart_spec_bundle(
                {
                    'type': 'histogram',
                    'values': [9.9, 10.0, 10.1, 10.2],
                    'limits': {'lsl': 9.8, 'nominal': 10.0, 'usl': 10.2},
                },
                title='Diameter / X',
            )

        self.assertIn('light', bundle)
        self.assertIn('dark', bundle)
        self.assertEqual(bundle['light']['layout']['font']['color'], '#162330')
        self.assertEqual(bundle['dark']['layout']['font']['color'], '#edf3fb')
        self.assertNotEqual(bundle['light']['layout']['colorway'], bundle['dark']['layout']['colorway'])

    def test_plotly_chart_spec_bundle_builds_data_once_and_derives_dark_theme(self):
        package_spec = {
            'data': [
                {
                    'type': 'scatter',
                    'x': [1, 2, 3],
                    'y': [4, 5, 6],
                    'marker': {'color': '#245a5a', 'line': {'color': '#ffffff'}},
                }
            ],
            'layout': {
                'font': {'color': '#162330'},
                'colorway': ['#245a5a'],
                'xaxis': {'gridcolor': '#d9e2ec'},
                'shapes': [{'line': {'color': '#b45309'}}],
            },
            'config': {'responsive': True},
        }
        with (
            patch('metroliza.charts.export_html_dashboard.plotstats_export_charts_enabled', return_value=True),
            patch('metroliza.charts.export_html_dashboard.build_plotstats_dashboard_spec', return_value=package_spec) as artifact,
        ):
            bundle = _build_plotly_chart_spec_bundle(
                {'type': 'histogram', 'values': [1.0, 2.0, 3.0]},
                title='Summary Histogram',
            )

        artifact.assert_called_once()
        self.assertEqual(bundle['light'], package_spec)
        self.assertEqual(bundle['dark']['data'][0]['x'], [1, 2, 3])
        self.assertEqual(bundle['dark']['layout']['font']['color'], '#edf3fb')
        self.assertNotEqual(bundle['dark']['data'][0]['marker']['color'], '#245a5a')
        self.assertNotEqual(bundle['dark']['layout']['shapes'][0]['line']['color'], '#b45309')

    def test_plotly_visual_settings_recolor_histogram_and_preserve_dark_theme(self):
        settings = {
            'series': {
                'palette': ['#123456'],
                'opacity': {'histogram': 0.42},
                'patterns': ['/'],
                'always_distinguish': True,
                'outline_color': '#654321',
                'outline_width': 2,
            }
        }
        with patch('metroliza.charts.export_html_dashboard.plotstats_export_charts_enabled', return_value=False):
            bundle = _build_plotly_chart_spec_bundle(
                {
                    'type': 'histogram',
                    'values': [9.9, 10.0, 10.1, 10.2],
                    'limits': {'lsl': 9.8, 'nominal': 10.0, 'usl': 10.2},
                },
                title='Diameter / X',
                plotly_visual_settings=settings,
            )

        for variant in ('light', 'dark'):
            trace = bundle[variant]['data'][0]
            self.assertEqual(trace['marker']['color'], '#123456')
            self.assertNotEqual(trace['marker']['line']['color'], '#654321')
            self.assertNotEqual(trace['marker']['line']['width'], 2)
            self.assertEqual(trace['marker']['pattern']['shape'], '/')
            self.assertEqual(trace['opacity'], 0.42)
            self.assertEqual(bundle[variant]['layout']['colorway'], ['#123456'])
        self.assertEqual(bundle['dark']['layout']['font']['color'], '#edf3fb')
        self.assertNotIn('shapes', bundle['light']['layout'])

    def test_plotly_visual_settings_apply_group_histogram_patterns_and_mean_colors(self):
        settings = {
            'series': {
                'palette': ['#111111', '#111122'],
                'opacity': {'grouped_histogram': 0.44},
                'patterns': ['/', '\\'],
                'auto_distinguish': True,
            },
            'stat_lines': {'accent_by_stat': True},
        }
        with patch('metroliza.charts.export_html_dashboard.plotstats_export_charts_enabled', return_value=False):
            bundle = _build_group_analysis_plotly_spec_bundle(
                'FEATURE_1',
                'histogram',
                {
                    'groups': [
                        {'group': 'A', 'values': [1.0, 2.0, 3.0]},
                        {'group': 'B', 'values': [1.1, 2.1, 3.1]},
                    ],
                },
                plotly_visual_settings=settings,
            )

        light = bundle['light']
        bars = [trace for trace in light['data'] if trace.get('type') == 'histogram']
        self.assertEqual([trace['marker']['color'] for trace in bars], ['#111111', '#111122'])
        self.assertEqual([trace['marker']['pattern']['shape'] for trace in bars], ['/', '\\'])
        self.assertTrue(all(trace['opacity'] == 0.44 for trace in bars))
        mean_traces = [
            trace for trace in light['data']
            if str(trace.get('name') or '').startswith(('(A) Mean=', '(B) Mean='))
        ]
        self.assertEqual(len(mean_traces), 2)
        self.assertTrue(all(trace.get('showlegend') is True for trace in mean_traces))
        self.assertNotEqual(mean_traces[0]['line']['color'], '#111111')
        self.assertNotIn('shapes', light['layout'])
        self.assertNotIn('annotations', light['layout'])

    def test_plotly_visual_settings_apply_scatter_marker_symbols(self):
        settings = {
            'series': {
                'palette': ['#345678'],
                'opacity': {'scatter': 0.61, 'trend': 0.27},
                'marker_symbols': ['diamond'],
                'always_distinguish': True,
                'marker_size': 11,
            }
        }
        with patch('metroliza.charts.export_html_dashboard.plotstats_export_charts_enabled', return_value=False):
            bundle = _build_plotly_chart_spec_bundle(
                {
                    'type': 'trend',
                    'x_values': [1, 2, 3],
                    'y_values': [10.0, 10.2, 10.4],
                },
                title='Trend',
                plotly_visual_settings=settings,
            )

        measurements = _trace_by_name(bundle['light'], 'Measurements')
        self.assertEqual(measurements['marker']['color'], '#345678')
        self.assertEqual(measurements['marker']['symbol'], 'diamond')
        self.assertEqual(measurements['marker']['size'], 11)
        self.assertEqual(measurements['opacity'], 0.61)
        self.assertEqual(measurements['meta']['dashboard_visual_chart_kind'], 'scatter')
        trend = _trace_by_name(bundle['light'], 'Trend')
        self.assertEqual(trend['opacity'], 0.27)
        self.assertEqual(trend['meta']['dashboard_visual_role'], 'trend')
        self.assertEqual(trend['meta']['dashboard_visual_chart_kind'], 'trend')
        self.assertEqual(_trace_by_name(bundle['dark'], 'Measurements')['marker']['color'], '#345678')

    def test_group_analysis_histogram_plotly_spec_uses_shared_bins_for_overlay(self):
        all_values = [9.99, 10.01, 10.02, 10.03, 10.08, 10.11, 10.14, 10.16]
        with patch('metroliza.charts.export_html_dashboard.plotstats_export_charts_enabled', return_value=False):
            spec = _build_group_analysis_plotly_spec(
                'FEATURE_1',
                'histogram',
                {
                    'groups': [
                        {'group': 'A', 'values': [9.99, 10.01, 10.02, 10.03]},
                        {'group': 'B', 'values': [10.08, 10.11, 10.14, 10.16]},
                    ],
                    'spec_limits': {'lsl': 9.8, 'nominal': 10.0, 'usl': 10.2},
                },
            )

        self.assertEqual(spec['layout']['barmode'], 'overlay')
        self.assertEqual(spec['layout']['hovermode'], 'x unified')
        self.assertEqual([trace['name'] for trace in spec['data'][:2]], ['A', 'B'])
        self.assertEqual(spec['data'][0]['bingroup'], spec['data'][1]['bingroup'])
        self.assertEqual(spec['data'][0]['xbins'], spec['data'][1]['xbins'])
        self.assertEqual(spec['layout']['yaxis']['title']['text'], 'Frequency (%)')
        self.assertEqual(spec['layout']['yaxis']['tickformat'], '.0%')
        self.assertEqual(spec['data'][0]['histnorm'], 'probability')
        self.assertEqual(spec['data'][1]['histnorm'], 'probability')
        self.assertIn('Frequency=%{y:.2%}', spec['data'][0]['hovertemplate'])
        trace_colors = [trace['marker']['color'] for trace in spec['data'][:2]]
        mean_traces = [trace for trace in spec['data'] if str(trace.get('name') or '').startswith(('(A) Mean=', '(B) Mean='))]
        self.assertEqual({trace['name'] for trace in mean_traces}, {'(A) Mean=10.013', '(B) Mean=10.123'})
        self.assertEqual([trace['line']['color'] for trace in mean_traces], trace_colors[:2])
        self.assertTrue(all(trace.get('visible') != 'legendonly' for trace in mean_traces))
        self.assertTrue(all(trace['y'] == [0.0, 1.0] for trace in mean_traces))
        self.assertNotIn('shapes', spec['layout'])
        self.assertNotIn('annotations', spec['layout'])
        expected_bin_count = resolve_histogram_bin_count(all_values)['bin_count']
        expected_bin_width = (max(all_values) - min(all_values)) / expected_bin_count
        self.assertAlmostEqual(spec['data'][0]['xbins']['size'], expected_bin_width)

    def test_group_analysis_histogram_plotly_spec_keeps_close_mean_lines_trace_controlled(self):
        with patch('metroliza.charts.export_html_dashboard.plotstats_export_charts_enabled', return_value=False):
            spec = _build_group_analysis_plotly_spec(
                'FEATURE_1',
                'histogram',
                {
                    'groups': [
                        {'group': 'A', 'values': [1.0, 2.0]},
                        {'group': 'B', 'values': [1.0, 2.0]},
                    ],
                },
            )

        group_mean_traces = [
            trace for trace in spec['data']
            if str(trace.get('name') or '').startswith(('(A) Mean=', '(B) Mean='))
        ]
        self.assertEqual(
            [trace['name'] for trace in group_mean_traces],
            ['(A) Mean=1.5', '(B) Mean=1.5'],
        )
        self.assertTrue(all(trace['x'] == [1.5, 1.5] for trace in group_mean_traces))
        self.assertTrue(all(trace['y'] == [0.0, 0.5] for trace in group_mean_traces))
        self.assertNotIn('shapes', spec['layout'])
        self.assertNotIn('annotations', spec['layout'])

    def test_group_analysis_violin_plotly_spec_uses_numeric_axis_with_label_ticks(self):
        with patch('metroliza.charts.export_html_dashboard.plotstats_export_charts_enabled', return_value=False):
            spec = _build_group_analysis_plotly_spec(
                'FEATURE_1',
                'violin',
                {
                    'groups': [
                        {'group': '73211', 'values': [9.99, 10.01, 10.03]},
                        {'group': 'A', 'values': [10.08, 10.11, 10.16]},
                        {'group': 'POPULATION', 'values': [9.95, 10.0, 10.05]},
                    ],
                },
            )

        xaxis = spec['layout']['xaxis']
        self.assertEqual(xaxis['type'], 'linear')
        self.assertEqual(xaxis['range'], [0.5, 3.5])
        self.assertEqual(xaxis['tickvals'], [1, 2, 3])
        self.assertEqual(xaxis['ticktext'], ['73211', 'A', 'POPULATION'])
        trace_names = [trace['name'] for trace in spec['data']]
        self.assertIn('73211 (n=3)', trace_names)
        self.assertIn('A (n=3)', trace_names)
        self.assertIn('POPULATION (n=3)', trace_names)
        self.assertIn('(73211) Mean=10.010', trace_names)
        self.assertIn('(A) Q1=10.095', trace_names)
        self.assertIn('(POPULATION) Median=10.000', trace_names)
        stat_traces = [trace for trace in spec['data'] if trace.get('visible') == 'legendonly']
        self.assertTrue(stat_traces)
        self.assertTrue(
            all(
                trace.get('x') == [0.5, 3.5]
                for trace in stat_traces
            )
        )
        self.assertTrue(
            all(
                isinstance(x_value, int)
                for trace in spec['data']
                if trace.get('type') == 'violin'
                for x_value in trace['x']
            )
        )

    def test_group_analysis_violin_single_group_fallback_uses_trace_controlled_lines(self):
        with patch('metroliza.charts.export_html_dashboard.plotstats_export_charts_enabled', return_value=False):
            spec = _build_group_analysis_plotly_spec(
                'FEATURE_1',
                'violin',
                {
                    'groups': [
                        {'group': 'A', 'values': [6.469, 6.495, 6.501, 6.687]},
                    ],
                    'spec_limits': {'lsl': 6.2, 'nominal': 6.5, 'usl': 6.8},
                },
            )

        self.assertNotIn('shapes', spec['layout'])
        self.assertNotIn('annotations', spec['layout'])
        self.assertEqual(spec['layout']['xaxis']['range'], [0.5, 1.5])
        self.assertEqual(spec['layout']['xaxis']['tickvals'], [1])
        self.assertEqual(spec['layout']['xaxis']['ticktext'], ['A'])
        violin_trace = next(trace for trace in spec['data'] if trace.get('type') == 'violin')
        self.assertEqual(violin_trace['x'], [1, 1, 1, 1])

        stat_trace = _trace_by_name(spec, 'Mean=6.5380')
        self.assertEqual(stat_trace['x'], [0.5, 1.5])
        self.assertEqual(stat_trace['y'], [6.538, 6.538])
        self.assertEqual(stat_trace.get('visible'), 'legendonly')

        for name, y_value in {
            'LSL=6.2': 6.2,
            'Nominal=6.5': 6.5,
            'USL=6.8': 6.8,
        }.items():
            reference_trace = _trace_by_name(spec, name)
            self.assertEqual(reference_trace['type'], 'scatter')
            self.assertEqual(reference_trace['mode'], 'lines')
            self.assertEqual(reference_trace['x'], [0.5, 1.5])
            self.assertEqual(reference_trace['y'], [y_value, y_value])
            self.assertNotEqual(reference_trace.get('visible'), 'legendonly')
            self.assertTrue(reference_trace.get('showlegend'))

    def test_group_analysis_violin_plotstats_dedupes_limit_values_with_mixed_rounding(self):
        raw_plotly_spec = {
            'data': [
                {'type': 'violin', 'name': 'A', 'y': [0.1, 0.2, 0.3]},
                {'type': 'scatter', 'mode': 'lines', 'name': 'USL=0.2', 'y': [0.2, 0.2]},
                {'type': 'scatter', 'mode': 'lines', 'name': 'USL=0.200', 'y': [0.2, 0.2]},
            ],
            'layout': {},
        }
        with (
            patch('metroliza.charts.export_html_dashboard.plotstats_export_charts_enabled', return_value=True),
            patch('metroliza.charts.export_html_dashboard.build_plotstats_dashboard_spec', return_value=raw_plotly_spec),
        ):
            spec = _build_group_analysis_plotly_spec(
                'FEATURE_1',
                'violin',
                {
                    'groups': [{'group': 'A', 'values': [0.1, 0.2, 0.3]}],
                    'spec_limits': {'usl': 0.2},
                },
            )

        visible_trace_names = [
            trace.get('name')
            for trace in spec['data']
            if trace.get('showlegend', True) is not False
        ]
        self.assertEqual(visible_trace_names.count('USL=0.2'), 1)
        self.assertNotIn('USL=0.200', visible_trace_names)

    def test_group_analysis_iqr_plotly_spec_includes_group_statistics_in_legend_names(self):
        with patch('metroliza.charts.export_html_dashboard.plotstats_export_charts_enabled', return_value=False):
            spec = _build_plotly_chart_spec(
                {
                    'type': 'iqr',
                    'labels': ['A', 'B'],
                    'series': [[1.0, 2.0, 3.0], [10.0, 12.0, 16.0]],
                },
                title='IQR stats',
            )

        self.assertEqual(spec['layout']['xaxis']['tickvals'], [1, 2])
        self.assertEqual(spec['layout']['xaxis']['ticktext'], ['A', 'B'])
        self.assertEqual(spec['layout']['xaxis']['range'], [0.5, 2.5])
        self.assertEqual(spec['data'][0]['x'], [1, 1, 1])
        self.assertEqual(spec['data'][0]['name'], 'A (n=3)')
        self.assertEqual(spec['data'][1]['name'], 'B (n=3)')
        trace_names = {trace['name'] for trace in spec['data']}
        self.assertIn('(A) Mean=2.0', trace_names)
        self.assertIn('(A) Median=2.000', trace_names)
        self.assertIn('(B) Mean=12.7', trace_names)
        self.assertIn('(B) Max=16.000', trace_names)
        stat_trace = next(trace for trace in spec['data'] if trace['name'] == '(A) Mean=2.0')
        self.assertEqual(stat_trace['x'], [0.5, 2.5])
        self.assertEqual(stat_trace['line']['color'], spec['data'][0]['marker']['color'])

    def test_group_analysis_iqr_single_group_legend_stats_do_not_repeat_group_name(self):
        with patch('metroliza.charts.export_html_dashboard.plotstats_export_charts_enabled', return_value=False):
            spec = _build_plotly_chart_spec(
                {
                    'type': 'iqr',
                    'labels': ['A'],
                    'series': [[6.469, 6.495, 6.501, 6.687]],
                    'limits': {'lsl': 6.2, 'nominal': 6.5, 'usl': 6.8},
                },
                title='IQR stats',
            )

        trace_names = {trace['name'] for trace in spec['data']}
        self.assertIn('A (n=4)', trace_names)
        self.assertIn('Min=6.469', trace_names)
        self.assertIn('Mean=6.5380', trace_names)
        self.assertIn('Max=6.687', trace_names)
        self.assertIn('Nominal=6.5', trace_names)
        self.assertNotIn('A Min=6.469', trace_names)
        self.assertNotIn('shapes', spec['layout'])
        self.assertNotIn('annotations', spec['layout'])
        self.assertEqual(spec['layout']['xaxis']['range'], [0.5, 1.5])
        self.assertEqual(spec['layout']['xaxis']['tickvals'], [1])
        self.assertEqual(spec['layout']['xaxis']['ticktext'], ['A'])
        self.assertEqual(spec['data'][0]['x'], [1, 1, 1, 1])

        stat_trace = _trace_by_name(spec, 'Mean=6.5380')
        self.assertEqual(stat_trace['x'], [0.5, 1.5])
        self.assertEqual(stat_trace.get('visible'), 'legendonly')
        nominal_trace = _trace_by_name(spec, 'Nominal=6.5')
        self.assertEqual(nominal_trace['x'], [0.5, 1.5])
        self.assertNotEqual(nominal_trace.get('visible'), 'legendonly')

    def test_summary_iqr_nested_limits_create_full_width_shapes_and_safe_legend_traces(self):
        with patch('metroliza.charts.export_html_dashboard.plotstats_export_charts_enabled', return_value=False):
            spec = _build_plotly_chart_spec(
                {
                    'type': 'iqr',
                    'labels': ['A (n=16)', 'B (n=12)'],
                    'series': [[6.469, 6.495, 6.501], [6.6, 6.7, 6.8]],
                    'limits': {'lsl': 6.2, 'nominal': 6.5, 'usl': 6.9},
                },
                title='IQR limits',
            )

        self.assertEqual(spec['data'][0]['name'], 'A (n=16)')
        trace_names = {trace['name'] for trace in spec['data']}
        self.assertIn('(A) Min=6.469', trace_names)
        self.assertIn('LSL=6.2', trace_names)
        self.assertNotIn('shapes', spec['layout'])
        lsl_trace = next(trace for trace in spec['data'] if trace['name'] == 'LSL=6.2')
        self.assertEqual(lsl_trace['x'], [0.5, 2.5])
        self.assertEqual(lsl_trace['y'], [6.2, 6.2])
        self.assertTrue(lsl_trace.get('showlegend'))
        self.assertNotEqual(lsl_trace.get('visible'), 'legendonly')
        self.assertTrue(
            all(
                trace.get('x') == [0.5, 2.5]
                for trace in spec['data']
                if trace.get('visible') == 'legendonly'
            )
        )

    def test_summary_histogram_plotly_spec_uses_data_bins_and_x_view_axis_range(self):
        values = [0.0, 2.0, 4.0, 6.0, 8.0, 10.0]
        with patch('metroliza.charts.export_html_dashboard.plotstats_export_charts_enabled', return_value=False):
            spec = _build_plotly_chart_spec(
                {
                    'type': 'histogram',
                    'values': values,
                    'bin_count': 5,
                    'x_view': {'min': -5.0, 'max': 15.0},
                    'visual_metadata': {
                        'modeled_overlays': {
                            'rows': [
                                {
                                    'kind': 'curve',
                                    'label': 'Selected model curve',
                                    'x': [0.0, 5.0, 10.0],
                                    'y': [4.0, 8.0, 4.0],
                                    'plotly_y': [0.10, 0.20, 0.10],
                                },
                                {
                                    'kind': 'curve',
                                    'label': 'KDE reference',
                                    'x': [0.0, 5.0, 10.0],
                                    'y': [3.0, 6.0, 3.0],
                                    'plotly_y': [0.075, 0.15, 0.075],
                                    'dash': [5, 4],
                                },
                                {
                                    'kind': 'curve',
                                    'label': 'Tail shading',
                                    'x': [5.0, 10.0],
                                    'y': [8.0, 4.0],
                                    'plotly_y': [0.20, 0.10],
                                    'fill_to_baseline': True,
                                },
                            ]
                        }
                    },
                },
                title='Summary Histogram',
            )

        bins = spec['data'][0]['xbins']
        expected_bin_count = resolve_histogram_bin_count(values)['bin_count']
        self.assertEqual(bins['start'], 0.0)
        self.assertEqual(bins['end'], 10.0)
        self.assertEqual(bins['size'], 10.0 / expected_bin_count)
        self.assertEqual(spec['layout']['xaxis']['range'], [-5.0, 15.0])
        self.assertEqual(spec['layout']['yaxis']['tickformat'], '.0%')
        self.assertEqual(spec['layout']['xaxis']['tickformat'], '.4~g')
        self.assertEqual(spec['layout']['xaxis']['tickfont']['size'], 10)
        self.assertEqual(spec['layout']['xaxis']['tickangle'], -30)
        self.assertTrue(spec['layout']['xaxis']['automargin'])
        self.assertGreaterEqual(spec['layout']['xaxis']['title']['standoff'], 20)
        self.assertGreaterEqual(spec['layout']['margin']['b'], 92)
        self.assertEqual(spec['layout']['yaxis']['range'], [0.0, 0.36])
        self.assertEqual(spec['data'][0]['histnorm'], 'probability')
        self.assertIn('Frequency=%{y:.2%}', spec['data'][0]['hovertemplate'])
        selected_curve = next(trace for trace in spec['data'] if trace.get('name') == 'Selected model curve')
        kde_curve = next(trace for trace in spec['data'] if trace.get('name') == 'KDE reference')
        tail_shading = next(trace for trace in spec['data'] if trace.get('name') == 'Tail shading')
        self.assertEqual(selected_curve['x'], [0.0, 5.0, 10.0])
        self.assertEqual(selected_curve['y'], [0.1, 0.2, 0.1])
        self.assertEqual(kde_curve['x'], [0.0, 5.0, 10.0])
        self.assertEqual(kde_curve['y'], [0.075, 0.15, 0.075])
        self.assertEqual(tail_shading['x'], [5.0, 10.0])
        self.assertEqual(tail_shading['y'], [0.2, 0.1])
        self.assertEqual(tail_shading['fill'], 'tozeroy')

    def test_summary_histogram_mean_legend_precision_is_capped_at_four_decimals(self):
        with patch('metroliza.charts.export_html_dashboard.plotstats_export_charts_enabled', return_value=False):
            spec = _build_plotly_chart_spec(
                {
                    'type': 'histogram',
                    'values': [1.2345, 1.2345, 1.2345],
                },
                title='Summary Histogram',
            )

        trace_names = {trace.get('name') for trace in spec['data']}
        self.assertIn('Mean=1.2345', trace_names)
        self.assertNotIn('Mean=1.23450', trace_names)

    def test_extract_dashboard_chart_details_uses_frequency_default_axis_label(self):
        details = extract_dashboard_chart_details(
            {
                'type': 'histogram',
                'values': [1.1, 1.2, 1.3],
            }
        )
        self.assertEqual(details['axis_labels']['y'], 'Frequency (%)')

    def test_dashboard_chart_payload_summary_preserves_scalar_zero_values(self):
        histogram = summarize_dashboard_chart_payload({'type': 'histogram', 'values': 0.0})
        self.assertEqual(histogram['sample_count'], 1)

        distribution = summarize_dashboard_chart_payload(
            {'type': 'distribution', 'labels': 'A', 'series': 0.0}
        )
        self.assertEqual(distribution['group_count'], 1)
        self.assertEqual(distribution['series_sizes'], [1])

        iqr = summarize_dashboard_chart_payload({'type': 'iqr', 'labels': ['A'], 'values': 0.0})
        self.assertEqual(iqr['group_count'], 1)
        self.assertEqual(iqr['series_sizes'], [1])

        scatter = summarize_dashboard_chart_payload(
            {
                'type': 'distribution',
                'render_mode': 'scatter',
                'x_values': 0.0,
                'y_values': 0.0,
            }
        )
        self.assertEqual(scatter['point_count'], 1)

        trend = summarize_dashboard_chart_payload(
            {'type': 'trend', 'x_values': 0.0, 'y_values': 0.0, 'labels': 'Zero'}
        )
        self.assertEqual(trend['point_count'], 1)
        self.assertEqual(trend['label_preview'], ['Zero'])

    def test_distribution_scatter_plotly_spec_preserves_precision_in_hover_and_ticks(self):
        with patch('metroliza.charts.export_html_dashboard.plotstats_export_charts_enabled', return_value=False):
            spec = _build_plotly_chart_spec(
                {
                    'type': 'distribution',
                    'render_mode': 'scatter',
                    'x_values': [0.0, 1.0],
                    'y_values': [10.1234, 10.4325],
                    'labels': ['S101', 'S105'],
                    'x_label': 'Sample number',
                    'y_label': 'Diameter / X',
                },
                title='Diameter / X',
            )

        self.assertEqual(spec['layout']['xaxis']['title']['text'], 'Sample number')
        self.assertEqual(spec['layout']['yaxis']['title']['text'], 'Diameter / X')
        self.assertEqual(spec['layout']['xaxis']['tickvals'], [0.0, 1.0])
        self.assertEqual(spec['layout']['xaxis']['ticktext'], ['S101', 'S105'])
        self.assertEqual(spec['layout']['yaxis']['tickformat'], '.4f')
        self.assertEqual(spec['data'][0]['ids'], ['S101', 'S105'])
        self.assertIn('Sample number=%{customdata}', spec['data'][0]['hovertemplate'])
        self.assertNotIn('%{x', spec['data'][0]['hovertemplate'])
        self.assertIn('%{y:.4f}', spec['data'][0]['hovertemplate'])

    def test_distribution_violin_plotly_spec_accepts_values_payload_for_stat_legend(self):
        with patch('metroliza.charts.export_html_dashboard.plotstats_export_charts_enabled', return_value=False):
            spec = _build_plotly_chart_spec(
                {
                    'type': 'distribution',
                    'render_mode': 'violin',
                    'labels': ['A'],
                    'values': [[6.469, 6.495, 6.501, 6.687]],
                    'limits': {'nominal': 6.5},
                },
                title='Violin values',
            )

        trace_names = {trace.get('name') for trace in spec['data']}
        self.assertIn('A (n=4)', trace_names)
        self.assertIn('Q1=6.489', trace_names)
        self.assertIn('Median=6.498', trace_names)
        self.assertIn('Mean=6.5380', trace_names)
        self.assertIn('Q3=6.548', trace_names)
        self.assertIn('Nominal=6.5', trace_names)

    def test_distribution_violin_plotly_spec_rounds_stat_legend_values_half_up(self):
        with patch('metroliza.charts.export_html_dashboard.plotstats_export_charts_enabled', return_value=False):
            spec = _build_plotly_chart_spec(
                {
                    'type': 'distribution',
                    'render_mode': 'violin',
                    'labels': ['A'],
                    'values': [[1.2345, 1.2345, 1.2345]],
                },
                title='Violin rounding',
            )

        trace_names = {trace.get('name') for trace in spec['data']}
        self.assertIn('Min=1.235', trace_names)
        self.assertIn('Mean=1.23450', trace_names)

    def test_iqr_plotly_spec_normalizes_raw_package_semantic_legend_items(self):
        raw_package_spec = {
            'data': [
                {'type': 'box', 'name': 'A', 'y': [6.469, 6.495, 6.501, 6.687]},
                {'type': 'scatter', 'mode': 'markers', 'name': 'Minimum', 'y': [6.469]},
                {'type': 'scatter', 'mode': 'markers', 'name': 'Mean', 'y': [6.538]},
                {'type': 'scatter', 'mode': 'markers', 'name': 'Maximum', 'y': [6.687]},
            ],
            'layout': {},
            'config': {'responsive': True},
        }
        with (
            patch('metroliza.charts.export_html_dashboard.plotstats_export_charts_enabled', return_value=True),
            patch(
                'metroliza.charts.export_html_dashboard.build_plotstats_dashboard_spec',
                return_value=raw_package_spec,
            ),
        ):
            spec = _build_plotly_chart_spec(
                {
                    'type': 'iqr',
                    'labels': ['A'],
                    'series': [[6.469, 6.495, 6.501, 6.687]],
                    'limits': {'nominal': 6.5},
                },
                title='IQR values',
            )

        visible_legend_names = {
            trace.get('name')
            for trace in spec['data']
            if trace.get('showlegend', True) is not False
        }
        self.assertIn('A (n=4)', visible_legend_names)
        self.assertIn('Min=6.469', visible_legend_names)
        self.assertIn('Mean=6.5380', visible_legend_names)
        self.assertIn('Max=6.687', visible_legend_names)
        self.assertTrue({'Minimum', 'Mean', 'Maximum'}.isdisjoint(visible_legend_names))

    def test_iqr_plotly_spec_accepts_scalar_series_values(self):
        with patch('metroliza.charts.export_html_dashboard.plotstats_export_charts_enabled', return_value=False):
            spec = _build_plotly_chart_spec(
                {
                    'type': 'iqr',
                    'labels': ['A', 'B', 'C'],
                    'series': [1, '2.0', 3.5],
                },
                title='Scalar IQR values',
            )

        trace_names = {trace.get('name') for trace in spec['data']}
        self.assertIn('A (n=1)', trace_names)
        self.assertIn('B (n=1)', trace_names)
        self.assertIn('C (n=1)', trace_names)

    def test_trend_plotly_spec_preserves_zero_scalar_points(self):
        with patch('metroliza.charts.export_html_dashboard.plotstats_export_charts_enabled', return_value=False):
            spec = _build_plotly_chart_spec(
                {
                    'type': 'trend',
                    'x_values': 0.0,
                    'y_values': 0.0,
                    'labels': 'Zero',
                },
                title='Zero trend',
            )

        point_trace = spec['data'][0]
        self.assertEqual(point_trace['x'], [0.0])
        self.assertEqual(point_trace['y'], [0.0])
        self.assertEqual(point_trace['ids'], ['Zero'])

    def test_distribution_scatter_plotly_spec_uses_trace_controlled_reference_lines(self):
        with patch('metroliza.charts.export_html_dashboard.plotstats_export_charts_enabled', return_value=False):
            spec = _build_plotly_chart_spec(
                {
                    'type': 'distribution',
                    'render_mode': 'scatter',
                    'x_values': [0.0, 1.5, 3.0],
                    'y_values': [10.1234, 10.4325, 10.5555],
                    'labels': ['S101', 'S105', 'S108'],
                    'limits': {'lsl': 10.1, 'nominal': 10.35, 'usl': 10.6},
                    'mean_line': {'value': 10.370466666666666},
                    'y_limits': {'min': 10.0, 'max': 10.7},
                    'x_label': 'Sample number',
                    'y_label': 'Diameter / X',
                },
                title='Scatter limits',
            )

        self.assertNotIn('shapes', spec['layout'])
        self.assertNotIn('annotations', spec['layout'])
        self.assertEqual(spec['layout']['yaxis']['tickformat'], '.4f')
        self.assertEqual(spec['layout']['yaxis']['range'], [10.0, 10.7])

        measurement_trace = spec['data'][0]
        self.assertEqual(measurement_trace['name'], 'Measurements')
        self.assertTrue(measurement_trace.get('showlegend'))
        self.assertEqual(measurement_trace['mode'], 'markers')
        self.assertNotIn('line', measurement_trace)
        self.assertEqual(measurement_trace['x'], [0.0, 1.5, 3.0])
        self.assertEqual(measurement_trace['y'], [10.1234, 10.4325, 10.5555])
        self.assertEqual(measurement_trace['ids'], ['S101', 'S105', 'S108'])
        self.assertEqual(measurement_trace['customdata'], ['S101', 'S105', 'S108'])
        self.assertIn('Sample number=%{customdata}', measurement_trace['hovertemplate'])
        self.assertIn('%{y:.4f}', measurement_trace['hovertemplate'])

        expected_references = {
            'LSL=10.1': 10.1,
            'Nominal=10.35': 10.35,
            'USL=10.6': 10.6,
            'Mean=10.37047': 10.370466666666666,
        }
        for name, y_value in expected_references.items():
            trace = _trace_by_name(spec, name)
            self.assertEqual(trace['type'], 'scatter')
            self.assertEqual(trace['mode'], 'lines')
            self.assertEqual(trace['x'], [0.0, 3.0])
            self.assertEqual(trace['y'], [y_value, y_value])
            self.assertTrue(trace.get('showlegend'))
            self.assertNotEqual(trace.get('visible'), 'legendonly')

    def test_distribution_scatter_plotly_spec_thins_dense_sample_labels(self):
        x_values = [float(index) for index in range(80)]
        labels = [f'S{index:03d}' for index in range(80)]
        with patch('metroliza.charts.export_html_dashboard.plotstats_export_charts_enabled', return_value=False):
            spec = _build_plotly_chart_spec(
                {
                    'type': 'distribution',
                    'render_mode': 'scatter',
                    'x_values': x_values,
                    'y_values': [10.0 + index * 0.01 for index in range(80)],
                    'labels': labels,
                    'x_label': 'Sample number',
                    'y_label': 'Diameter / X',
                },
                title='Dense labels',
            )

        tickvals = spec['layout']['xaxis']['tickvals']
        ticktext = spec['layout']['xaxis']['ticktext']
        self.assertLess(len(tickvals), len(x_values))
        self.assertEqual(tickvals[0], 0.0)
        self.assertEqual(ticktext[0], 'S000')
        self.assertEqual(tickvals[-1], 79.0)
        self.assertEqual(ticktext[-1], 'S079')

    def test_summary_histogram_plotly_spec_adds_trace_controlled_reference_lines(self):
        with patch('metroliza.charts.export_html_dashboard.plotstats_export_charts_enabled', return_value=False):
            spec = _build_plotly_chart_spec(
                {
                    'type': 'histogram',
                    'values': [9.99, 10.0, 10.1, 10.11],
                    'limits': {'lsl': 10.02, 'nominal': 10.04, 'usl': 10.06},
                },
                title='Histogram refs',
            )

        self.assertEqual(spec['layout']['yaxis']['tickformat'], '.0%')
        self.assertEqual(spec['layout']['yaxis']['range'], [0.0, 0.54])
        self.assertNotIn('shapes', spec['layout'])
        self.assertNotIn('annotations', spec['layout'])
        names = [trace.get('name') for trace in spec['data'] if trace.get('type') == 'scatter']
        reference_traces = [trace for trace in spec['data'] if trace.get('type') == 'scatter']
        self.assertTrue(any(str(name).startswith('LSL=') for name in names))
        self.assertTrue(any(str(name).startswith('USL=') for name in names))
        self.assertTrue(any(str(name).startswith('Nominal=') for name in names))
        self.assertTrue(any(str(name).startswith('Mean=') for name in names))
        self.assertTrue(any(str(name).startswith('Median=') for name in names))
        self.assertTrue(any(str(name).startswith('Q1=') for name in names))
        self.assertTrue(any(str(name).startswith('Q3=') for name in names))
        visible_default_prefixes = ('LSL=', 'Nominal=', 'USL=', 'Mean=')
        self.assertTrue(
            all(
                trace.get('visible') != 'legendonly'
                for trace in reference_traces
                if str(trace.get('name') or '').startswith(visible_default_prefixes)
            )
        )
        self.assertTrue(
            all(
                trace.get('visible') == 'legendonly'
                for trace in reference_traces
                if not str(trace.get('name') or '').startswith(visible_default_prefixes)
            )
        )
        self.assertTrue(all(trace.get('y') == [0.0, 0.5] for trace in reference_traces))

    def test_summary_plotly_spec_uses_plotstats_artifact_when_enabled(self):
        package_spec = {
            'data': [{'type': 'bar', 'x': ['A'], 'y': [1]}],
            'layout': {'title': {'text': 'Package histogram'}},
            'config': {'responsive': True},
            'metadata': {'backend': 'plotstats'},
        }
        with (
            patch('metroliza.charts.export_html_dashboard.plotstats_export_charts_enabled', return_value=True),
            patch('metroliza.charts.export_html_dashboard.build_plotstats_dashboard_spec', return_value=package_spec) as artifact,
        ):
            spec = _build_plotly_chart_spec(
                {'type': 'histogram', 'values': [1.0, 2.0]},
                title='Summary Histogram',
            )

        self.assertEqual(spec, package_spec)
        artifact.assert_called_once()

    def test_group_analysis_histogram_uses_plotstats_artifact_when_enabled(self):
        package_spec = {
            'data': [{'type': 'bar', 'x': ['A'], 'y': [1]}],
            'layout': {'title': {'text': 'Package group histogram'}},
            'config': {'responsive': True},
            'metadata': {'backend': 'plotstats'},
        }
        with (
            patch('metroliza.charts.export_html_dashboard.plotstats_export_charts_enabled', return_value=True),
            patch('metroliza.charts.export_html_dashboard.build_plotstats_dashboard_spec', return_value=package_spec) as artifact,
        ):
            spec = _build_group_analysis_plotly_spec(
                'FEATURE_1',
                'histogram',
                {
                    'groups': [
                        {'group': 'A', 'values': [1.0, 2.0]},
                        {'group': 'B', 'values': [3.0, 4.0]},
                    ],
                    'spec_limits': {'lsl': 0.5, 'usl': 4.5},
                },
            )

        self.assertEqual(spec, package_spec)
        called_payload = artifact.call_args.args[0]
        self.assertEqual(called_payload['type'], 'histogram')
        self.assertEqual([group['group'] for group in called_payload['groups']], ['A', 'B'])

    def test_trend_plotly_spec_sorts_points_and_renders_subtle_trend(self):
        with patch('metroliza.charts.export_html_dashboard.plotstats_export_charts_enabled', return_value=False):
            spec = _build_plotly_chart_spec(
                {
                    'type': 'trend',
                    'x_values': [3, 1, 2],
                    'y_values': [30.125, 10.625, 20.375],
                    'labels': ['third', 'first', 'second'],
                    'limits': {'lsl': 12.125, 'nominal': 21.125, 'usl': 28.875},
                    'x_limits': {'min': 0.5, 'max': 3.5},
                    'y_limits': {'min': 10.0, 'max': 31.0},
                    'x_label': 'Sample number',
                    'y_label': 'Diameter / X',
                },
                title='Trend',
            )

        self.assertEqual(spec['layout']['hovermode'], 'x unified')
        self.assertEqual(spec['layout']['xaxis']['title']['text'], 'Sample number')
        self.assertEqual(spec['layout']['yaxis']['title']['text'], 'Diameter / X')
        self.assertEqual(spec['layout']['xaxis']['tickvals'], [1.0, 2.0, 3.0])
        self.assertEqual(spec['layout']['xaxis']['ticktext'], ['first', 'second', 'third'])
        self.assertEqual(spec['layout']['xaxis']['range'], [0.5, 3.5])
        self.assertEqual(spec['layout']['yaxis']['range'], [10.0, 31.0])
        self.assertEqual(spec['layout']['yaxis']['tickformat'], '.3f')
        self.assertNotIn('shapes', spec['layout'])
        self.assertNotIn('annotations', spec['layout'])

        self.assertEqual(spec['data'][0]['x'], [1.0, 2.0, 3.0])
        self.assertEqual(spec['data'][0]['y'], [10.625, 20.375, 30.125])
        self.assertEqual(spec['data'][0]['ids'], ['first', 'second', 'third'])
        self.assertEqual(spec['data'][0]['customdata'], ['first', 'second', 'third'])
        self.assertEqual(spec['data'][0]['name'], 'Measurements')
        self.assertTrue(spec['data'][0].get('showlegend'))
        self.assertEqual(spec['data'][0]['mode'], 'markers')
        self.assertIn('Sample number=%{customdata}', spec['data'][0]['hovertemplate'])
        self.assertNotIn('%{x', spec['data'][0]['hovertemplate'])
        self.assertIn('%{y:.3f}', spec['data'][0]['hovertemplate'])
        self.assertNotIn('line', spec['data'][0])

        trend_trace = _trace_by_name(spec, 'Trend')
        self.assertEqual(trend_trace['mode'], 'lines')
        self.assertEqual(trend_trace['line']['dash'], 'dash')
        self.assertLessEqual(trend_trace['line']['width'], 1.1)
        self.assertLessEqual(trend_trace['opacity'], 0.35)

        expected_references = {
            'LSL=12.125': 12.125,
            'Nominal=21.125': 21.125,
            'USL=28.875': 28.875,
            'Mean=20.3750': 20.375,
        }
        for name, y_value in expected_references.items():
            trace = _trace_by_name(spec, name)
            self.assertEqual(trace['type'], 'scatter')
            self.assertEqual(trace['mode'], 'lines')
            self.assertEqual(trace['x'], [0.5, 3.5])
            self.assertEqual(trace['y'], [y_value, y_value])
            self.assertTrue(trace.get('showlegend'))
            self.assertNotEqual(trace.get('visible'), 'legendonly')

    def test_export_dashboard_css_uses_viewport_safe_lightbox_overlay_rules(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            html_text = _write_minimal_export_dashboard(tmpdir)

        css = _extract_style_block(html_text)
        self.assertIn(".lightbox {", css)
        self.assertIn("position: fixed;", css)
        self.assertIn("inset: 0;", css)
        self.assertIn("max-width: 100vw;", css)
        self.assertIn("max-height: 100vh;", css)
        self.assertIn("width: 100vw;", css)
        self.assertIn("height: 100vh;", css)
        self.assertIn(".lightbox::backdrop", css)
        self.assertIn("background: var(--overlay-bg);", css)
        self.assertIn(".lightbox-shell {", css)
        self.assertIn("width: min(1600px, calc(100vw - 24px));", css)
        self.assertIn("height: min(96vh, calc(100vh - 24px));", css)

    def test_export_dashboard_css_constrains_tables_and_text_overflow(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            html_text = _write_minimal_export_dashboard(tmpdir)

        css = _extract_style_block(html_text)
        self.assertIn(".table-shell {", css)
        self.assertIn("overflow-x: auto;", css)
        self.assertIn("overflow-wrap: anywhere;", css)
        self.assertIn("word-break: break-word;", css)
        self.assertIn("text-overflow: ellipsis", css)
        self.assertIn(".detail-table td,", css)

    def test_export_dashboard_css_constrains_inline_plotly_point_controls(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            html_text = _write_minimal_export_dashboard(tmpdir)

        css = _extract_style_block(html_text)
        self.assertIn(".plotly-point-controls {", css)
        plotly_point_controls_match = re.search(
            r"\.plotly-point-controls\s*\{([\s\S]*?)\n\s*\}",
            css,
            re.S,
        )
        assert plotly_point_controls_match is not None
        plotly_point_controls_rules = plotly_point_controls_match.group(1)
        self.assertIn("display: grid;", css)
        self.assertIn("padding: 10px;", css)
        self.assertNotIn("position", plotly_point_controls_rules)
        self.assertIn(".plotly-point-controls label", css)
        self.assertIn(".plotly-point-controls input[type=\"search\"]", css)
        self.assertIn("@media (max-width: 780px)", css)
        self.assertIn("grid-template-columns: 1fr 1fr;", css)

    def test_export_dashboard_header_has_snapshot_times_without_duplicate_metric(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            html_text = _write_minimal_export_dashboard(tmpdir)

        self.assertIn('class="dashboard-meta"', html_text)
        self.assertIn("Generated at", html_text)
        self.assertIn("Data through", html_text)
        self.assertIn("2026-06-13T10:04:00Z", html_text)
        self.assertIn('data-freshness="snapshot"', html_text)
        self.assertIn("Saved snapshot", html_text)
        self.assertNotIn('<div class="metric-label">Generated</div>', html_text)
        self.assertIn('class="skip-link" href="#dashboard-content"', html_text)
        self.assertIn('<main id="dashboard-content" tabindex="-1">', html_text)

    def test_export_dashboard_exposes_accessible_plotly_runtime_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            html_text = _write_minimal_export_dashboard(tmpdir)

        css = _extract_style_block(html_text)
        self.assertIn("@media (prefers-reduced-motion: reduce)", css)
        self.assertIn("@media (forced-colors: active)", css)
        self.assertIn("@media print", css)
        self.assertIn('class="plotly-runtime-fallback" role="status"', html_text)
        self.assertIn("The interactive chart could not be loaded in this saved dashboard.", html_text)
        self.assertIn('class="lightbox-snapshot-guidance" hidden', html_text)
        self.assertIn("lightboxSnapshotGuidance.hidden = !snapshot?.naturalWidth;", html_text)
        self.assertIn("This image snapshot could not load.", html_text)
        self.assertIn('<a href="', html_text)
        self.assertNotIn('<button type="button" class="chart-image-trigger"', html_text)
        self.assertNotIn("Its image snapshot remains available below.", html_text)
        self.assertIn("const showPlotlyRuntimeFallback", html_text)
        self.assertIn("showPlotlyRuntimeFallback(container, 'render-error');", html_text)
        self.assertIn("showPlotlyRuntimeUnavailable();", html_text)
        self.assertNotIn("cdn.plot.ly", html_text)


if __name__ == '__main__':
    unittest.main()


def test_generated_sidecar_and_copy_keep_full_identity_after_bounding(tmp_path):
    from metroliza.exporting.output_publication import free_copy_path

    stems = ['x' * 244 + 'A', 'x' * 244 + 'B', '測' * 81 + 'ø', '測' * 81 + 'ß']
    sidecars, copies = [], []
    for stem in stems:
        target = tmp_path / (stem + '.xlsx')
        target.write_bytes(b'old workbook')
        sidecars.append(resolve_html_dashboard_path(target))
        copies.append(free_copy_path(target, dashboard=True))
    assert len({path.name.casefold() for path in sidecars}) == len(stems)
    assert len({path.name.casefold() for path in copies}) == len(stems)
    assert all(len(path.name.encode()) <= 180 for path in sidecars + copies)


@pytest.mark.parametrize('stem', ['report_dashboard', 'report_' + 'r' * 60], ids=['ordinary-name', 'longer-name'])
def test_real_staged_png_path_fits_ordinary_windows_parent_model(tmp_path, monkeypatch, stem):
    """Measure real writer paths, then model one Windows parent; no native claim."""
    from pathlib import PureWindowsPath
    from metroliza.exporting.output_publication import write_dashboard_safely

    written = []
    original = Path.write_bytes
    def observe(path, data):
        if path.suffix == '.png':
            written.append(path.relative_to(tmp_path))
        return original(path, data)
    monkeypatch.setattr(Path, 'write_bytes', observe)
    header = 'MEASUREMENT_' + 'L' * 240
    target = tmp_path / (stem + '.html')
    result = write_dashboard_safely(
        write_export_html_dashboard, output_path=target,
        assets_dir=resolve_html_dashboard_assets_dir(target),
        sections=[{'header': header, 'charts': [{
            'chart_type': 'histogram', 'title': header, 'image_buffer': b'synthetic PNG payload',
        }]}],
    )
    assert len(written) == 1
    relative = written[0]
    assert relative.parts[0].startswith('.metroliza-export-')
    modeled = str(PureWindowsPath('C:/Users/Example/Documents/Reports').joinpath(*relative.parts))
    counts = dict(png_bytes=len(relative.name.encode()), generation_bytes=len(relative.parent.name.encode()),
                  modeled_windows_utf16_units=len(modeled.encode('utf-16-le')) // 2)
    (tmp_path / 'path-model.json').write_text(json.dumps(counts), encoding='utf-8')
    assert counts['modeled_windows_utf16_units'] < 260, counts
    assert counts['png_bytes'] <= 64
    assert counts['generation_bytes'] <= 80
    assert header in html.unescape(target.read_text(encoding='utf-8'))
    assert (Path(result['html_dashboard_assets_path']) / relative.name).read_bytes() == b'synthetic PNG payload'


@pytest.mark.parametrize('value', ['x' * 100, '測' * 100], ids=['ascii', 'unicode'])
@pytest.mark.parametrize('suffix', ['.png', '.é'], ids=['ascii-suffix', 'unicode-suffix'])
def test_component_budget_keeps_digest_suffix_and_one_readable_byte(value, suffix):
    minimum = 26 + len(suffix.encode('utf-8'))
    with pytest.raises(ValueError, match='budget'):
        _bounded_dashboard_component(value, suffix=suffix, max_bytes=minimum - 1)
    name = _bounded_dashboard_component(value, suffix=suffix, max_bytes=minimum)
    assert len(name.encode('utf-8')) == minimum
    assert name.endswith(suffix)
