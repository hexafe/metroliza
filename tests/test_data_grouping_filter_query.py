import unittest
import re

from collections import namedtuple

import pandas as pd


from metroliza.ui.data_grouping import DataGrouping  # noqa: E402


_DataGroupingHarness = type(
    "_DataGroupingHarness",
    (),
    {
        name: value
        for name, value in vars(DataGrouping).items()
        if name not in {"__dict__", "__init__", "__weakref__", "__module__"}
    },
)


class TestDataGroupingFilterQuery(unittest.TestCase):
    def test_build_grouping_query_uses_default_without_filter(self):
        query = DataGrouping._build_grouping_query(None)
        self.assertIn('FROM vw_grouping_reports', query)
        self.assertIn('report_id AS REPORT_ID', query)

    def test_build_grouping_query_wraps_filter_query(self):
        filter_query = (
            'SELECT report_id AS REPORT_ID, reference AS REFERENCE, report_date AS DATE, '
            'sample_number AS SAMPLE_NUMBER, part_name AS PART_NAME, revision AS REVISION, '
            'template_variant AS TEMPLATE_VARIANT, has_nok AS HAS_NOK, nok_count AS NOK_COUNT, '
            'file_name AS FILENAME FROM vw_grouping_reports WHERE 1=1'
        )
        query = DataGrouping._build_grouping_query(filter_query)
        self.assertIn('FROM (', query)
        self.assertIn(filter_query, query)
        self.assertIn('"REPORT_ID" AS REPORT_ID', query)

    def test_initial_grouping_scope_uses_full_measurement_filter_state_when_needed(self):
        from metroliza.shared.filter_state import FilterState

        class _Parent:
            filter_state = FilterState(
                ax_values=('AX1',),
                header_values=('VAL1',),
                reference_values=('REF-1',),
                part_name_values=('Part A',),
                has_nok_only=True,
            )

            def get_filter_query(self):
                raise AssertionError('full export filter should not be read')

        dialog = _DataGroupingHarness()
        dialog.parent = lambda: _Parent()

        query = dialog._initial_grouping_filter_query()

        self.assertIn("reference IN ('REF-1')", query)
        self.assertIn("part_name IN ('Part A')", query)
        self.assertIn("ax IN ('AX1')", query)
        self.assertIn("header IN ('VAL1')", query)
        self.assertIn('has_nok = 1', query.lower())


class TestDataGroupingPartDisplayLabel(unittest.TestCase):
    def test_display_text_and_truthy_text_normalize_empty_values(self):
        self.assertEqual(DataGrouping._display_text(None), '')
        self.assertEqual(DataGrouping._display_text(pd.NA), '')
        self.assertEqual(DataGrouping._display_text('  value  '), 'value')
        self.assertFalse(DataGrouping._truthy_text('0'))
        self.assertFalse(DataGrouping._truthy_text('0.0'))
        self.assertFalse(DataGrouping._truthy_text('false'))
        self.assertTrue(DataGrouping._truthy_text('yes'))

    def test_part_display_label_accepts_namedtuple_row(self):
        dialog = _DataGroupingHarness()
        Row = namedtuple(
            'Row',
            [
                'SAMPLE_NUMBER',
                'DATE',
                'PART_NAME',
                'REVISION',
                'TEMPLATE_VARIANT',
                'STATUS_CODE',
                'NOK_COUNT',
                'OPERATOR_NAME',
                'FILENAME',
            ],
        )
        row = Row(
            SAMPLE_NUMBER=42,
            DATE='2024-01-15',
            PART_NAME='Front Plate',
            REVISION='B',
            TEMPLATE_VARIANT='Header Box',
            STATUS_CODE='nok',
            NOK_COUNT=3,
            OPERATOR_NAME='Jane Doe',
            FILENAME='part.csv',
        )

        label = dialog._part_display_label(row)

        self.assertEqual(
            label,
            'Sample: 42 | Date: 2024-01-15 | Part: Front Plate | Rev: B | Variant: Header Box | Status: NOK (3) | Op: Jane Doe | File: part.csv',
        )

    def test_part_display_label_handles_missing_values(self):
        dialog = _DataGroupingHarness()
        row = {'SAMPLE_NUMBER': 7, 'DATE': pd.NA, 'FILENAME': None}

        label = dialog._part_display_label(row)

        self.assertEqual(label, 'Sample: 7')

    def test_part_display_label_includes_supplier_when_present(self):
        dialog = _DataGroupingHarness()
        row = {'SAMPLE_NUMBER': 7, 'SUPPLIER': 'SUPPLIER'}

        label = dialog._part_display_label(row)

        self.assertEqual(label, 'Sample: 7 | Supplier: SUPPLIER')


class TestDataGroupingScopeFilterAliases(unittest.TestCase):
    def test_scope_filter_placeholder_uses_clear_aliases(self):
        placeholder = DataGrouping._scope_filter_placeholder()

        self.assertEqual(
            placeholder,
            'Filter rows (Enter), e.g. Status=NOK AND Part=Body*',
        )
        self.assertIn('Status=NOK', placeholder)
        self.assertIn('Part=Body*', placeholder)

    def test_scope_filter_aliases_include_present_columns(self):
        aliases = DataGrouping._scope_filter_field_aliases(
            ['REFERENCE', 'SAMPLE_NUMBER', 'DATE', 'PART_NAME', 'STATUS_CODE', 'Supplier', 'REVISION']
        )

        self.assertEqual(aliases['Sample'], 'SAMPLE_NUMBER')
        self.assertEqual(aliases['Date'], 'DATE')
        self.assertEqual(aliases['Part'], 'PART_NAME')
        self.assertEqual(aliases['Status'], 'STATUS_CODE')
        self.assertEqual(aliases['Supplier'], 'Supplier')
        self.assertEqual(aliases['Rev'], 'REVISION')
        self.assertEqual(aliases['Revision'], 'REVISION')
        self.assertEqual(aliases['Reference'], 'REFERENCE')

    def test_scope_filter_aliases_prefer_display_columns_when_available(self):
        display_columns = DataGrouping._scope_filter_field_aliases.__globals__[
            '_SCOPE_FILTER_DISPLAY_COLUMNS'
        ]

        aliases = DataGrouping._scope_filter_field_aliases(
            [display_columns['Part'], display_columns['Status'], 'PART_NAME', 'STATUS_CODE']
        )

        self.assertEqual(aliases['Part'], display_columns['Part'])
        self.assertEqual(aliases['Status'], display_columns['Status'])

    def test_scope_filter_aliases_are_rewritten_for_current_parser(self):
        from metroliza.shared.grouping_filter_core import apply_filter_specs

        frame = pd.DataFrame(
            {
                'SAMPLE_NUMBER': [42, 43],
                'PART_NAME': ['Body Panel', 'Cover Panel'],
            }
        )

        parsed = DataGrouping._parse_scope_filter_expression(
            'Sample=42 AND Part=Body Panel',
            frame.columns,
        )
        filtered = apply_filter_specs(frame, parsed.specs, match_mode=parsed.match_mode)

        self.assertEqual(filtered.index.tolist(), [0])

    def test_scope_filter_alias_normalization_preserves_connectors_and_unknown_fields(self):
        normalized = DataGrouping._normalize_scope_filter_aliases(
            ' Supplier IN (ACME, Partner*) OR Unknown=1 AND Date>=2026-05-01',
            {'Supplier': 'SUPPLIER_NAME', 'Date': 'REPORT_DATE'},
        )

        self.assertEqual(
            normalized,
            ' SUPPLIER_NAME IN (ACME, Partner*) OR Unknown=1 AND REPORT_DATE>=2026-05-01',
        )

    def test_scope_filter_aliases_support_membership_and_wildcards(self):
        from metroliza.shared.grouping_filter_core import apply_filter_specs

        frame = pd.DataFrame(
            {
                'SAMPLE_NUMBER': [42, 43, 44],
                'PART_NAME': ['Body Panel', 'Cover', 'Nut'],
            }
        )

        parsed = DataGrouping._parse_scope_filter_expression(
            'Part IN (Body*, Cover)',
            frame.columns,
        )
        filtered = apply_filter_specs(frame, parsed.specs, match_mode=parsed.match_mode)

        self.assertEqual(filtered.index.tolist(), [0, 1])

    def test_suggested_scope_group_name_uses_single_reference_and_header(self):
        from metroliza.shared.filter_state import FilterState

        class _Parent:
            filter_state = FilterState(reference_values=('REF1',), header_values=('VAL1',))

        dialog = _DataGroupingHarness()
        dialog.parent = lambda: _Parent()

        self.assertEqual(dialog._suggested_scope_group_name('REF1'), 'REF1-VAL1')

    def test_suggested_scope_group_name_falls_back_to_reference_for_multiple_headers(self):
        from metroliza.shared.filter_state import FilterState

        class _Parent:
            filter_state = FilterState(reference_values=('REF1',), header_values=('VAL1', 'VAL2'))

        dialog = _DataGroupingHarness()
        dialog.parent = lambda: _Parent()

        self.assertEqual(dialog._suggested_scope_group_name('REF1'), 'REF1')

    def test_scope_filter_supports_quoted_commas_in_membership_values(self):
        from metroliza.shared.grouping_filter_core import apply_filter_specs

        frame = pd.DataFrame(
            {
                'PART_NAME': ['Body, LH', 'Cover', 'Body RH'],
            }
        )

        parsed = DataGrouping._parse_scope_filter_expression(
            'Part IN ("Body, LH", Cover)',
            frame.columns,
        )
        filtered = apply_filter_specs(frame, parsed.specs, match_mode=parsed.match_mode)

        self.assertEqual(filtered.index.tolist(), [0, 1])

    def test_scope_filter_passes_aliases_to_supported_shared_parser(self):
        from collections import namedtuple
        from unittest.mock import patch

        Parsed = namedtuple('Parsed', ['specs', 'match_mode'])
        calls = {}

        def fake_parse_filter_expression(expression, columns, *, aliases=None):
            calls['expression'] = expression
            calls['columns'] = tuple(columns)
            calls['aliases'] = aliases
            return Parsed(specs=(), match_mode='and')

        with patch.dict(
            DataGrouping._parse_scope_filter_expression.__globals__,
            {'parse_filter_expression': fake_parse_filter_expression},
        ):
            DataGrouping._parse_scope_filter_expression('Part=body*', ['PART_NAME'])

        self.assertEqual(calls['expression'], 'Part=body*')
        self.assertEqual(calls['columns'], ('PART_NAME',))
        self.assertEqual(calls['aliases'], {'Part': 'PART_NAME'})


