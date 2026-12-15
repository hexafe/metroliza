import importlib
import json

import pytest

from metroliza.shared.docs_links import GITHUB_REPOSITORY_BASE_URL, current_release_docs_ref

CMMReportParser = importlib.import_module("metroliza.parsing.cmm_report_parser").CMMReportParser
llm_plugin_factory = importlib.import_module("metroliza.parsing.llm_plugin_factory")
build_plugin_scaffold = llm_plugin_factory.build_plugin_scaffold
build_plugin_workspace_bundle = llm_plugin_factory.build_plugin_workspace_bundle
write_plugin_workspace = llm_plugin_factory.write_plugin_workspace
parser_profile_handoff = importlib.import_module("metroliza.parsing.parser_profile_handoff")
default_external_plugin_dir_display = importlib.import_module(
    "metroliza.parsing.parser_plugin_paths"
).default_external_plugin_dir_display


PYTHON_MICROTASK_PROMPT_ORDER = [
    "prompts/microtasks/01_template_analysis.md",
    "prompts/microtasks/02_manifest_probe.md",
    "prompts/microtasks/03_parser_implementation.md",
    "prompts/microtasks/04_parse_result_v2_mapping.md",
    "prompts/microtasks/05_tests_expected_results.md",
    "prompts/microtasks/06_repair_failed_checks.md",
]
DECLARATIVE_MICROTASK_PROMPT_ORDER = [
    "prompts/01_identify_template_markers.md",
    "prompts/02_extract_report_identity.md",
    "prompts/03_extract_measurement_rows.md",
    "prompts/04_define_normalization.md",
    "prompts/05_complete_profile_yaml.md",
    "prompts/06_fix_validation_failures.md",
]

LOCAL_CONTRACT_CONTENT_FILES = [
    "contracts/01_parser_api_contract.md",
    "contracts/02_runtime_selection_contract.md",
    "contracts/03_sqlite_persistence_contract.md",
    "contracts/04_expected_results_contract.md",
    "contracts/05_security_and_safety_contract.md",
    "reference/contract_snippets.md",
]
CONCRETE_CONTRACT_SNIPPETS = [
    "class PluginManifest",
    "class ProbeResult",
    "class ParseMetaV2",
    "class ReportInfoV2",
    "class MeasurementV2",
    "class MeasurementBlockV2",
    "class ParseResultV2",
    "class GeneratedParser(BaseReportParser, BaseReportParserPlugin)",
    "def probe(cls, input_ref: str | Path, context: ProbeContext) -> ProbeResult",
    "def parse_to_v2(self) -> ParseResultV2",
    "def to_legacy_blocks(parse_result_v2: ParseResultV2)",
    "MeasurementV2.axis_code",
    "Strict matching requires confidence >= 80",
    "Metroliza converts `ParseResultV2` into local SQLite rows",
    "sample_file,reference,report_date,sample_number,block_index,header_normalized",
    "Network calls",
]


def _load_handoff_manifest(workspace):
    return json.loads((workspace.root / "handoff_manifest.json").read_text(encoding="utf-8"))


