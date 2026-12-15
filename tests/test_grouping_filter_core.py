import warnings

import pandas as pd
import pytest

from metroliza.shared.grouping_filter_core import (
    DataFrameGroupingIndex,
    DateFilterSpec,
    MembershipFilterSpec,
    NumberFilterSpec,
    TextFilterSpec,
    apply_filter_specs,
    build_filter_mask,
    looks_like_filter_expression,
    normalize_grouping_key,
    normalized_grouping_key_frame,
    parse_filter_expression,
    resolve_filter_column,
)
from tests.numeric_filter_cases import (
    ROUNDING_CASES, ROUNDING_VALUES,
    PRECISION_CASES, PRECISION_VALUES, PROBE_CASES, PROBE_VALUES, SOURCE_CASES,
)


@pytest.mark.parametrize("dtype", [object, "string"])
@pytest.mark.parametrize("spec, expected_ids", PROBE_CASES)
def test_finite_numeric_probe_expected_ids(spec, expected_ids, dtype):
    frame = pd.DataFrame({"reference": pd.Series(PROBE_VALUES, dtype=dtype)})
    frame.index = range(1, 24)
    before = frame.copy(deep=True)
    for _ in range(2):
        assert frame.index[spec.mask(frame)].tolist() == expected_ids
    pd.testing.assert_frame_equal(frame, before)


@pytest.mark.parametrize("spec, expected_ids", PRECISION_CASES)
def test_finite_numeric_precision_ids(spec, expected_ids):
    frame = pd.DataFrame({"reference": pd.Series(PRECISION_VALUES, dtype=object)})
    frame.index = range(1, len(frame) + 1)
    assert frame.index[spec.mask(frame)].tolist() == expected_ids


@pytest.mark.parametrize("source, expected", SOURCE_CASES)
def test_finite_numeric_source_boundary(source, expected):
    frame = pd.DataFrame({"reference": pd.Series([source], dtype=object)}, index=[0])
    assert NumberFilterSpec("reference", "is_blank").mask(frame).tolist() == [expected is None]
    if expected is not None:
        assert NumberFilterSpec("reference", "eq", expected).mask(frame).tolist() == [True]
        assert MembershipFilterSpec("reference", (expected,)).mask(frame).tolist() == [True]


@pytest.mark.parametrize("dtype", ["int64", "Int64", object])
def test_finite_numeric_integer_column_preserves_precision(dtype):
    values = [2**53, 2**53 + 1, 2**63 - 1]
    if dtype != "int64":
        values.append(pd.NA)
    frame = pd.DataFrame({"reference": pd.Series(values, dtype=dtype)})
    assert frame.index[NumberFilterSpec("reference", "eq", 2**53).mask(frame)].tolist() == [0]
    assert frame.index[MembershipFilterSpec("reference", (2**53,)).mask(frame)].tolist() == [0]


@pytest.mark.parametrize("dtype", ["uint64", "UInt64", object])
def test_finite_numeric_uint64_membership_remains_exact(dtype):
    values = [2**63, 2**63 + 1, 2**64 - 1]
    if dtype != "uint64":
        values.append(pd.NA)
    frame = pd.DataFrame({"reference": pd.Series(values, dtype=dtype)})
    assert frame.index[MembershipFilterSpec("reference", (2**63,)).mask(frame)].tolist() == [0]


@pytest.mark.parametrize("dtype", ["float64", "Float64", object])
def test_finite_numeric_nullable_float_negative_and_blank(dtype):
    frame = pd.DataFrame({"reference": pd.Series([0., 1., float("inf"), float("nan")], dtype=dtype)})
    assert frame.index[NumberFilterSpec("reference", "ne", 0).mask(frame)].tolist() == [1, 2, 3]
    assert frame.index[NumberFilterSpec("reference", "is_blank").mask(frame)].tolist() == [2, 3]


@pytest.mark.parametrize("dtype", [bool, "boolean"])
def test_finite_numeric_boolean_column(dtype):
    values = [True, False] if dtype is bool else [True, False, pd.NA]
    frame = pd.DataFrame({"reference": pd.Series(values, dtype=dtype)})
    assert frame.index[NumberFilterSpec("reference", "eq", 1).mask(frame)].tolist() == [0]
    assert frame.index[MembershipFilterSpec("reference", (0,)).mask(frame)].tolist() == [1]