class TestDataGroupingColorAssignments(unittest.TestCase):
    def _dialog_with_df(self, df):
        dialog = _DataGroupingHarness()
        dialog.default_group = 'POPULATION'
        dialog.default_group_color = '#FFFFFF'
        dialog.group_color_column = 'GROUP_COLOR'
        dialog.group_palette = ['#FDE2E4', '#E2ECE9']
        dialog.df = df.copy()
        return dialog

    def test_default_group_uses_theme_base_color(self):
        dialog = self._dialog_with_df(pd.DataFrame({'GROUP': ['POPULATION'], 'GROUP_COLOR': [None]}))
        dialog.default_group_color = '#111111'
        dialog._ensure_group_color_integrity()
        self.assertEqual(dialog.df['GROUP_COLOR'].iloc[0], '#111111')

    def test_default_group_non_theme_color_is_corrected(self):
        dialog = self._dialog_with_df(pd.DataFrame({'GROUP': ['POPULATION'], 'GROUP_COLOR': [None]}))
        dialog.default_group_color = '#222222'
        dialog._ensure_group_color_integrity()
        self.assertEqual(dialog.df['GROUP_COLOR'].iloc[0], '#222222')

    def test_default_group_overrides_non_theme_color(self):
        dialog = self._dialog_with_df(pd.DataFrame({'GROUP': ['POPULATION'], 'GROUP_COLOR': ['#CCCCCC']}))
        dialog.default_group_color = '#333333'
        dialog._ensure_group_color_integrity()
        self.assertEqual(dialog.df['GROUP_COLOR'].iloc[0], '#333333')
    def test_new_groups_receive_distinct_colors(self):
        dialog = self._dialog_with_df(pd.DataFrame({'GROUP': ['POPULATION', 'A', 'B'], 'GROUP_COLOR': ['#FFFFFF', None, None]}))
        dialog._ensure_group_color_integrity()
        assigned = dialog.df.loc[dialog.df['GROUP'].isin(['A', 'B']), 'GROUP_COLOR'].tolist()
        self.assertEqual(len(set(assigned)), 2)

    def test_palette_exhaustion_generates_additional_color(self):
        dialog = self._dialog_with_df(pd.DataFrame({'GROUP': ['A', 'B', 'C'], 'GROUP_COLOR': [None, None, None]}))
        dialog._ensure_group_color_integrity()
        colors = dialog.df['GROUP_COLOR'].tolist()
        self.assertEqual(colors[0], '#FDE2E4')
        self.assertEqual(colors[1], '#E2ECE9')
        self.assertTrue(colors[2].startswith('#'))

    def test_deleted_group_color_can_be_reused(self):
        dialog = self._dialog_with_df(pd.DataFrame({'GROUP': ['A'], 'GROUP_COLOR': ['#FDE2E4']}))
        dialog.df = pd.DataFrame({'GROUP': ['B'], 'GROUP_COLOR': [None]})
        dialog._ensure_group_color_integrity()
        self.assertEqual(dialog.df['GROUP_COLOR'].iloc[0], '#FDE2E4')


class _ColorCaptureItem:
    def __init__(self):
        self.background = None
        self.foreground = None

    def setBackground(self, value):
        self.background = value

    def setForeground(self, value):
        self.foreground = value


class _PaletteHighlightColor:
    def __init__(self, value):
        self._value = value

    def isValid(self):
        return True

    def name(self):
        return self._value


class _PaletteHighlightRole:
    def __init__(self, value):
        self._value = value

    def color(self):
        return _PaletteHighlightColor(self._value)


class _ListPalette:
    def __init__(self, value):
        self._value = value

    def highlight(self):
        return _PaletteHighlightRole(self._value)


class _ThemeListWidget:
    def __init__(self, highlight='#0A0B0C'):
        self._highlight = highlight
        self.stylesheet = ''

    def palette(self):
        return _ListPalette(self._highlight)

    def setStyleSheet(self, value):
        self.stylesheet = value


class TestDataGroupingSelectionStyling(unittest.TestCase):
    def test_apply_item_color_only_sets_background_for_non_selected_theme_blending(self):
        dialog = _DataGroupingHarness()
        dialog.default_group_color = '#FFFFFF'
        item = _ColorCaptureItem()

        dialog._apply_item_color(item, '#AABBCC')

        self.assertIsNotNone(item.background)
        self.assertIsNotNone(item.foreground)

    def test_apply_list_theme_styles_sets_selection_rules_for_all_lists(self):
        dialog = _DataGroupingHarness()
        dialog.reference_list = _ThemeListWidget('#112233')
        dialog.part_list = _ThemeListWidget('#112233')
        dialog.groups_list = _ThemeListWidget('#112233')
        dialog.part_group_list = _ThemeListWidget('#112233')

        dialog._apply_list_theme_styles()

        for list_widget in (dialog.reference_list, dialog.part_list, dialog.groups_list, dialog.part_group_list):
            self.assertIn('QListWidget::item:selected', list_widget.stylesheet)
            self.assertIn('background-color: #3B6B9B', list_widget.stylesheet)
            self.assertNotRegex(
                list_widget.stylesheet,
                re.compile(r'QListWidget::item(?!:selected)[^{]*\{[^}]*background-color', re.IGNORECASE),
            )


class TestDataGroupingThemeColorResolution(unittest.TestCase):
    def test_resolve_default_group_color_prefers_base(self):
        resolved = DataGrouping._resolve_default_group_color_from_base('#0D0D0D')
        self.assertEqual(resolved, '#0D0D0D')

    def test_resolve_default_group_color_fallback_is_white(self):
        resolved = DataGrouping._resolve_default_group_color_from_base(None)
        self.assertEqual(resolved, '#FFFFFF')

    def test_dark_mode_detection(self):
        self.assertTrue(DataGrouping._is_dark_mode_base('#111111'))
        self.assertFalse(DataGrouping._is_dark_mode_base('#F2F2F2'))

    def test_clamp_group_color_preserves_light_theme_palette(self):
        source = '#FDE2E4'
        self.assertEqual(DataGrouping._clamp_group_color_for_theme(source, dark_mode=False), source)

    def test_clamp_group_color_adjusts_dark_theme_palette(self):
        source = '#FDE2E4'
        clamped = DataGrouping._clamp_group_color_for_theme(source, dark_mode=True)
        self.assertTrue(clamped.startswith('#'))
        self.assertNotEqual(clamped, source)


if __name__ == '__main__':
    unittest.main()


class _FakeListItem:
    def __init__(self, text='', user_role=None):
        self._text = text
        self._user_role = user_role
        self.hidden = False
        self.selected = False

    def text(self):
        return self._text

    def data(self, role):
        if isinstance(self._user_role, dict):
            return self._user_role.get(role)
        return self._user_role

    def setHidden(self, value):
        self.hidden = bool(value)

    def isHidden(self):
        return self.hidden

    def setSelected(self, value):
        self.selected = bool(value)


class _FakeListWidget:
    def __init__(self, items=None, current_index=0):
        self._items = items or []
        self._current_index = current_index

    def currentItem(self):
        if not self._items:
            return None
        return self._items[self._current_index]

    def count(self):
        return len(self._items)

    def item(self, row):
        return self._items[row]

    def selectedItems(self):
        return []

    def clearSelection(self):
        return None


class _FakeSignal:
    def __init__(self):
        self.callbacks = []

    def connect(self, callback):
        self.callbacks.append(callback)

    def emit(self, *args):
        for callback in list(self.callbacks):
            callback(*args)


class _FakeLineEdit:
    def __init__(self, text=''):
        self._text = text
        self.textChanged = _FakeSignal()
        self.returnPressed = _FakeSignal()

    def text(self):
        return self._text

    def setText(self, text):
        self._text = text
        self.textChanged.emit(text)


class _FakeSignalListWidget(_FakeListWidget):
    def __init__(self, name):
        super().__init__()
        self.name = name
        self.itemSelectionChanged = _FakeSignal()
        self.itemDoubleClicked = _FakeSignal()
        self.event_filters = []

    def installEventFilter(self, event_filter):
        self.event_filters.append(event_filter)

    def viewport(self):
        return self