def _write_handoff_manifest(workspace, manifest):
    (workspace.root / "handoff_manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _integrity_check(report, name):
    return next(check for check in report.checks if check.name == name)


def _assert_package_has_local_contract_content(bundle):
    package_text = "\n\n".join(bundle.values())
    if "src/metroliza/" not in package_text:
        return

    missing_files = [
        path
        for path in LOCAL_CONTRACT_CONTENT_FILES
        if not bundle.get(path, "").strip()
    ]
    assert not missing_files, f"source-linked handoff package is missing local files: {missing_files}"

    local_contract_text = "\n\n".join(bundle[path] for path in LOCAL_CONTRACT_CONTENT_FILES)
    missing_snippets = [
        snippet
        for snippet in CONCRETE_CONTRACT_SNIPPETS
        if snippet not in local_contract_text
    ]
    assert not missing_snippets, (
        "source-linked handoff package must include local parser API contract content, "
        f"missing: {missing_snippets}"
    )


def test_cmm_parse_to_v2_and_back_to_legacy_roundtrip_shape():
    parser = CMMReportParser("REF01_2024-01-02_123.pdf", database=":memory:")
    parser.raw_text = ["dummy"]
    parser.blocks_text = [[["Header A"], [["X", 1.0, 0.1, -0.1, 0.0, 1.02, 0.02, 0.0]]]]

    parse_result = parser.parse_to_v2()

    assert parse_result.meta.plugin_id == "cmm"
    assert parse_result.report.reference == (parser.reference or "")
    assert len(parse_result.blocks) == 1
    assert parse_result.blocks[0].dimensions[0].axis_code == "X"

    legacy_blocks = parser.to_legacy_blocks(parse_result)
    assert legacy_blocks[0][1][0][0] == "X"


def test_llm_plugin_factory_scaffold_contains_required_entrypoints():
    scaffold = build_plugin_scaffold()

    assert "ParseResultV2" in scaffold.analysis_prompt_template
    assert "inside the existing parser-plugin contract" in scaffold.analysis_prompt_template
    assert "Runtime selection notes" in scaffold.analysis_prompt_template
    assert "Expected-results validation notes" in scaffold.analysis_prompt_template
    assert "open_report" in scaffold.plugin_template
    assert "split_text_to_blocks" in scaffold.plugin_template
    assert "parse_to_v2" in scaffold.plugin_template
    assert "to_legacy_blocks" in scaffold.plugin_template
    assert "supported_locales" in scaffold.plugin_template
    assert "priority" in scaffold.plugin_template
    assert "probe_result = {{CLASS_NAME}}.probe" in scaffold.test_template
    assert "legacy_blocks = parser.to_legacy_blocks(parse_result)" in scaffold.test_template
    assert "semantic_probe_not_configured" in scaffold.plugin_template
    assert "TODO_REPLACE_WITH_MEASUREMENT_ROW_REGEX" in scaffold.plugin_template
    assert "missing_template_markers" in scaffold.plugin_template


def test_llm_plugin_workspace_bundle_contains_install_and_validation_guidance():
    bundle = build_plugin_workspace_bundle(plugin_id="supplier_alpha", source_format="pdf")
    manifest = json.loads(bundle["handoff_manifest.json"])

    assert "python scripts/validate_parser_plugins.py" in bundle["README.md"]
    assert default_external_plugin_dir_display() in bundle["README.md"]
    assert "sample_report_01.pdf" in bundle["expected_results_template.csv"]
    assert "generated_plugin.py" in bundle["README.md"]
    assert "artifacts/README.md" in bundle
    assert "NON_TECHNICAL_STEPS.md" in bundle
    assert "contracts/00_read_this_first.md" in bundle
    assert "contracts/01_parser_api_contract.md" in bundle
    assert "contracts/03_sqlite_persistence_contract.md" in bundle
    assert "contracts/07_privacy_redaction_checklist.md" in bundle
    assert "reference/contract_snippets.md" in bundle
    assert "prompts/microtasks/01_template_analysis.md" in bundle
    assert "prompts/microtasks/06_repair_failed_checks.md" in bundle
    assert manifest["plugin_id"] == "supplier_alpha"
    assert manifest["source_format"] == "pdf"
    assert manifest["full_prompt_order"] == [
        "prompts/01_analysis_prompt.md",
        "prompts/02_implementation_prompt.md",
    ]
    assert manifest["microtask_prompt_order"] == PYTHON_MICROTASK_PROMPT_ORDER
    assert manifest["prompt_files"] == [
        "prompts/01_analysis_prompt.md",
        "prompts/02_implementation_prompt.md",
        *PYTHON_MICROTASK_PROMPT_ORDER,
    ]
    assert "contracts/07_privacy_redaction_checklist.md" in manifest["contract_files"]
    assert manifest["runtime_contract"]["plugin_must_write_sqlite"] is False
    assert manifest["runtime_contract"]["strict_selection_min_confidence"] == 80
    assert "PluginManifest" in bundle["reference/contract_snippets.md"]
    assert "ProbeResult" in bundle["reference/contract_snippets.md"]
    assert "ParseResultV2" in bundle["reference/contract_snippets.md"]
    assert "sample_file,reference,report_date" in bundle["reference/contract_snippets.md"]
    assert "Metroliza owns database writes" in bundle["contracts/00_read_this_first.md"]
    assert "Strict matching requires confidence >= 80" in bundle["contracts/02_runtime_selection_contract.md"]
    assert "every parsed measurement row" in bundle["contracts/04_expected_results_contract.md"]


def test_llm_plugin_scaffold_source_links_use_the_pinned_docs_ref():
    bundle = build_plugin_workspace_bundle(plugin_id="supplier_alpha", source_format="pdf")
    references = bundle["contracts/06_github_references.md"]
    linked_paths = (
        "src/metroliza/parsing/parser_plugin_contracts.py",
        "src/metroliza/parsing/base_report_parser.py",
        "src/metroliza/parsing/report_parser_factory.py",
        "src/metroliza/parsing/parser_plugin_validation.py",
        "src/metroliza/parsing/declarative_parser_profiles.py",
        "docs/parser_plugins/parser_plugin_specification.md",
    )

    expected_links = [
        f"{GITHUB_REPOSITORY_BASE_URL}/blob/{current_release_docs_ref()}/{path}"
        for path in linked_paths
    ]
    for link in expected_links:
        assert link in references
    assert "github.com/hexafe/metroliza/blob/rc2/" not in references


def test_llm_plugin_workspace_bundle_is_not_only_source_path_references():
    bundle = build_plugin_workspace_bundle(plugin_id="supplier_alpha", source_format="pdf")

    assert "src/metroliza/parsing/parser_plugin_contracts.py" in bundle[
        "contracts/06_github_references.md"
    ]
    _assert_package_has_local_contract_content(bundle)

    broken_bundle = dict(bundle)
    for path in LOCAL_CONTRACT_CONTENT_FILES:
        broken_bundle[path] = "# See `src/metroliza/parsing/parser_plugin_contracts.py`.\n"

    try:
        _assert_package_has_local_contract_content(broken_bundle)
    except AssertionError as exc:
        assert "local parser API contract content" in str(exc)
    else:  # pragma: no cover - proves this regression guard is active
        raise AssertionError("Expected source-only handoff package to fail contract completeness check")


def test_llm_plugin_workspace_bundle_includes_small_step_by_step_microtasks():
    bundle = build_plugin_workspace_bundle(plugin_id="supplier_alpha", source_format="pdf")
    manifest = json.loads(bundle["handoff_manifest.json"])
    non_technical_steps = bundle["NON_TECHNICAL_STEPS.md"]

    assert manifest["microtask_prompt_order"] == PYTHON_MICROTASK_PROMPT_ORDER
    assert "## Prepare the package" in non_technical_steps
    assert "## Run the LLM in small tasks" in non_technical_steps
    assert "1. Put 3-5 reports" in non_technical_steps
    assert "1. Send `prompts/microtasks/01_template_analysis.md`" in non_technical_steps
    assert "Continue one prompt at a time" in non_technical_steps
    assert "Only paste complete returned file contents" in non_technical_steps

    for index, prompt_path in enumerate(PYTHON_MICROTASK_PROMPT_ORDER, start=1):
        prompt = bundle[prompt_path]
        nonblank_lines = [line for line in prompt.splitlines() if line.strip()]
        assert prompt.startswith(f"# Task {index} - ")
        assert "Return" in prompt
        assert len(nonblank_lines) <= 18


def test_declarative_handoff_manifest_is_self_contained(tmp_path):
    workspace = parser_profile_handoff.create_profile_handoff_workspace(
        plugin_id="supplier_alpha",
        display_name="Supplier Alpha",
        source_format="csv",
        output_dir=tmp_path / "handoff",
    )

    manifest = _load_handoff_manifest(workspace)
    report = parser_profile_handoff.validate_handoff_workspace(workspace.root)

    assert report.passed
    assert type(manifest["schema_version"]) is int and manifest["schema_version"] == 1
    assert manifest["package_type"] == "declarative_profile"
    assert manifest["allowed_outputs"] == ["profile.yaml"]
    assert manifest["installation_path"].endswith("/profiles/approved/supplier_alpha/profile.yaml")
    assert manifest["full_prompt_order"] == []
    assert manifest["prompt_files"] == DECLARATIVE_MICROTASK_PROMPT_ORDER
    assert manifest["microtask_prompt_order"] == DECLARATIVE_MICROTASK_PROMPT_ORDER
    assert (workspace.root / "contracts" / "07_privacy_redaction_checklist.md").exists()


@pytest.mark.parametrize(
    "schema_version", [True, 1.0, "1", 2], ids=("boolean", "float", "string", "unsupported_integer"),
)
def test_handoff_integrity_rejects_unsupported_manifest_schema_version(tmp_path, schema_version):
    workspace = parser_profile_handoff.create_profile_handoff_workspace(
        plugin_id="supplier_alpha",
        display_name="Supplier Alpha",
        source_format="csv",
        output_dir=tmp_path / "handoff",
    )
    manifest = _load_handoff_manifest(workspace)
    manifest["schema_version"] = schema_version
    _write_handoff_manifest(workspace, manifest)

    report = parser_profile_handoff.validate_handoff_workspace(workspace.root)

    assert not report.passed
    failed_check, = (check for check in report.checks if not check.passed)
    assert failed_check.name == "manifest_schema_version"
    assert "expected schema_version=1" in failed_check.detail


def test_handoff_integrity_rejects_stale_or_missing_microtask_prompt_entries(tmp_path):
    workspace = parser_profile_handoff.create_profile_handoff_workspace(
        plugin_id="supplier_alpha",
        display_name="Supplier Alpha",
        source_format="csv",
        output_dir=tmp_path / "handoff",
    )
    manifest = _load_handoff_manifest(workspace)
    manifest["microtask_prompt_order"] = [
        "prompts/01_identify_template_markers.md",
        "prompts/02_map_report_fields.md",
    ]
    _write_handoff_manifest(workspace, manifest)

    report = parser_profile_handoff.validate_handoff_workspace(workspace.root)
    check = _integrity_check(report, "manifest_microtask_prompt_order")

    assert not report.passed
    assert not check.passed
    assert "prompts/02_extract_report_identity.md" in check.detail
    assert "prompts/02_map_report_fields.md" in check.detail


def test_handoff_integrity_rejects_prompt_files_that_omit_generated_prompt(tmp_path):
    workspace = parser_profile_handoff.create_profile_handoff_workspace(
        plugin_id="supplier_alpha",
        display_name="Supplier Alpha",
        source_format="csv",
        output_dir=tmp_path / "handoff",
    )
    manifest = _load_handoff_manifest(workspace)
    manifest["prompt_files"] = [
        path
        for path in manifest["prompt_files"]
        if path != "prompts/03_extract_measurement_rows.md"
    ]
    _write_handoff_manifest(workspace, manifest)

    report = parser_profile_handoff.validate_handoff_workspace(workspace.root)
    check = _integrity_check(report, "manifest_prompt_files_match_workspace")

    assert not report.passed
    assert not check.passed
    assert "prompts/03_extract_measurement_rows.md" in check.detail


def test_handoff_integrity_rejects_bad_manifest_json(tmp_path):
    workspace = parser_profile_handoff.create_profile_handoff_workspace(
        plugin_id="supplier_alpha",
        display_name="Supplier Alpha",
        source_format="csv",
        output_dir=tmp_path / "handoff",
    )
    (workspace.root / "handoff_manifest.json").write_text("{bad json\n", encoding="utf-8")

    report = parser_profile_handoff.validate_handoff_workspace(workspace.root)
    check = _integrity_check(report, "manifest_json_readable")

    assert not report.passed
    assert not check.passed


def test_handoff_integrity_rejects_missing_manifest_referenced_file(tmp_path):
    workspace = parser_profile_handoff.create_profile_handoff_workspace(
        plugin_id="supplier_alpha",
        display_name="Supplier Alpha",
        source_format="csv",
        output_dir=tmp_path / "handoff",
    )
    missing_prompt = workspace.root / "prompts" / "04_define_normalization.md"
    missing_prompt.unlink()

    report = parser_profile_handoff.validate_handoff_workspace(workspace.root)
    check = _integrity_check(report, "manifest_referenced_files_exist")

    assert not report.passed
    assert not check.passed
    assert "prompts/04_define_normalization.md" in check.detail


def test_write_plugin_workspace_writes_bundle_files(tmp_path):
    output_dir = tmp_path / "workspace"

    result = write_plugin_workspace(output_dir, plugin_id="supplier_alpha", source_format="csv")

    assert result.output_dir == output_dir
    assert (output_dir / "README.md").exists()
    assert (output_dir / "prompts" / "01_analysis_prompt.md").exists()
    assert (output_dir / "prompts" / "microtasks" / "01_template_analysis.md").exists()
    assert (output_dir / "contracts" / "01_parser_api_contract.md").exists()
    assert (output_dir / "reference" / "contract_snippets.md").exists()
    assert (output_dir / "handoff_manifest.json").exists()
    assert (output_dir / "tests" / "test_generated_plugin.py").exists()
    assert (output_dir / "artifacts" / "README.md").read_text(encoding="utf-8").strip()


def test_write_plugin_workspace_rejects_non_empty_directory_without_overwrite(tmp_path):
    output_dir = tmp_path / "workspace"
    output_dir.mkdir()
    (output_dir / "placeholder.txt").write_text("existing\n", encoding="utf-8")

    try:
        write_plugin_workspace(output_dir, plugin_id="supplier_alpha")
    except FileExistsError as exc:
        assert str(output_dir) in str(exc)
    else:  # pragma: no cover - defensive assertion branch
        raise AssertionError("Expected FileExistsError for non-empty workspace output directory")