@pytest.mark.parametrize("values", [[], [None, "bad", "Inf"], ["1", 2, ".5"]])
def test_finite_numeric_empty_and_uniform_populations(values):
    frame = pd.DataFrame({"reference": pd.Series(values, dtype=object)})
    valid = [] if not values or values[0] is None else [0, 1, 2]
    assert frame.index[NumberFilterSpec("reference", "is_not_blank").mask(frame)].tolist() == valid


def test_grouping_index_preview_filter_count_and_child_keys() -> None:
    frame = pd.DataFrame(
        {
            "reference": ["R1", "R1", "R2", "R2", None],
            "tracecode": ["T-001", "T-002", "T-003", "T-004", "T-005"],
            "shift": ["A", "B", "A", "A", ""],
            "length": [10.0, 10.1, 10.2, 10.3, 10.4],
        }
    )
    index = DataFrameGroupingIndex(frame, ["reference", "shift"])

    rows, total = index.preview_rows()
    search_rows, search_total = index.preview_rows(search_text="r2", limit=1)
    selected = {("R2", "A"), ("(blank)", "(blank)")}
    filtered = index.filter_rows(selected)

    assert total == 4
    assert [row["key"] for row in rows] == [
        ("R1", "A"),
        ("R1", "B"),
        ("R2", "A"),
        ("(blank)", "(blank)"),
    ]
    assert rows[2]["row_count"] == 2
    assert search_total == 1
    assert search_rows[0]["key"] == ("R2", "A")
    assert index.matching_keys(search_text="blank") == (("(blank)", "(blank)"),)
    assert index.count_rows(selected) == 3
    assert filtered["tracecode"].tolist() == ["T-003", "T-004", "T-005"]
    assert index.child_keys_for_selected({("R1",)}) == {("R1", "A"), ("R1", "B")}


def test_grouping_helpers_normalize_missing_columns_and_blank_values() -> None:
    frame = pd.DataFrame({"line": [" L1 ", None, ""], "value": [1, 2, 3]})

    assert normalize_grouping_key(["line", "missing"], ["", None]) == ("(blank)", "(blank)")
    assert DataFrameGroupingIndex(frame, ["missing"]).active is False

    key_frame = normalized_grouping_key_frame(frame, ["line", "missing"])

    assert list(key_frame.columns) == ["line"]
    assert key_frame["line"].tolist() == ["L1", "(blank)", "(blank)"]


def test_apply_filter_specs_combines_text_number_and_date_with_and() -> None:
    frame = pd.DataFrame(
        {
            "tracecode": ["TC-001", "TC-002", "QA-003", None],
            "length": ["10.5", "11.2", "9.8", "bad"],
            "created_at": ["2026-05-01", "2026-05-03 12:00", "2026-05-04", ""],
        }
    )

    filtered = apply_filter_specs(
        frame,
        [
            TextFilterSpec("tracecode", "contains", "tc"),
            NumberFilterSpec("length", "between", 10, 12),
            DateFilterSpec("created_at", "on_or_before", "2026-05-03"),
        ],
        match_mode="and",
    )

    assert filtered["tracecode"].tolist() == ["TC-001", "TC-002"]


def test_date_filter_parses_source_series_vectorized(monkeypatch) -> None:
    frame = pd.DataFrame(
        {
            "created_at": pd.date_range("2026-05-01 08:00", periods=5000, freq="min").strftime(
                "%Y-%m-%d %H:%M:%S"
            ),
        }
    )
    original_to_datetime = pd.to_datetime
    calls: list[str] = []

    def spy_to_datetime(arg, *args, **kwargs):
        calls.append(type(arg).__name__)
        return original_to_datetime(arg, *args, **kwargs)

    monkeypatch.setattr("metroliza.shared.grouping_filter_core.pd.to_datetime", spy_to_datetime)

    mask = DateFilterSpec("created_at", "on_or_after", "2026-05-03").mask(frame)

    assert mask.sum() == 2600
    assert calls == ["Series"]