class _FakeButton:
    def __init__(self):
        self.disabled = None
        self.clicked = _FakeSignal()

    def setDisabled(self, value):
        self.disabled = value

    def setEnabled(self, value):
        self.disabled = not bool(value)


class TestDataGroupingGroupLabels(unittest.TestCase):
    def test_group_display_label_indexes_non_default_groups(self):
        self.assertEqual(
            DataGrouping._group_display_label(
                'Group A',
                3,
                display_index=2,
                default_group='POPULATION',
            ),
            'Group A [2] (n=3)',
        )

    def test_group_display_label_keeps_default_group_unnumbered(self):
        self.assertEqual(
            DataGrouping._group_display_label(
                'POPULATION',
                3,
                display_index=1,
                default_group='POPULATION',
            ),
            'POPULATION (n=3)',
        )

    def test_selected_group_name_prefers_user_role(self):
        dialog = _DataGroupingHarness()
        dialog._group_display_to_name = {'Sales [1] (n=2)': 'Sales'}
        dialog.groups_list = _FakeListWidget([_FakeListItem(text='Sales [1] (n=2)', user_role='Sales')])

        self.assertEqual(dialog._selected_group_name(), 'Sales')

    def test_selected_group_name_falls_back_to_display_mapping(self):
        dialog = _DataGroupingHarness()
        dialog._group_display_to_name = {'Ops Team [1] (n=1)': 'Ops Team'}
        dialog.groups_list = _FakeListWidget([_FakeListItem(text='Ops Team [1] (n=1)', user_role=None)])

        self.assertEqual(dialog._selected_group_name(), 'Ops Team')

    def test_rename_group_uses_canonical_group_name(self):
        from unittest.mock import patch

        dialog = _DataGroupingHarness()
        dialog.default_group = 'POPULATION'
        dialog.group_color_column = 'GROUP_COLOR'
        dialog.df = pd.DataFrame(
            {
                'GROUP': ['Ops Team', 'POPULATION'],
                'GROUP_COLOR': ['#ABCDEF', '#FFFFFF'],
            }
        )
        dialog._group_display_to_name = {'Ops Team [1] (n=1)': 'Ops Team'}
        dialog.groups_list = _FakeListWidget([_FakeListItem(text='Ops Team [1] (n=1)', user_role='Ops Team')])
        dialog._selected_group_name = lambda: 'Ops Team'
        dialog.populate_list_widgets = lambda: None
        dialog.remove_from_group_button = _FakeButton()

        input_dialog_cls = DataGrouping.rename_group.__globals__['QInputDialog']
        with patch.object(input_dialog_cls, 'getText', return_value=('Operations', True), create=True):
            dialog.rename_group()

        self.assertIn('Operations', dialog.df['GROUP'].tolist())
        self.assertNotIn('Ops Team', dialog.df['GROUP'].tolist())

    def test_rename_group_allows_default_population_group(self):
        from unittest.mock import patch

        dialog = _DataGroupingHarness()
        dialog.default_group = 'POPULATION'
        dialog.group_color_column = 'GROUP_COLOR'
        dialog.df = pd.DataFrame(
            {
                'GROUP': ['POPULATION', 'Ops Team'],
                'GROUP_COLOR': ['#FFFFFF', '#ABCDEF'],
            }
        )
        dialog._selected_group_name = lambda: 'POPULATION'
        dialog.populate_list_widgets = lambda: None
        dialog.remove_from_group_button = _FakeButton()

        input_dialog_cls = DataGrouping.rename_group.__globals__['QInputDialog']
        with patch.object(input_dialog_cls, 'getText', return_value=('All Samples', True), create=True) as mocked_get_text:
            dialog.rename_group()

        mocked_get_text.assert_called_once()
        self.assertIn('All Samples', dialog.df['GROUP'].tolist())
        self.assertNotIn('POPULATION', dialog.df['GROUP'].tolist())
        self.assertEqual(dialog.default_group, 'All Samples')

    def test_delete_group_ignores_default_population_group(self):
        from unittest.mock import patch

        dialog = _DataGroupingHarness()
        dialog.default_group = 'POPULATION'
        dialog.default_group_color = '#FFFFFF'
        dialog.group_color_column = 'GROUP_COLOR'
        dialog.df = pd.DataFrame(
            {
                'GROUP': ['POPULATION', 'Ops Team'],
                'GROUP_COLOR': ['#FFFFFF', '#ABCDEF'],
            }
        )
        dialog._selected_group_name = lambda: 'POPULATION'
        dialog.populate_list_widgets = lambda: None
        dialog.remove_from_group_button = _FakeButton()

        message_box_cls = DataGrouping.delete_group.__globals__['QMessageBox']
        with patch.object(message_box_cls, '__init__', return_value=None, create=True), \
             patch.object(message_box_cls, 'setStandardButtons', return_value=None, create=True), \
             patch.object(message_box_cls, 'exec', return_value=1, create=True) as mocked_exec:
            dialog.delete_group()

        mocked_exec.assert_not_called()
        self.assertEqual(dialog.df['GROUP'].tolist(), ['POPULATION', 'Ops Team'])

    def test_delete_group_reassigns_non_default_group_to_population(self):
        from unittest.mock import patch

        dialog = _DataGroupingHarness()
        dialog.default_group = 'POPULATION'
        dialog.default_group_color = '#FFFFFF'
        dialog.group_color_column = 'GROUP_COLOR'
        dialog.df = pd.DataFrame(
            {
                'GROUP': ['Ops Team', 'Ops Team', 'POPULATION'],
                'GROUP_COLOR': ['#ABCDEF', '#ABCDEF', '#FFFFFF'],
            }
        )
        dialog._selected_group_name = lambda: 'Ops Team'
        dialog.populate_list_widgets = lambda: None
        dialog.remove_from_group_button = _FakeButton()

        message_box_cls = DataGrouping.delete_group.__globals__['QMessageBox']
        with patch.object(message_box_cls, 'Icon', type('Icon', (), {'Question': object()}), create=True), \
             patch.object(message_box_cls, 'StandardButton', type('StandardButton', (), {'Yes': 1, 'No': 2}), create=True), \
             patch.object(message_box_cls, '__init__', return_value=None, create=True), \
             patch.object(message_box_cls, 'setText', create=True), \
             patch.object(message_box_cls, 'setTextFormat', create=True), \
             patch.object(message_box_cls, 'setDefaultButton', create=True), \
             patch.object(message_box_cls, 'setStandardButtons', return_value=None, create=True), \
             patch.object(message_box_cls, 'exec', return_value=1, create=True):
            dialog.delete_group()

        self.assertTrue((dialog.df['GROUP'] == 'POPULATION').all())

    def test_delete_group_allows_legacy_empty_group_name(self):
        from unittest.mock import patch

        dialog = _DataGroupingHarness()
        dialog.default_group = 'POPULATION'
        dialog.default_group_color = '#FFFFFF'
        dialog.group_color_column = 'GROUP_COLOR'
        dialog.df = pd.DataFrame(
            {
                'GROUP': ['', '', 'POPULATION'],
                'GROUP_COLOR': ['#ABCDEF', '#ABCDEF', '#FFFFFF'],
            }
        )
        dialog._selected_group_name = lambda: ''
        dialog.populate_list_widgets = lambda: None
        dialog.remove_from_group_button = _FakeButton()

        message_box_cls = DataGrouping.delete_group.__globals__['QMessageBox']
        with patch.object(message_box_cls, 'Icon', type('Icon', (), {'Question': object()}), create=True), \
             patch.object(message_box_cls, 'StandardButton', type('StandardButton', (), {'Yes': 1, 'No': 2}), create=True), \
             patch.object(message_box_cls, '__init__', return_value=None, create=True), \
             patch.object(message_box_cls, 'setText', create=True), \
             patch.object(message_box_cls, 'setTextFormat', create=True), \
             patch.object(message_box_cls, 'setDefaultButton', create=True), \
             patch.object(message_box_cls, 'setStandardButtons', return_value=None, create=True), \
             patch.object(message_box_cls, 'exec', return_value=1, create=True):
            dialog.delete_group()

        self.assertTrue((dialog.df['GROUP'] == 'POPULATION').all())

    def test_on_group_selection_changed_disables_delete_but_keeps_rename_for_default_group(self):
        dialog = _DataGroupingHarness()
        dialog.default_group = 'POPULATION'
        dialog.groups_list = _FakeListWidget([_FakeListItem(text='POPULATION (n=2)', user_role='POPULATION')])
        dialog.part_group_list = _FakeListWidget([_FakeListItem(text='P1')])
        dialog.rename_group_button = _FakeButton()
        dialog.delete_group_button = _FakeButton()
        dialog.remove_from_group_button = _FakeButton()
        dialog._selected_group_name = lambda: 'POPULATION'
        dialog._populate_part_group_list = lambda selected_group: None

        dialog.on_group_selection_changed()

        self.assertFalse(dialog.rename_group_button.disabled)
        self.assertTrue(dialog.delete_group_button.disabled)
        self.assertTrue(dialog.remove_from_group_button.disabled)

    def test_on_group_selection_changed_enables_rename_and_delete_for_non_default_group(self):
        dialog = _DataGroupingHarness()
        dialog.default_group = 'POPULATION'
        dialog.groups_list = _FakeListWidget([_FakeListItem(text='Ops Team [1] (n=1)', user_role='Ops Team')])
        dialog.part_group_list = _FakeListWidget([_FakeListItem(text='P1')])
        dialog.rename_group_button = _FakeButton()
        dialog.delete_group_button = _FakeButton()
        dialog.remove_from_group_button = _FakeButton()
        dialog._selected_group_name = lambda: 'Ops Team'
        dialog._populate_part_group_list = lambda selected_group: None

        dialog.on_group_selection_changed()

        self.assertFalse(dialog.rename_group_button.disabled)
        self.assertFalse(dialog.delete_group_button.disabled)
        self.assertFalse(dialog.remove_from_group_button.disabled)

    def test_group_search_matches_canonical_name(self):
        from metroliza.shared.list_selection_utils import ListSelectionUtils

        dialog = _DataGroupingHarness()
        dialog._list_selection_utils = ListSelectionUtils()
        dialog.groups_list = _FakeListWidget([_FakeListItem(text='Fancy Label [1] (n=4)', user_role='CanonicalGroup')])

        dialog.search_list_widgets(dialog.groups_list, 'canonical')

        self.assertFalse(dialog.groups_list.item(0).hidden)

    def test_group_search_ignores_display_counts_and_indexes(self):
        from metroliza.shared.list_selection_utils import ListSelectionUtils

        dialog = _DataGroupingHarness()
        dialog._list_selection_utils = ListSelectionUtils()
        dialog.groups_list = _FakeListWidget(
            [_FakeListItem(text='Ops Team [42] (n=99)', user_role='Ops Team')]
        )

        dialog.search_list_widgets(dialog.groups_list, '99')
        self.assertTrue(dialog.groups_list.item(0).hidden)

        dialog.search_list_widgets(dialog.groups_list, 'ops')
        self.assertFalse(dialog.groups_list.item(0).hidden)

    def test_part_search_matches_part_name_not_row_metadata_or_group_key(self):
        from metroliza.shared.list_selection_utils import ListSelectionUtils

        user_role = DataGrouping.search_list_widgets.__globals__['Qt'].ItemDataRole.UserRole
        search_role = DataGrouping.search_list_widgets.__globals__['_GROUPING_SEARCH_ROLE']
        dialog = _DataGroupingHarness()
        dialog._list_selection_utils = ListSelectionUtils()
        dialog.part_list = _FakeListWidget(
            [
                _FakeListItem(
                    text='Sample: 42 | Date: 2024-01-15 | Part: Front Plate | File: batch-42.csv',
                    user_role={user_role: 'group-key-42', search_role: 'Front Plate'},
                )
            ]
        )

        dialog.search_list_widgets(dialog.part_list, '42')
        self.assertTrue(dialog.part_list.item(0).hidden)

        dialog.search_list_widgets(dialog.part_list, 'front')
        self.assertFalse(dialog.part_list.item(0).hidden)

    def test_search_inputs_update_live_but_scope_filter_waits_for_enter(self):
        dialog = _DataGroupingHarness()
        calls = []

        dialog.reference_search_input = _FakeLineEdit()
        dialog.part_search_input = _FakeLineEdit()
        dialog.group_search_input = _FakeLineEdit()
        dialog.part_group_search_input = _FakeLineEdit()
        dialog.scope_filter_input = _FakeLineEdit()
        dialog.reference_list = _FakeSignalListWidget('reference')
        dialog.part_list = _FakeSignalListWidget('part')
        dialog.groups_list = _FakeSignalListWidget('groups')
        dialog.part_group_list = _FakeSignalListWidget('part_group')
        dialog.create_group_button = _FakeButton()
        dialog.rename_group_button = _FakeButton()
        dialog.remove_from_group_button = _FakeButton()
        dialog.delete_group_button = _FakeButton()
        dialog.use_grouping_button = _FakeButton()
        dialog.dont_use_grouping_button = _FakeButton()
        dialog._connect_shift_range_for_list = lambda _list_widget: None
        dialog.search_list_widgets = lambda list_widget, text: calls.append((list_widget.name, text))
        dialog._apply_scope_filter = lambda: calls.append(('scope', 'applied'))
        dialog.on_reference_selection_changed = lambda: None
        dialog.on_reference_item_double_clicked = lambda _item: None
        dialog.on_group_selection_changed = lambda: None
        dialog.on_group_item_double_clicked = lambda _item: None
        dialog.on_part_selection_changed = lambda: None
        dialog.on_part_item_double_clicked = lambda _item: None
        dialog.on_part_group_selection_changed = lambda: None
        dialog._refresh_selection_summary = lambda: None
        dialog.create_group = lambda: None
        dialog.rename_group = lambda: None
        dialog.remove_from_group = lambda: None
        dialog.delete_group = lambda: None
        dialog.use_grouping = lambda: None
        dialog.dont_use_grouping = lambda: None
        dialog._delete_selected_parts_from_part_list = lambda: None
        dialog._delete_selected_parts_from_group = lambda: None
        dialog.log_and_exit = lambda exc: (_ for _ in ()).throw(exc)

        DataGrouping.connect_signals(dialog)

        dialog.part_search_input.setText('Front')
        self.assertIn(('part', 'Front'), calls)

        dialog.scope_filter_input.setText('Part=Front')
        self.assertNotIn(('scope', 'applied'), calls)

        dialog.scope_filter_input.returnPressed.emit()
        self.assertIn(('scope', 'applied'), calls)

    def test_double_click_group_item_triggers_rename(self):
        from unittest.mock import Mock

        dialog = _DataGroupingHarness()
        dialog.rename_group = Mock()

        dialog.on_group_item_double_clicked(_FakeListItem(text='Any'))

        dialog.rename_group.assert_called_once_with()

    def test_double_click_ignores_none_item(self):
        from unittest.mock import Mock

        dialog = _DataGroupingHarness()
        dialog.rename_group = Mock()

        dialog.on_group_item_double_clicked(None)

        dialog.rename_group.assert_not_called()


