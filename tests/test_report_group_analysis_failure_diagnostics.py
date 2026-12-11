"""Verify skip context is serializable as soon as the diagnostic is constructed."""

import json

from metroliza.analytics import group_analysis_service
from metroliza.analytics.row_table import RowTable
from metroliza.exporting import report_group_analysis


def test_skip_diagnostic_context_is_scalar_at_construction(monkeypatch):
    nested = {'values': {1}}
    reason = {
        'code': 'synthetic_skip',
        'message': 'Synthetic skip',
        'diagnostics': {'reference_count': 1, 'ratio': 1.25, 'nested': nested},
    }
    monkeypatch.setattr(
        group_analysis_service, 'build_group_analysis_payload', lambda *args, **kwargs: {'skip_reason': reason},
    )
    prepared = report_group_analysis.ReportGroupAnalysisInput(
        measurements=RowTable(rows=(), columns=()), requested_scope='auto', analysis_level='light',
        default_group_label='Population points', duplicate_assignment_keys=None,
        has_unmatched_assignments=False, has_missing_reference=False,
    )

    diagnostic = report_group_analysis.run_report_group_analysis(prepared).skip

    context = dict(diagnostic.context)
    assert context == {'reference_count': 1, 'ratio': '1.25', 'nested': str(nested)}
    assert json.loads(json.dumps(context)) == context