def test_date_filter_compares_timezone_aware_source_as_calendar_dates() -> None:
    frame = pd.DataFrame(
        {
            "created_at": [
                "2026-05-02T23:59:59Z",
                "2026-05-03T00:00:00Z",
                "2026-05-04T00:00:00Z",
            ]
        }
    )

    assert DateFilterSpec("created_at", "on", "2026-05-03T12:00:00Z").mask(frame).tolist() == [
        False,
        True,
        False,
    ]
    assert DateFilterSpec("created_at", "on_or_after", "2026-05-03").mask(frame).tolist() == [
        False,
        True,
        True,
    ]


def test_date_filter_preserves_common_month_name_literals() -> None:
    frame = pd.DataFrame({"created_at": ["2026-05-02", "2026-05-03", "2026-05-04"]})

    assert DateFilterSpec("created_at", "after", "May 3 2026").mask(frame).tolist() == [
        False,
        False,
        True,
    ]
    assert parse_filter_expression("created_at = '03 May 2026'", frame.columns).mask(
        frame
    ).tolist() == [False, True, False]


@pytest.mark.parametrize(
    "literal",
    (
        "2026/05/03",
        "2026.05.03",
        "03-May-2026",
        "2026-05-03 1:45 PM",
        "05/03/26",
    ),
)
def test_date_filter_preserves_common_legacy_scalar_formats(literal: str) -> None:
    frame = pd.DataFrame({"created_at": ["2026-05-02", "2026-05-03", "2026-05-04"]})

    assert DateFilterSpec("created_at", "on", literal).mask(frame).tolist() == [
        False,
        True,
        False,
    ]


@pytest.mark.parametrize("literal", ("05-03-26", "03-May-26"))
def test_filter_expression_classifies_hyphenated_short_dates(literal: str) -> None:
    frame = pd.DataFrame({"created_at": ["2026-05-02", "2026-05-03", "2026-05-04"]})

    assert parse_filter_expression(f"created_at = '{literal}'", frame.columns).mask(
        frame
    ).tolist() == [False, True, False]


def test_date_filter_handles_mixed_utc_offsets_as_source_wall_dates() -> None:
    frame = pd.DataFrame(
        {
            "created_at": [
                "2026-03-28T12:00:00+01:00",
                "2026-03-29T12:00:00+02:00",
            ]
        }
    )

    assert DateFilterSpec("created_at", "on_or_after", "2026-03-29").mask(frame).tolist() == [
        False,
        True,
    ]


def test_apply_filter_specs_combines_filters_with_or() -> None:
    frame = pd.DataFrame(
        {
            "tracecode": ["TC-001", "QA-002", "TC-003", "QA-004"],
            "length": [10.0, 12.5, 9.5, 13.0],
            "created_at": ["2026-05-01", "2026-05-02", "2026-05-03", "2026-05-04"],
        }
    )

    filtered = apply_filter_specs(
        frame,
        [
            TextFilterSpec("tracecode", "starts_with", "QA"),
            NumberFilterSpec("length", "lt", 10),
            DateFilterSpec("created_at", "after", "2026-05-03"),
        ],
        match_mode="or",
    )

    assert filtered["tracecode"].tolist() == ["QA-002", "TC-003", "QA-004"]


def test_filter_specs_support_blank_checks_and_case_sensitive_text() -> None:
    frame = pd.DataFrame(
        {
            "name": ["Alpha", "alpha", "", None],
            "score": [1, None, "bad", 4],
            "date": ["2026-05-01", "", None, "2026-05-04"],
        }
    )

    assert TextFilterSpec("name", "equals", "Alpha", case_sensitive=True).mask(frame).tolist() == [
        True,
        False,
        False,
        False,
    ]
    assert TextFilterSpec("name", "is_blank").mask(frame).tolist() == [
        False,
        False,
        True,
        True,
    ]
    assert NumberFilterSpec("score", "is_blank").mask(frame).tolist() == [
        False,
        True,
        True,
        False,
    ]
    assert DateFilterSpec("date", "is_not_blank").mask(frame).tolist() == [
        True,
        False,
        False,
        True,
    ]