class _PopulateListItem:
    def __init__(self, text=''):
        self._text = text
        self._user_role = None

    def setData(self, role, value):
        self._user_role = value

    def data(self, role):
        return self._user_role

    def text(self):
        return self._text


class _PopulateListWidget:
    def __init__(self):
        self._items = []
        self._current_index = -1

    def clear(self):
        self._items = []
        self._current_index = -1

    def addItems(self, values):
        for value in values:
            self._items.append(_PopulateListItem(str(value)))

    def addItem(self, item):
        self._items.append(item)

    def count(self):
        return len(self._items)

    def setCurrentRow(self, row):
        self._current_index = row

    def currentItem(self):
        if self._current_index < 0 or self._current_index >= len(self._items):
            return None
        return self._items[self._current_index]




class TestDataGroupingCreateGroupSelectionPriority(unittest.TestCase):
    def _base_dialog(self):
        dialog = _DataGroupingHarness()
        dialog.default_group = 'POPULATION'
        dialog.group_color_column = 'GROUP_COLOR'
        dialog.df = pd.DataFrame(
            {
                'REFERENCE': ['REF-1', 'REF-1', 'REF-2'],
                'GROUP_KEY': ['k1', 'k2', 'k3'],
                'GROUP': ['POPULATION', 'POPULATION', 'POPULATION'],
                'GROUP_COLOR': ['#FFFFFF', '#FFFFFF', '#FFFFFF'],
            }
        )
        dialog._selected_reference_name = lambda: 'REF-1'
        dialog._next_group_color = lambda: '#ABC123'
        dialog.populate_list_widgets = lambda: None
        dialog.remove_from_group_button = _FakeButton()
        dialog.part_group_list = _FakeListWidget([])
        return dialog

    def test_create_group_ignores_reference_only_selection(self):
        from unittest.mock import patch

        dialog = self._base_dialog()
        dialog.part_list = _FakeListWidget([])
        dialog.part_list.selectedItems = lambda: []
        dialog.part_group_list = _FakeListWidget([])

        input_dialog_cls = DataGrouping.create_group.__globals__['QInputDialog']
        with patch.object(input_dialog_cls, 'getText', return_value=('Ref Group', True), create=True) as mocked_get_text:
            dialog.create_group()

        mocked_get_text.assert_not_called()
        self.assertTrue((dialog.df['GROUP'] == 'POPULATION').all())

    def test_create_group_prefers_explicit_part_selection_over_reference(self):
        from unittest.mock import patch

        dialog = self._base_dialog()
        dialog.part_list = _FakeListWidget([_FakeListItem(user_role='k2')])
        dialog.part_list.selectedItems = lambda: [_FakeListItem(user_role='k2')]
        dialog.part_group_list = _FakeListWidget([])

        input_dialog_cls = DataGrouping.create_group.__globals__['QInputDialog']
        with patch.object(input_dialog_cls, 'getText', return_value=('Single Part Group', True), create=True):
            dialog.create_group()

        selected_part_group = dialog.df.loc[dialog.df['GROUP_KEY'] == 'k2', 'GROUP'].iloc[0]
        sibling_part_group = dialog.df.loc[dialog.df['GROUP_KEY'] == 'k1', 'GROUP'].iloc[0]
        self.assertEqual(selected_part_group, 'Single Part Group')
        self.assertEqual(sibling_part_group, 'POPULATION')

    def test_create_group_can_reassign_selected_group_member(self):
        from unittest.mock import patch

        dialog = self._base_dialog()
        dialog.df.loc[dialog.df['GROUP_KEY'] == 'k2', 'GROUP'] = 'Reviewed'
        dialog.df.loc[dialog.df['GROUP_KEY'] == 'k2', 'GROUP_COLOR'] = '#ABCDEF'
        dialog.part_list = _FakeListWidget([])
        dialog.part_list.selectedItems = lambda: []
        dialog.part_group_list = _FakeListWidget([_FakeListItem(user_role='k2')])
        dialog.part_group_list.selectedItems = lambda: [_FakeListItem(user_role='k2')]

        input_dialog_cls = DataGrouping.create_group.__globals__['QInputDialog']
        with patch.object(input_dialog_cls, 'getText', return_value=('Reassigned', True), create=True):
            dialog.create_group()

        self.assertEqual(
            dialog.df.loc[dialog.df['GROUP_KEY'] == 'k2', 'GROUP'].iloc[0],
            'Reassigned',
        )

    def test_create_group_restores_selected_reference_after_refresh(self):
        from unittest.mock import patch

        dialog = self._base_dialog()
        dialog.part_list = _FakeListWidget([_FakeListItem(user_role='k2')])
        dialog.part_list.selectedItems = lambda: [_FakeListItem(user_role='k2')]
        dialog.part_group_list = _FakeListWidget([])
        refresh_args = {}
        dialog.populate_list_widgets = lambda **kwargs: refresh_args.update(kwargs)

        input_dialog_cls = DataGrouping.create_group.__globals__['QInputDialog']
        with patch.object(input_dialog_cls, 'getText', return_value=('Single Part Group', True), create=True):
            dialog.create_group()

        self.assertEqual(refresh_args["preferred_group_name"], "Single Part Group")
        self.assertEqual(refresh_args["preferred_reference_name"], "REF-1")

    def test_create_group_ignores_blank_group_name(self):
        from unittest.mock import patch

        dialog = self._base_dialog()
        dialog.part_list = _FakeListWidget([_FakeListItem(user_role='k1')])
        dialog.part_list.selectedItems = lambda: [_FakeListItem(user_role='k1')]
        dialog.part_group_list = _FakeListWidget([])

        input_dialog_cls = DataGrouping.create_group.__globals__['QInputDialog']
        with patch.object(input_dialog_cls, 'getText', return_value=('   ', True), create=True):
            dialog.create_group()

        self.assertTrue((dialog.df['GROUP'] == 'POPULATION').all())

    def test_create_group_prefills_dialog_with_initial_group_name(self):
        from unittest.mock import patch

        dialog = self._base_dialog()
        dialog.part_list = _FakeListWidget([_FakeListItem(user_role='k1')])
        dialog.part_list.selectedItems = lambda: [_FakeListItem(user_role='k1')]
        dialog.part_group_list = _FakeListWidget([])
        dialog._selected_group_name = lambda: 'Reviewed'

        input_dialog_cls = DataGrouping.create_group.__globals__['QInputDialog']
        with patch.object(input_dialog_cls, 'getText', return_value=('REF-1', False), create=True) as mocked_get_text:
            dialog.create_group(initial_group_name='REF-1')

        self.assertEqual(mocked_get_text.call_args.kwargs.get('text'), 'REF-1')

    def test_create_group_prefills_dialog_with_selected_non_default_group(self):
        from unittest.mock import patch

        dialog = self._base_dialog()
        dialog.part_list = _FakeListWidget([_FakeListItem(user_role='k1')])
        dialog.part_list.selectedItems = lambda: [_FakeListItem(user_role='k1')]
        dialog.part_group_list = _FakeListWidget([])
        dialog._selected_group_name = lambda: 'Reviewed'

        input_dialog_cls = DataGrouping.create_group.__globals__['QInputDialog']
        with patch.object(input_dialog_cls, 'getText', return_value=('Reviewed', False), create=True) as mocked_get_text:
            dialog.create_group()

        self.assertEqual(mocked_get_text.call_args.kwargs.get('text'), 'Reviewed')

    def test_create_group_prefills_dialog_with_selected_group_when_qt_passes_checked_false(self):
        from unittest.mock import patch

        dialog = self._base_dialog()
        dialog.part_list = _FakeListWidget([_FakeListItem(user_role='k1')])
        dialog.part_list.selectedItems = lambda: [_FakeListItem(user_role='k1')]
        dialog.part_group_list = _FakeListWidget([])
        dialog._selected_group_name = lambda: 'Reviewed'

        input_dialog_cls = DataGrouping.create_group.__globals__['QInputDialog']
        with patch.object(input_dialog_cls, 'getText', return_value=('Reviewed', False), create=True) as mocked_get_text:
            dialog.create_group(False)

        self.assertEqual(mocked_get_text.call_args.kwargs.get('text'), 'Reviewed')

    def test_create_group_keeps_blank_prefill_for_selected_default_group(self):
        from unittest.mock import patch

        dialog = self._base_dialog()
        dialog.part_list = _FakeListWidget([_FakeListItem(user_role='k1')])
        dialog.part_list.selectedItems = lambda: [_FakeListItem(user_role='k1')]
        dialog.part_group_list = _FakeListWidget([])
        dialog._selected_group_name = lambda: 'POPULATION'

        input_dialog_cls = DataGrouping.create_group.__globals__['QInputDialog']
        with patch.object(input_dialog_cls, 'getText', return_value=('', False), create=True) as mocked_get_text:
            dialog.create_group()

        self.assertEqual(mocked_get_text.call_args.kwargs.get('text'), '')

    def test_create_group_keeps_blank_prefill_when_no_group_is_selected(self):
        from unittest.mock import patch

        dialog = self._base_dialog()
        dialog.part_list = _FakeListWidget([_FakeListItem(user_role='k1')])
        dialog.part_list.selectedItems = lambda: [_FakeListItem(user_role='k1')]
        dialog.part_group_list = _FakeListWidget([])
        dialog._selected_group_name = lambda: ''

        input_dialog_cls = DataGrouping.create_group.__globals__['QInputDialog']
        with patch.object(input_dialog_cls, 'getText', return_value=('', False), create=True) as mocked_get_text:
            dialog.create_group()

        self.assertEqual(mocked_get_text.call_args.kwargs.get('text'), '')