def test_filter_mask_empty_specs_selects_all_rows_and_validates_match_mode() -> None:
    frame = pd.DataFrame({"value": [1, 2, 3]})

    assert build_filter_mask(frame, []).tolist() == [True, True, True]
    with pytest.raises(ValueError, match="match_mode"):
        build_filter_mask(frame, [], match_mode="xor")


def test_filter_specs_raise_for_missing_column_and_bad_operator() -> None:
    frame = pd.DataFrame({"value": [1, 2, 3]})

    with pytest.raises(KeyError, match="missing"):
        NumberFilterSpec("missing", "gt", 1).mask(frame)
    with pytest.raises(ValueError, match="Unsupported text"):
        TextFilterSpec("value", "regex", "1").mask(frame)
    with pytest.raises(ValueError, match="must be numeric"):
        NumberFilterSpec("value", "gt", "not-a-number").mask(frame)
    with pytest.raises(ValueError, match="must be date-like"):
        DateFilterSpec("value", "after", "not-a-date").mask(frame)


def test_parse_filter_expression_supports_text_number_date_and_or() -> None:
    frame = pd.DataFrame(
        {
            "TimeStamp": ["2026-04-30", "2026-05-02", "2026-05-03"],
            "Supplier": ["OTHER", "SUPPLIER", "OTHER"],
            "Value": [1, 1, 2],
            "Value2": [0, 2, 3],
        }
    )

    parsed = parse_filter_expression(
        "TimeStamp>2026-05-01 AND Supplier=SUPPLIER AND Value=1 AND Value2>1",
        frame.columns,
    )
    filtered = apply_filter_specs(frame, parsed.specs, match_mode=parsed.match_mode)

    assert parsed.match_mode == "and"
    assert filtered.index.tolist() == [1]

    parsed_or = parse_filter_expression("Supplier=SUPPLIER OR Value2>2", frame.columns)
    filtered_or = apply_filter_specs(frame, parsed_or.specs, match_mode=parsed_or.match_mode)

    assert parsed_or.match_mode == "or"
    assert filtered_or.index.tolist() == [1, 2]


def test_parse_filter_expression_treats_integer_literals_as_numbers_and_supports_and_shorthand() -> None:
    frame = pd.DataFrame(
        {
            "Param1": [3999, 4000, 4000.0, 4500, 5000, 5001, "text"],
            "TraceCode": ["A", "B", "C", "D", "E", "F", "G"],
        }
    )

    integer_literal = parse_filter_expression("Param1 > 4000", frame.columns)
    decimal_literal = parse_filter_expression("Param1 > 4000.0", frame.columns)
    shorthand_range = parse_filter_expression("Param1 > 4000 and < 5000", frame.columns)
    explicit_range = parse_filter_expression("Param1 > 4000 and Param1 < 5000", frame.columns)
    contradictory_range = parse_filter_expression("param1 > 200 and < 150.2", frame.columns)

    assert isinstance(integer_literal.specs[0], NumberFilterSpec)
    assert integer_literal.mask(frame).tolist() == decimal_literal.mask(frame).tolist()
    assert shorthand_range.mask(frame).tolist() == explicit_range.mask(frame).tolist()
    assert shorthand_range.mask(frame).tolist() == [False, False, False, True, False, False, False]
    assert contradictory_range.mask(frame).tolist() == [False, False, False, False, False, False, False]

    with pytest.raises(ValueError, match="Missing field name"):
        parse_filter_expression("(Param1 > 4000 or Param1 < 0) and < 5000", frame.columns)


def test_parse_filter_expression_operators_and_in_are_case_insensitive() -> None:
    frame = pd.DataFrame(
        {
            "Param1": [100, 250, 300, 450],
            "Part": ["body-pre", "CAP", "nut", "gear"],
            "TraceCode": ["TC-001", "TC-002", "TC-003", "TC-004"],
        }
    )

    mixed_case = parse_filter_expression("part in (BODY*, cap) oR PARAM1 < 200", frame.columns)
    not_in = parse_filter_expression("Part NoT In (body*, CAP) aNd Param1 >= 300", frame.columns)

    assert mixed_case.mask(frame).tolist() == [True, True, False, False]
    assert not_in.mask(frame).tolist() == [False, False, True, True]