class TestDataGroupingReferenceDoubleClick(unittest.TestCase):
    def test_reference_double_click_opens_create_group_with_reference_name(self):
        dialog = _DataGroupingHarness()
        captured = {'initial_group_name': None}

        def _capture_create_group(initial_group_name=''):
            captured['initial_group_name'] = initial_group_name

        dialog.create_group = _capture_create_group
        dialog._selected_reference_name = lambda: 'REF-42'
        dialog.part_list = _FakeListWidget()
        dialog.part_list._items = [_FakeListItem(text='1', user_role='k1')]

        dialog.on_reference_item_double_clicked(_FakeListItem(text='REF-42'))

        self.assertEqual(captured['initial_group_name'], 'REF-42')


class TestDataGroupingPartDoubleClick(unittest.TestCase):
    def test_part_double_click_opens_create_group_flow(self):
        from unittest.mock import Mock

        dialog = _DataGroupingHarness()
        dialog.create_group = Mock()

        dialog.on_part_item_double_clicked(_FakeListItem(text='1', user_role='k1'))

        dialog.create_group.assert_called_once_with()

    def test_part_double_click_ignores_none_item(self):
        from unittest.mock import Mock

        dialog = _DataGroupingHarness()
        dialog.create_group = Mock()

        dialog.on_part_item_double_clicked(None)

        dialog.create_group.assert_not_called()