def test_parse_filter_expression_supports_nested_mixed_and_or() -> None:
    frame = pd.DataFrame(
        {
            "Sample": ["S-1", "S-1", "S-2", "S-3"],
            "Part": ["bolt", "nut", "bolt", "gear"],
            "Value": [8, 13, 4, 20],
            "Date": ["2026-05-01", "2026-05-02", "2026-05-03", "2026-05-04"],
        }
    )

    parsed = parse_filter_expression(
        "(Sample = S-1 AND (Part = bolt OR Value >= 12)) OR (Sample = S-3 AND Date > 2026-05-03)",
        frame.columns,
    )
    filtered = apply_filter_specs(frame, parsed.specs, match_mode=parsed.match_mode)

    assert parsed.match_mode == "and"
    assert filtered.index.tolist() == [0, 1, 3]
    assert parsed.mask(frame).tolist() == [True, True, False, True]


def test_parse_filter_expression_supports_text_wildcard_equality() -> None:
    frame = pd.DataFrame(
        {
            "Part": ["Bolt-01", "bolt-02", "Nut-01", "BOLT-extra", None],
            "Value": [10, 11, 12, 13, 14],
        }
    )

    parsed = parse_filter_expression("Part = bolt-*", frame.columns)
    filtered = apply_filter_specs(frame, parsed.specs, match_mode=parsed.match_mode)

    assert TextFilterSpec("Part", "equals", "bolt-*").mask(frame).tolist() == [
        False,
        False,
        False,
        False,
        False,
    ]
    assert filtered["Value"].tolist() == [10, 11, 13]

    parsed_not = parse_filter_expression("Part != bolt-*", frame.columns)
    filtered_not = apply_filter_specs(frame, parsed_not.specs, match_mode=parsed_not.match_mode)

    assert filtered_not["Value"].tolist() == [12, 14]


def test_parse_filter_expression_supports_in_membership_and_wildcards() -> None:
    frame = pd.DataFrame(
        {
            "Part": ["Body-01", "cap", "gear shaft", "bolt", None],
            "Sample": [1, 2, 3, 10, 123],
            "Created": ["2026-05-01", "2026-05-02", "2026-05-03", "2026-05-04", ""],
        }
    )

    parsed = parse_filter_expression('Part IN (body*, cap, "gear shaft")', frame.columns)
    filtered = apply_filter_specs(frame, parsed.specs, match_mode=parsed.match_mode)

    assert looks_like_filter_expression("Part IN (body*, cap)")
    assert filtered["Part"].tolist() == ["Body-01", "cap", "gear shaft"]
    assert MembershipFilterSpec("Part", ("body*", "cap")).mask(frame).tolist() == [
        True,
        True,
        False,
        False,
        False,
    ]

    numeric_parsed = parse_filter_expression("Sample IN (1, 2, 10, 123)", frame.columns)
    assert numeric_parsed.mask(frame).tolist() == [True, True, False, True, True]

    date_parsed = parse_filter_expression(
        "Created IN (2026-05-01, 2026-05-03)",
        frame.columns,
    )
    assert date_parsed.mask(frame).tolist() == [True, False, True, False, False]

    parsed_not = parse_filter_expression("Part NOT IN (body*, cap)", frame.columns)
    assert parsed_not.mask(frame).tolist() == [False, False, True, True, True]
    assert MembershipFilterSpec("Part", ("body*", "cap"), operator="not_in").mask(frame).tolist() == [
        False,
        False,
        True,
        True,
        True,
    ]


def test_parse_filter_expression_does_not_warn_for_mixed_format_date_membership() -> None:
    frame = pd.DataFrame(
        {
            "Created": ["13.05.2026", "14.05.2026", "15.05.2026"],
            "Sample": ["A", "B", "C"],
        }
    )

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        parsed = parse_filter_expression(
            "Created IN (13.05.2026, 15.05.2026)",
            frame.columns,
        )

    assert not any("Could not infer format" in str(warning.message) for warning in caught)
    assert parsed.mask(frame).tolist() == [True, False, True]


def test_parse_filter_expression_preserves_membership_boolean_precedence() -> None:
    frame = pd.DataFrame(
        {
            "Line": ["A", "A", "B", "B"],
            "Part": ["body1", "nut", "cap", "bolt"],
            "Supplier": ["Main", "Main", "Main", "Other"],
        }
    )

    parsed = parse_filter_expression(
        "Line=A AND Part IN (body*, cap) OR Supplier=Other",
        frame.columns,
    )

    assert parsed.mask(frame).tolist() == [True, False, False, True]


def test_parse_filter_expression_supports_quoted_commas_in_membership_lists() -> None:
    frame = pd.DataFrame(
        {
            "Part Name": ["Body, LH", "Cover", "Body RH"],
            "Supplier": ["A", "B", "A"],
        }
    )

    parsed = parse_filter_expression(
        "`Part Name` IN ('Body, LH', Cover) AND Supplier IN (A)",
        frame.columns,
    )

    assert parsed.mask(frame).tolist() == [True, False, False]


def test_parse_filter_expression_resolves_display_aliases() -> None:
    frame = pd.DataFrame(
        {
            "sample_id": ["S-1", "S-2", "S-1"],
            "created_at": ["2026-05-01", "2026-05-02", "2026-05-03"],
            "part_name": ["Bolt", "Bolt", "Nut"],
        }
    )
    aliases = {"Sample": "sample_id", "Date": "created_at", "Part": "part_name"}

    parsed = parse_filter_expression(
        "Sample = S-1 AND Date >= 2026-05-02 AND Part = nut",
        frame.columns,
        aliases=aliases,
    )
    filtered = apply_filter_specs(frame, parsed.specs, match_mode=parsed.match_mode)

    assert resolve_filter_column("sample", frame.columns, aliases=aliases) == "sample_id"
    assert filtered.index.tolist() == [2]


def test_exact_display_alias_wins_over_casefold_normalized_column_collision() -> None:
    columns = ("metric", "metric_2", "metric_2_2")
    aliases = {"Metric": "metric", "Metric_2": "metric_2_2"}

    assert resolve_filter_column("Metric_2", columns, aliases=aliases) == "metric_2_2"
    assert resolve_filter_column("metric_2", columns, aliases=aliases) == "metric_2"


def test_parse_filter_expression_supports_quoted_values_and_delimited_fields() -> None:
    frame = pd.DataFrame(
        {
            "Sample Code": ["A B", "A C", "A B"],
            "Part Name": ["gear shaft", "gear shaft", "bolt"],
            "Operator": ["AND team", "OR team", "AND team"],
        }
    )

    parsed = parse_filter_expression(
        "`Sample Code` = 'A B' AND [Part Name] = \"gear shaft\" AND Operator = 'AND team'",
        frame.columns,
    )
    filtered = apply_filter_specs(frame, parsed.specs, match_mode=parsed.match_mode)

    assert looks_like_filter_expression("`Sample Code` = 'A B'")
    assert filtered.index.tolist() == [0]


def test_parse_filter_expression_rejects_unknown_fields() -> None:
    frame = pd.DataFrame({"Sample": ["S-1"], "Value": [1]})

    with pytest.raises(KeyError, match="Missing"):
        parse_filter_expression("Missing = S-1", frame.columns)


def test_parse_filter_expression_rejects_invalid_membership_lists() -> None:
    frame = pd.DataFrame({"Part": ["A"], "Value": [1]})

    with pytest.raises(ValueError, match="requires at least one value"):
        parse_filter_expression("Part IN ()", frame.columns)
    with pytest.raises(ValueError, match="requires a parenthesized list"):
        parse_filter_expression("Part IN A", frame.columns)
    with pytest.raises(ValueError, match="trailing comma"):
        parse_filter_expression("Part IN (A,)", frame.columns)


@pytest.mark.parametrize("spec, expected_ids", ROUNDING_CASES)
def test_finite_numeric_binary64_rounding_ids(spec, expected_ids):
    frame = pd.DataFrame({"reference": pd.Series(ROUNDING_VALUES, dtype=object)})
    assert (frame.index[spec.mask(frame)] + 1).tolist() == expected_ids