class TestDataGroupingSelectionRetention(unittest.TestCase):
    def test_apply_scope_filter_updates_applied_text_and_invalidates_filtered_cache(self):
        class _TextInput:
            def text(self):
                return ' Part=Body '

        dialog = _DataGroupingHarness()
        dialog.scope_filter_input = _TextInput()
        dialog._cached_filtered_grouping_dataframe = pd.DataFrame({'A': [1]})
        dialog._cached_grouping_row_index = pd.DataFrame({'B': [1]})
        dialog._cached_full_grouping_row_index = pd.DataFrame({'C': [1]})
        calls = []
        dialog.populate_list_widgets = lambda: calls.append('populate')

        dialog._apply_scope_filter()

        self.assertEqual(dialog._applied_scope_filter_text, 'Part=Body')
        self.assertIsNone(dialog._cached_filtered_grouping_dataframe)
        self.assertIsNone(dialog._cached_grouping_row_index)
        self.assertIsInstance(dialog._cached_full_grouping_row_index, pd.DataFrame)
        self.assertEqual(calls, ['populate'])

    def test_filtered_grouping_dataframe_without_expression_uses_full_frame_and_summary(self):
        class _Label:
            def __init__(self):
                self.value = ''

            def setText(self, value):
                self.value = value

        dialog = _DataGroupingHarness()
        dialog.df = pd.DataFrame({'REFERENCE': ['R1', 'R2']})
        dialog._applied_scope_filter_text = ''
        dialog._cached_filtered_grouping_dataframe = None
        dialog.scope_filter_summary_label = _Label()

        filtered = dialog._filtered_grouping_dataframe()

        self.assertIs(filtered, dialog.df)
        self.assertEqual(dialog.scope_filter_summary_label.value, 'Scope: all rows (2 rows)')

    def test_populate_list_widgets_prefers_existing_group_name(self):
        from unittest.mock import patch

        dialog = _DataGroupingHarness()
        dialog.default_group = 'POPULATION'
        dialog.default_group_color = '#FFFFFF'
        dialog.group_color_column = 'GROUP_COLOR'
        dialog.df = pd.DataFrame(
            {
                'REFERENCE': ['R1', 'R1', 'R2'],
                'GROUP': ['POPULATION', 'Ops Team', 'Ops Team'],
                'GROUP_KEY': ['k1', 'k2', 'k3'],
                'SAMPLE_NUMBER': [1, 2, 3],
                'DATE': ['2024-01-01', '2024-01-02', '2024-01-03'],
                'FILENAME': ['a.csv', 'b.csv', 'c.csv'],
                'GROUP_COLOR': ['#FFFFFF', '#ABCDEF', '#ABCDEF'],
            }
        )
        dialog._group_display_to_name = {}
        dialog.reference_list = _PopulateListWidget()
        dialog.part_list = _PopulateListWidget()
        dialog.all_parts_list = _PopulateListWidget()
        dialog.groups_list = _PopulateListWidget()
        dialog.part_group_list = _PopulateListWidget()
        dialog._ensure_group_color_integrity = lambda: None
        dialog._apply_item_color = lambda item, color: None
        dialog._populate_part_list = lambda selected_reference: None

        captured_group = {'value': None}
        dialog._populate_part_group_list = lambda selected_group: captured_group.update(value=selected_group)

        with patch.dict(DataGrouping.populate_list_widgets.__globals__, {'QListWidgetItem': _PopulateListItem}):
            dialog.populate_list_widgets(preferred_group_name='Ops Team')

        self.assertEqual(dialog._selected_group_name(), 'Ops Team')
        self.assertEqual(captured_group['value'], 'Ops Team')

    def test_populate_list_widgets_uses_counted_reference_labels_with_canonical_selection(self):
        from unittest.mock import patch

        dialog = _DataGroupingHarness()
        dialog.default_group = 'POPULATION'
        dialog.default_group_color = '#FFFFFF'
        dialog.group_color_column = 'GROUP_COLOR'
        dialog.df = pd.DataFrame(
            {
                'REFERENCE': ['REF-1', 'REF-1', 'REF-2'],
                'GROUP': ['POPULATION', 'POPULATION', 'POPULATION'],
                'GROUP_KEY': ['k1', 'k2', 'k3'],
                'SAMPLE_NUMBER': [1, 2, 3],
                'DATE': ['2024-01-01', '2024-01-02', '2024-01-03'],
                'FILENAME': ['a.csv', 'b.csv', 'c.csv'],
                'GROUP_COLOR': ['#FFFFFF', '#FFFFFF', '#FFFFFF'],
            }
        )
        dialog._group_display_to_name = {}
        dialog._reference_display_to_name = {}
        dialog.reference_list = _PopulateListWidget()
        dialog.part_list = _PopulateListWidget()
        dialog.all_parts_list = _PopulateListWidget()
        dialog.groups_list = _PopulateListWidget()
        dialog.part_group_list = _PopulateListWidget()
        dialog._ensure_group_color_integrity = lambda: None
        dialog._apply_item_color = lambda item, color: None
        dialog._apply_list_theme_styles = lambda: None
        dialog._refresh_selection_summary = lambda: None
        captured_reference = {'value': None}
        dialog._populate_part_list = lambda selected_reference: captured_reference.update(value=selected_reference)
        dialog._populate_part_group_list = lambda selected_group: None

        with patch.dict(DataGrouping.populate_list_widgets.__globals__, {'QListWidgetItem': _PopulateListItem}):
            dialog.populate_list_widgets(preferred_reference_name='REF-1')

        self.assertEqual(dialog.reference_list._items[0].text(), 'REF-1 (n=2)')
        self.assertEqual(dialog._selected_reference_name(), 'REF-1')
        self.assertEqual(captured_reference['value'], 'REF-1')

    def test_populate_list_widgets_applies_shared_scope_filter_expression(self):
        from unittest.mock import patch

        class _TextInput:
            def text(self):
                return 'Date>=2026-05-01 AND Sample=2 AND Part=Body'

        class _Label:
            def __init__(self):
                self.value = ''

            def setText(self, value):
                self.value = value

        dialog = _DataGroupingHarness()
        dialog.default_group = 'POPULATION'
        dialog.default_group_color = '#FFFFFF'
        dialog.group_color_column = 'GROUP_COLOR'
        dialog.df = pd.DataFrame(
            {
                'REFERENCE': ['REF-1', 'REF-1', 'REF-2'],
                'GROUP': ['POPULATION', 'POPULATION', 'Reviewed'],
                'GROUP_KEY': ['k1', 'k2', 'k3'],
                'SAMPLE_NUMBER': [1, 2, 3],
                'DATE': ['2026-04-30', '2026-05-02', '2026-05-03'],
                'PART_NAME': ['Cover', 'Body', 'Body'],
                'FILENAME': ['a.csv', 'b.csv', 'c.csv'],
                'GROUP_COLOR': ['#FFFFFF', '#FFFFFF', '#ABCDEF'],
            }
        )
        dialog._group_display_to_name = {}
        dialog._reference_display_to_name = {}
        dialog.reference_list = _PopulateListWidget()
        dialog.part_list = _PopulateListWidget()
        dialog.all_parts_list = _PopulateListWidget()
        dialog.groups_list = _PopulateListWidget()
        dialog.part_group_list = _PopulateListWidget()
        dialog.scope_filter_input = _TextInput()
        dialog._applied_scope_filter_text = dialog.scope_filter_input.text()
        dialog._cached_filtered_grouping_dataframe = None
        dialog._cached_grouping_row_index = None
        dialog.scope_filter_summary_label = _Label()
        dialog._ensure_group_color_integrity = lambda: None
        dialog._apply_item_color = lambda item, color: None
        dialog._apply_list_theme_styles = lambda: None
        dialog._refresh_selection_summary = lambda: None

        with patch.dict(DataGrouping.populate_list_widgets.__globals__, {'QListWidgetItem': _PopulateListItem}):
            dialog.populate_list_widgets()

        self.assertEqual([item.text() for item in dialog.reference_list._items], ['REF-1 (n=1)'])
        self.assertEqual(
            [(item.data(0), item.text()) for item in dialog.groups_list._items],
            [('POPULATION', 'POPULATION (n=2)'), ('Reviewed', 'Reviewed [1] (n=1)')],
        )
        self.assertEqual(dialog.scope_filter_summary_label.value, 'Scope: 1 of 3 rows')

    def test_scope_filter_status_alias_uses_parts_list_display_status(self):
        class _Label:
            def __init__(self):
                self.value = ''

            def setText(self, value):
                self.value = value

        dialog = _DataGroupingHarness()
        dialog.df = pd.DataFrame(
            {
                'REFERENCE': ['REF-1', 'REF-2', 'REF-3'],
                'GROUP_KEY': ['k1', 'k2', 'k3'],
                'HAS_NOK': [0, 1, None],
                'NOK_COUNT': [0, 3, 2],
            }
        )
        dialog._applied_scope_filter_text = 'Status=NOK'
        dialog._cached_filtered_grouping_dataframe = None
        dialog.scope_filter_summary_label = _Label()

        filtered = dialog._filtered_grouping_dataframe()

        self.assertEqual(filtered['GROUP_KEY'].tolist(), ['k2', 'k3'])
        self.assertEqual(dialog._status_display_text(dialog.df.iloc[1]), 'NOK (3)')
        self.assertEqual(dialog.scope_filter_summary_label.value, 'Scope: 2 of 3 rows')

    def test_scope_filter_accepts_parts_display_field_aliases(self):
        dialog = _DataGroupingHarness()
        frame = pd.DataFrame(
            {
                'SAMPLE_NUMBER': [42, 43],
                'DATE': ['2026-05-01', '2026-05-02'],
                'PART_NAME': ['Body Panel', 'Cover'],
                'SUPPLIER_NAME': ['ACME', 'Other'],
                'REVISION': ['A', 'B'],
                'TEMPLATE_VARIANT': ['Header Box', 'Compact'],
                'OPERATOR_NAME': ['Jane', 'John'],
                'FILENAME': ['body.csv', 'cover.csv'],
                'ROW_COUNT': [4, 1],
                'HAS_NOK': [1, 0],
                'NOK_COUNT': [2, 0],
            }
        )
        filter_frame = dialog._scope_filter_dataframe(frame)
        parsed = dialog._parse_scope_filter_expression(
            'Sample=42 AND Supplier=ACME AND Rev=A AND Variant=Header* '
            'AND Status=NOK AND Op=Jane AND File=body.csv AND Rows=4',
            filter_frame.columns,
        )

        self.assertEqual(filter_frame.loc[0, parsed.specs[0].column], '42')
        self.assertEqual(parsed.mask(filter_frame).tolist(), [True, False])

    def test_invalid_scope_membership_filter_yields_empty_frame_and_summary(self):
        class _Label:
            def __init__(self):
                self.value = ''

            def setText(self, value):
                self.value = value

        dialog = _DataGroupingHarness()
        dialog.df = pd.DataFrame(
            {
                'REFERENCE': ['REF-1', 'REF-2'],
                'GROUP': ['POPULATION', 'Reviewed'],
                'PART_NAME': ['Body', 'Cover'],
            }
        )
        dialog._applied_scope_filter_text = 'Part IN ()'
        dialog._cached_filtered_grouping_dataframe = None
        dialog.scope_filter_summary_label = _Label()

        filtered = dialog._filtered_grouping_dataframe()

        self.assertTrue(filtered.empty)
        self.assertTrue(dialog.scope_filter_summary_label.value.startswith('Scope: invalid filter'))
        self.assertIn('Fields: Sample, Date, Part', dialog.scope_filter_summary_label.value)

    def test_populate_list_widgets_reuses_cached_row_indexes_without_filter_or_data_change(self):
        from metroliza.tabular.data_grouping_service import build_grouping_row_index as real_build_grouping_row_index
        from unittest.mock import patch

        dialog = _DataGroupingHarness()
        dialog.default_group = 'POPULATION'
        dialog.default_group_color = '#FFFFFF'
        dialog.group_color_column = 'GROUP_COLOR'
        dialog.df = pd.DataFrame(
            {
                'REFERENCE': ['REF-1', 'REF-2'],
                'GROUP': ['POPULATION', 'Reviewed'],
                'GROUP_KEY': ['k1', 'k2'],
                'SAMPLE_NUMBER': [1, 2],
                'DATE': ['2026-05-01', '2026-05-02'],
                'PART_NAME': ['Cover', 'Body'],
                'FILENAME': ['a.csv', 'b.csv'],
                'GROUP_COLOR': ['#FFFFFF', '#ABCDEF'],
            }
        )
        dialog._group_display_to_name = {}
        dialog._reference_display_to_name = {}
        dialog._applied_scope_filter_text = ''
        dialog._cached_filtered_grouping_dataframe = None
        dialog._cached_grouping_row_index = None
        dialog._cached_full_grouping_row_index = None
        dialog.reference_list = _PopulateListWidget()
        dialog.part_list = _PopulateListWidget()
        dialog.all_parts_list = _PopulateListWidget()
        dialog.groups_list = _PopulateListWidget()
        dialog.part_group_list = _PopulateListWidget()
        dialog._ensure_group_color_integrity = lambda: None
        dialog._apply_item_color = lambda item, color: None
        dialog._apply_list_theme_styles = lambda: None
        dialog._refresh_selection_summary = lambda: None

        calls = {'count': 0}

        def counted_build(*args, **kwargs):
            calls['count'] += 1
            return real_build_grouping_row_index(*args, **kwargs)

        with (
            patch.dict(DataGrouping.populate_list_widgets.__globals__, {'QListWidgetItem': _PopulateListItem}),
            patch.dict(DataGrouping._current_grouping_row_index.__globals__, {'build_grouping_row_index': counted_build}),
        ):
            dialog.populate_list_widgets()
            dialog.populate_list_widgets()

        self.assertEqual(calls['count'], 1)

    def test_populate_list_widgets_falls_back_to_first_when_group_missing(self):
        from unittest.mock import patch

        dialog = _DataGroupingHarness()
        dialog.default_group = 'POPULATION'
        dialog.default_group_color = '#FFFFFF'
        dialog.group_color_column = 'GROUP_COLOR'
        dialog.df = pd.DataFrame(
            {
                'REFERENCE': ['R1', 'R2'],
                'GROUP': ['POPULATION', 'Other Group'],
                'GROUP_KEY': ['k1', 'k2'],
                'SAMPLE_NUMBER': [1, 2],
                'DATE': ['2024-01-01', '2024-01-02'],
                'FILENAME': ['a.csv', 'b.csv'],
                'GROUP_COLOR': ['#FFFFFF', '#ABCDEF'],
            }
        )
        dialog._group_display_to_name = {}
        dialog.reference_list = _PopulateListWidget()
        dialog.part_list = _PopulateListWidget()
        dialog.all_parts_list = _PopulateListWidget()
        dialog.groups_list = _PopulateListWidget()
        dialog.part_group_list = _PopulateListWidget()
        dialog._ensure_group_color_integrity = lambda: None
        dialog._apply_item_color = lambda item, color: None
        dialog._populate_part_list = lambda selected_reference: None
        dialog._populate_part_group_list = lambda selected_group: None

        with patch.dict(DataGrouping.populate_list_widgets.__globals__, {'QListWidgetItem': _PopulateListItem}):
            dialog.populate_list_widgets(preferred_group_name='Removed Group')

        self.assertEqual(dialog._selected_group_name(), 'POPULATION')

    def test_delete_selected_parts_requests_preferred_group_reselection(self):
        dialog = _DataGroupingHarness()
        dialog.default_group = 'POPULATION'
        dialog.default_group_color = '#FFFFFF'
        dialog.group_color_column = 'GROUP_COLOR'
        dialog.df = pd.DataFrame(
            {
                'GROUP': ['Ops Team', 'Ops Team', 'POPULATION'],
                'GROUP_KEY': ['k1', 'k2', 'k3'],
                'GROUP_COLOR': ['#ABCDEF', '#ABCDEF', '#FFFFFF'],
            }
        )
        dialog.part_group_list = _FakeListWidget([_FakeListItem(user_role='k1')])
        dialog.part_group_list.selectedItems = lambda: [_FakeListItem(user_role='k1')]
        dialog._selected_group_name = lambda: 'Ops Team'
        dialog.remove_from_group_button = _FakeButton()

        call_args = {'preferred_group_name': None}
        dialog.populate_list_widgets = lambda preferred_group_name=None: call_args.update(preferred_group_name=preferred_group_name)

        result = dialog._delete_selected_parts_from_group()

        self.assertTrue(result)
        self.assertEqual(call_args['preferred_group_name'], 'Ops Team')
        reassigned_group = dialog.df.loc[dialog.df['GROUP_KEY'] == 'k1', 'GROUP'].iloc[0]
        self.assertEqual(reassigned_group, 'POPULATION')