def test_preview_page_literal_oracle_and_search_separators():
    frame = pd.DataFrame({
        'reference': [' A ', 'A', None, '', ' ', '001', '1', 'a | b', 'a'],
        'shift': ['B', 'B', None, '', ' ', '2', '2', 'c', 'b | c'],
    })
    index = DataFrameGroupingIndex(frame, ['reference', 'shift'])
    expected = [
        {'key': ('A', 'B'), 'label': 'A | B', 'row_count': 2},
        {'key': ('(blank)', '(blank)'), 'label': '(blank) | (blank)', 'row_count': 3},
        {'key': ('001', '2'), 'label': '001 | 2', 'row_count': 1},
        {'key': ('1', '2'), 'label': '1 | 2', 'row_count': 1},
        {'key': ('a | b', 'c'), 'label': 'a | b | c', 'row_count': 1},
        {'key': ('a', 'b | c'), 'label': 'a | b | c', 'row_count': 1},
    ]
    assert index.preview_rows() == (expected, 6)
    for offset in (0, 1, 3, 8):
        for limit in (0, 1, 3, None):
            assert index.preview_rows(offset=offset, limit=limit) == (
                expected[offset:] if limit is None else expected[offset:offset + limit], 6
            )
    assert index.preview_rows(search_text=' B | C ', offset=1, limit=1) == (expected[5:], 2)
    assert index.matching_keys(search_text=' | ') == tuple(row['key'] for row in expected)
    assert index.count_rows({('(blank)', '(blank)'), ('A', 'B')}) == 5
    pd.testing.assert_frame_equal(index.filter_rows({('001', '2')}), frame.iloc[[5]])
    assert DataFrameGroupingIndex(frame.iloc[:0], ['reference']).preview_rows(limit=1) == ([], 0)


def test_preview_frame_defers_labels_and_keeps_custom_label_extension():
    index = DataFrameGroupingIndex(pd.DataFrame({'key': [str(i) for i in range(2000)]}), ['key'])
    assert '_label' not in index._preview_frame().columns
    assert index.preview_rows(offset=1900, limit=2) == ([
        {'key': ('1900',), 'label': '1900', 'row_count': 1},
        {'key': ('1901',), 'label': '1901', 'row_count': 1},
    ], 2000)
    index._grouped_preview = pd.DataFrame({'key': ['a'], '_row_count': [2], '_label': ['custom label']})
    assert index.preview_rows(search_text='CUSTOM') == ([{'key': ('a',), 'label': 'custom label', 'row_count': 2}], 1)


class _OriginalLabelPreparation(DataFrameGroupingIndex):
    # Frozen e700 preparation: the _label overwrite is part of the literal contract.
    def _preview_frame(self) -> pd.DataFrame:
        if self._grouped_preview is not None:
            return self._grouped_preview
        if not self.active:
            self._grouped_preview = pd.DataFrame()
            return self._grouped_preview
        grouped = (
            self.key_frame.groupby(list(self.grouping_columns), dropna=False, sort=False)
            .size()
            .reset_index(name="_row_count")
        )
        if grouped.empty:
            grouped["_label"] = pd.Series(dtype="string")
        else:
            grouped["_label"] = grouped.loc[:, list(self.grouping_columns)].agg(" | ".join, axis=1)
        self._grouped_preview = grouped
        return grouped


def _label_collision_frame(dtype):
    values = ['A', 'A', None, '', '  ', '001', '1']
    label = pd.Series(values, dtype=dtype)
    return pd.DataFrame({'_label': label, 'shift': ['B', 'B', 'E', ' F ', 'F', '2', '2'],
                         'reference': ['R1', 'R1', 'R2', 'R3', 'R3', 'R4', 'R5']})


def _label_preview_observations(index):
    rows, total = index.preview_rows()
    selected = {row['key'] for row in rows}
    raw_keys = {tuple(row) for row in index.key_frame.itertuples(index=False, name=None)}
    return {
        'preview': (rows, total),
        'pages': [index.preview_rows(offset=offset, limit=limit)
                  for offset in (0, 1, 8) for limit in (0, 1, 3, None)],
        'search': [(text, index.preview_rows(search_text=text, offset=0, limit=2),
                    index.matching_keys(search_text=text))
                   for text in ('', 'B', ' | B', 'blank', 'F', '001', 'not-found')],
        'counts': (index.count_rows(selected), index.count_rows(raw_keys)),
    }


@pytest.mark.parametrize('dtype', [object, 'string', 'category'])
@pytest.mark.parametrize('columns', [['_label', 'shift'], ['shift', '_label'], ['_label'],
                                     ['reference', 'shift']])
@pytest.mark.parametrize('first_access', ['preview', 'count'])
def test_label_collision_matches_frozen_original(dtype, columns, first_access):
    frame = _label_collision_frame(dtype)
    before = frame.copy(deep=True)
    actual, original = DataFrameGroupingIndex(frame, columns), _OriginalLabelPreparation(frame, columns)
    if first_access == 'count':
        keys = {tuple(row) for row in original.key_frame.itertuples(index=False, name=None)}
        assert actual.count_rows(keys) == original.count_rows(keys)
    assert _label_preview_observations(actual) == _label_preview_observations(original)
    pd.testing.assert_frame_equal(frame, before, check_exact=True)


@pytest.mark.parametrize('columns', [['_label', 'shift'], ['shift', '_label'], ['reference', 'shift']])
def test_label_collision_cache_revision_matches_frozen_original(columns):
    frame = _label_collision_frame(object)
    actual, original = DataFrameGroupingIndex(frame, columns), _OriginalLabelPreparation(frame, columns)
    before = _label_preview_observations(original)
    assert _label_preview_observations(actual) == before
    frame.loc[0, '_label'] = 'revised'
    assert _label_preview_observations(actual) == before
    assert _label_preview_observations(original) == before
    # Existing indexes own normalized snapshots; rebuild from the new input explicitly.
    actual_new, original_new = DataFrameGroupingIndex(frame, columns), _OriginalLabelPreparation(frame, columns)
    assert _label_preview_observations(actual_new) == _label_preview_observations(original_new)
    actual.key_frame, original.key_frame = actual_new.key_frame, original_new.key_frame
    actual._grouped_preview = original._grouped_preview = None
    assert _label_preview_observations(actual) == _label_preview_observations(original)


def _legacy_column_edge(case):
    if case == 'duplicate_label':
        return pd.DataFrame([['A', 'C', 'B']], columns=['_label', '_label', 'shift']), ['_label', 'shift']
    if case in ('multiindex_partial', 'multiindex_tuple'):
        columns = pd.MultiIndex.from_tuples([('_label', 'left'), ('shift', 'right')])
        keys = ['_label', 'shift'] if case == 'multiindex_partial' else list(columns)
        return pd.DataFrame([['A', 'B']], columns=columns), keys
    if case == 'row_count_collision':
        return pd.DataFrame({'_row_count': ['A'], 'shift': ['B']}), ['_row_count', 'shift']
    frame = pd.DataFrame({'_label': ['A'], 'shift': ['B']})
    frame.index.name = '_label'
    return frame, ['_label', 'shift'] if case == 'index_level_collision' else ['shift']


@pytest.mark.parametrize('case', ['duplicate_label', 'multiindex_partial', 'multiindex_tuple',
                                 'row_count_collision', 'index_level_collision', 'index_level_unselected'])
def test_grouping_column_legacy_acceptance_and_errors(case):
    frame, columns = _legacy_column_edge(case)
    before = frame.copy(deep=True)
    try:
        expected = _label_preview_observations(_OriginalLabelPreparation(frame, columns))
    except Exception as error:  # Deliberately compare the original supported rejection, including text.
        print(f'legacy edge {case}: {type(error).__name__}: {error}')
        with pytest.raises(type(error)) as captured:
            _label_preview_observations(DataFrameGroupingIndex(frame, columns))
        assert str(captured.value) == str(error)
    else:
        print(f'legacy edge {case}: ACCEPTED')
        assert _label_preview_observations(DataFrameGroupingIndex(frame, columns)) == expected
    pd.testing.assert_frame_equal(frame, before, check_exact=True)