class TestGroupingPreparationLiteralOracle(unittest.TestCase):
    @staticmethod
    def _original_colors(dialog):
        if dialog.group_color_column not in dialog.df.columns:
            dialog.df[dialog.group_color_column] = dialog.default_group_color
        dialog.df[dialog.group_color_column] = dialog.df[dialog.group_color_column].fillna(dialog.default_group_color)
        dialog.df.loc[dialog.df['GROUP'] == dialog.default_group, dialog.group_color_column] = dialog.default_group_color
        for group_name in dialog.df['GROUP'].dropna().astype(str).unique():
            if group_name == dialog.default_group:
                continue
            existing = dialog.df.loc[dialog.df['GROUP'] == group_name, dialog.group_color_column].dropna().astype(str)
            assigned_color = next((value for value in existing if value and value != dialog.default_group_color), None)
            if assigned_color is None:
                assigned_color = dialog._next_group_color()
            dialog.df.loc[dialog.df['GROUP'] == group_name, dialog.group_color_column] = assigned_color

    def test_color_integrity_matches_original_including_custom_palette_callback(self):
        cases = [
            ['POPULATION', 'A', 'A', 'B', 'B', '', ' ', '001', '1'],
            ['POPULATION', 'A', None, 1, '1', 'A', 'B', 'B', ''],
            [],
        ]
        for groups in cases:
            for colors in ([None] * len(groups), ['#FFFFFF', '#123456', '', '#789ABC', '#FFFFFF', ' ', '#654321', '#111111', '#222222'][:len(groups)]):
                frame = pd.DataFrame({'GROUP': pd.Series(groups, dtype=object), 'GROUP_COLOR': pd.Series(colors, dtype=object)})
                dialogs = [TestDataGroupingColorAssignments()._dialog_with_df(frame) for _ in range(2)]
                calls = [[], []]
                for dialog, log in zip(dialogs, calls):
                    original_next = dialog._next_group_color
                    def next_color(original_next=original_next, log=log, dialog=dialog):
                        log.append(dialog.df.copy(deep=True))
                        return original_next()
                    dialog._next_group_color = next_color
                self._original_colors(dialogs[0])
                dialogs[1]._ensure_group_color_integrity()
                pd.testing.assert_frame_equal(dialogs[0].df, dialogs[1].df, check_exact=True)
                self.assertEqual(len(calls[0]), len(calls[1]))
                for expected, actual in zip(calls[0], calls[1]):
                    pd.testing.assert_frame_equal(expected, actual, check_exact=True)

    def test_full_and_filtered_indexes_are_independent_and_invalidate_with_source(self):
        dialog = _DataGroupingHarness()
        dialog.group_color_column = 'GROUP_COLOR'
        dialog.df = pd.DataFrame({'GROUP_KEY': ['a', 'a', 'b'], 'GROUP': ['POPULATION'] * 3,
                                  'PART_NAME': ['A', 'A', 'B']})
        dialog._applied_scope_filter_text = ''
        full = dialog._current_full_grouping_row_index()
        filtered = dialog._current_grouping_row_index()
        pd.testing.assert_frame_equal(full, filtered, check_exact=True)
        filtered.loc[0, 'PART_NAME'] = 'mutated index'
        self.assertEqual(full.loc[0, 'PART_NAME'], 'A')
        self.assertEqual(dialog.df.loc[0, 'PART_NAME'], 'A')
        dialog.df.loc[0, 'PART_NAME'] = 'new source'
        dialog._invalidate_grouping_cache()
        self.assertEqual(dialog._current_grouping_row_index().loc[0, 'PART_NAME'], 'new source')
        dialog._cached_filtered_grouping_dataframe = dialog.df.iloc[[2]].copy()
        dialog._cached_grouping_row_index = None
        self.assertEqual(dialog._current_grouping_row_index()['GROUP_KEY'].tolist(), ['b'])
        self.assertEqual(dialog._current_full_grouping_row_index()['GROUP_KEY'].tolist(), ['a', 'b'])


class TestGroupingFakePopulationCompatibility(unittest.TestCase):
    def test_exported_fake_list_and_object_aliases_decline_blocker_import(self):
        import builtins
        from unittest.mock import patch

        for exported_list in (_PopulateListWidget, object):
            with self.subTest(exported_list=exported_list):
                dialog = _DataGroupingHarness()
                dialog.default_group = 'POPULATION'
                dialog.default_group_color = '#FFFFFF'
                dialog.group_color_column = 'GROUP_COLOR'
                dialog.df = pd.DataFrame({'REFERENCE': ['R1'], 'GROUP_KEY': ['k1'],
                                          'GROUP': ['POPULATION'], 'GROUP_COLOR': ['#FFFFFF'],
                                          'SAMPLE_NUMBER': [1]})
                for name in ('reference_list', 'part_list', 'all_parts_list', 'groups_list', 'part_group_list'):
                    setattr(dialog, name, _PopulateListWidget())
                dialog._apply_list_theme_styles = lambda: None
                dialog._ensure_group_color_integrity = lambda: None
                dialog._apply_item_color = lambda *_args: None
                dialog._refresh_selection_summary = lambda: None
                calls = []
                dialog._populate_part_list = lambda reference: calls.append(('reference', reference))
                dialog._populate_part_group_list = lambda group: calls.append(('group', group))
                def fail_error(error):
                    self.fail(str(error))
                dialog.log_and_exit = fail_error
                original_import = builtins.__import__
                def forbid_blocker(name, globals=None, locals=None, fromlist=(), level=0):
                    if name == 'PyQt6.QtCore' and 'QSignalBlocker' in fromlist:
                        self.fail('fake/general population attempted blocker import')
                    return original_import(name, globals, locals, fromlist, level)
                with patch.dict(DataGrouping.populate_list_widgets.__globals__, {
                    'QListWidget': exported_list, 'QListWidgetItem': _PopulateListItem,
                }), patch('builtins.__import__', side_effect=forbid_blocker):
                    dialog.populate_list_widgets()
                self.assertEqual(calls, [('reference', 'R1'), ('group', 'POPULATION')])
                self.assertEqual(dialog.reference_list.currentItem().text(), 'R1 (n=1)')
                self.assertEqual(dialog.groups_list.currentItem().text(), 'POPULATION (n=1)')


def test_visible_parts_literal_native_state(qapplication_session):
    import importlib
    from types import SimpleNamespace
    widgets = importlib.import_module('PyQt6.QtWidgets')
    core = importlib.import_module('PyQt6.QtCore')
    native = importlib.import_module('metroliza.ui.data_grouping')
    assert native.QListWidget is widgets.QListWidget
    assert native.DataGrouping is DataGrouping
    parts = widgets.QListWidget()
    parts.setSelectionMode(widgets.QAbstractItemView.SelectionMode.MultiSelection)
    for name, hidden, selected in [('A', False, False), ('B', True, True), ('C', False, True)]:
        item = widgets.QListWidgetItem(name, parts)
        item.setData(core.Qt.ItemDataRole.UserRole, name + '-key')
        item.setHidden(hidden)
        item.setSelected(selected)
    owner = SimpleNamespace(part_list=parts, _safe_attr=DataGrouping._safe_attr)
    for blocked in (False, True):
        parts.blockSignals(blocked)
        DataGrouping._select_visible_parts_for_grouping(owner)
        assert [parts.item(i).isSelected() for i in range(3)] == [True, False, True]
        assert [item.data(core.Qt.ItemDataRole.UserRole) for item in parts.selectedItems()] == ['A-key', 'C-key']
        assert parts.signalsBlocked() is blocked
    parts.close()


def test_visible_parts_literal_custom_callbacks_and_errors():
    from types import SimpleNamespace
    events = []

    class Item:
        def __init__(self, hidden):
            self.hidden = hidden

        def isHidden(self):
            events.append(('hidden', self.hidden))
            return self.hidden

        def setSelected(self, selected):
            events.append(('selected', selected))
            if self.hidden:
                raise ValueError('selection rejected')

    owner = SimpleNamespace(part_list=SimpleNamespace(_items=[None, Item(False), Item(True)]),
                            _safe_attr=DataGrouping._safe_attr)
    import pytest
    with pytest.raises(ValueError, match='selection rejected'):
        DataGrouping._select_visible_parts_for_grouping(owner)
    assert events == [('hidden', False), ('selected', True), ('hidden', True), ('selected', False)]


def test_visible_parts_native_emits_one_final_update(qapplication_session):
    import importlib
    from types import SimpleNamespace
    widgets = importlib.import_module('PyQt6.QtWidgets')
    native = importlib.import_module('metroliza.ui.data_grouping')
    assert native.QListWidget is widgets.QListWidget
    parts = widgets.QListWidget()
    parts.setSelectionMode(widgets.QAbstractItemView.SelectionMode.MultiSelection)
    for text in ['A', 'B', 'C']:
        widgets.QListWidgetItem(text, parts)
    states = []
    parts.itemSelectionChanged.connect(lambda: states.append([parts.item(i).isSelected() for i in range(3)]))
    owner = SimpleNamespace(part_list=parts, _safe_attr=DataGrouping._safe_attr)
    DataGrouping._select_visible_parts_for_grouping(owner)
    assert states == [[True, True, True]]
    DataGrouping._select_visible_parts_for_grouping(owner)
    assert len(states) == 1
    parts.blockSignals(True)
    parts.item(0).setSelected(False)
    DataGrouping._select_visible_parts_for_grouping(owner)
    assert parts.signalsBlocked()
    assert len(states) == 1
    parts.close()


def test_visible_parts_native_custom_item_keeps_callbacks(qapplication_session):
    import importlib
    from types import SimpleNamespace
    widgets = importlib.import_module('PyQt6.QtWidgets')
    calls = []

    class CustomItem(widgets.QListWidgetItem):
        def setSelected(self, value):
            calls.append(value)
            return super().setSelected(value)

    parts = widgets.QListWidget()
    parts.setSelectionMode(widgets.QAbstractItemView.SelectionMode.MultiSelection)
    CustomItem('A', parts)
    CustomItem('B', parts)
    updates = []
    parts.itemSelectionChanged.connect(lambda: updates.append(len(parts.selectedItems())))
    owner = SimpleNamespace(part_list=parts, _safe_attr=DataGrouping._safe_attr)
    DataGrouping._select_visible_parts_for_grouping(owner)
    assert calls == [True, True]
    assert updates == [1, 2]
    parts.close()


def test_visible_parts_rebound_object_and_fake_alias_keep_general_path(qapplication_session):
    import importlib
    from types import SimpleNamespace
    from unittest.mock import patch
    native = importlib.import_module('metroliza.ui.data_grouping')
    calls = []

    class Item:
        def isHidden(self):
            calls.append('hidden')
            return False

        def setSelected(self, selected):
            calls.append(('selected', selected))

    class FakeList:
        _items = [Item()]

        @property
        def __dict__(self):
            raise AssertionError('new native introspection of fake list')

    for alias, parts in [(object, object()), (FakeList, FakeList())]:
        with patch.object(native, 'QListWidget', alias):
            owner = SimpleNamespace(part_list=parts, _safe_attr=DataGrouping._safe_attr)
            DataGrouping._select_visible_parts_for_grouping(owner)
    assert calls == ['hidden', ('selected', True)]


def test_visible_parts_changed_native_method_keeps_original_callback_order(qapplication_session):
    import importlib
    from types import SimpleNamespace
    from unittest.mock import patch
    widgets = importlib.import_module('PyQt6.QtWidgets')
    parts = widgets.QListWidget()
    parts.setSelectionMode(widgets.QAbstractItemView.SelectionMode.MultiSelection)
    widgets.QListWidgetItem('A', parts)
    widgets.QListWidgetItem('B', parts)
    updates = []
    parts.itemSelectionChanged.connect(lambda: updates.append(len(parts.selectedItems())))
    try:
        # The original selection path never dispatches blockSignals; changing
        # this native class method must decline batching before invoking it.
        with patch.object(widgets.QListWidget, 'blockSignals', side_effect=AssertionError('custom blockSignals')) as block:
            DataGrouping._select_visible_parts_for_grouping(SimpleNamespace(part_list=parts, _safe_attr=DataGrouping._safe_attr))
            block.assert_not_called()
        assert updates == [1, 2]
    finally:
        parts.close()
