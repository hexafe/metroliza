"""Persist protected local export option profiles without source or output bindings."""

from dataclasses import asdict, dataclass, fields, replace
from hashlib import sha256
import json
from pathlib import Path
import re
from unicodedata import category, normalize

from PyQt6.QtCore import QIODeviceBase, QSaveFile, QSettings

from metroliza.exporting.contracts import ExportOptions, validate_export_options
from metroliza.exporting.export_preset_utils import get_export_preset_ids
from metroliza.shared.local_app_paths import local_metroliza_directory
from metroliza.shared.path_checks import path_is_file
from metroliza.shared.staging_directories import INHERITING_PRIVATE_MODE


_PROFILE_GROUP_PREFIX = "export_options_v"
_PROFILE_FORMAT = "metroliza-reports-export-profile"
_PROFILE_VERSION = 2
_PROFILE_GROUP = f"{_PROFILE_GROUP_PREFIX}{_PROFILE_VERSION}"
_SUPPORTED_GROUPS = {f"{_PROFILE_GROUP_PREFIX}{version}": version for version in range(1, _PROFILE_VERSION + 1)}
_MAX_PROFILE_BYTES = 16_384


@dataclass(frozen=True)
class ExportOptionProfile:
    name: str
    base_preset: str
    export_type: str
    sorting_parameter: str
    violin_plot_min_samplesize: int
    summary_plot_scale: int
    hide_ok_results: bool
    local_html: bool
    google_sheets: bool
    industrial_context: bool
    grouping_columns: tuple[str, ...] = ()

    @property
    def profile_id(self):
        return "saved:" + sha256(self.name.casefold().encode("utf-8")).hexdigest()

    def chart_options(self):
        return {
            "export_type": self.export_type,
            "sorting_parameter": self.sorting_parameter,
            "violin_plot_min_samplesize": self.violin_plot_min_samplesize,
            "summary_plot_scale": self.summary_plot_scale,
            "hide_ok_results": self.hide_ok_results,
        }

    def validate(self):
        if not isinstance(self.name, str) or not 1 <= len(self.name.strip()) <= 80:
            raise ValueError("Use a name between 1 and 80 characters.")
        invalid = self._invalid_fields()
        if invalid:
            raise ValueError("The export profile contains invalid settings for " + ", ".join(invalid) + ".")

    def _invalid_fields(self):
        invalid = []
        if self.base_preset not in get_export_preset_ids():
            invalid.append("base_preset")
        for key in ("hide_ok_results", "local_html", "google_sheets", "industrial_context"):
            if type(getattr(self, key)) is not bool:
                invalid.append(key)
        for key, minimum in (("violin_plot_min_samplesize", 2), ("summary_plot_scale", 0)):
            value = getattr(self, key)
            if type(value) is not int or value < minimum:
                invalid.append(key)
        if (type(self.grouping_columns) is not tuple
                or any(not _identifier(column) for column in self.grouping_columns)):
            invalid.append("grouping_columns")
        for key in ("export_type", "sorting_parameter"):
            try:
                validate_export_options(ExportOptions(**{key: getattr(self, key)}))
            except ValueError:
                invalid.append(key)
        return invalid


def _identifier(value):
    return isinstance(value, str) and re.fullmatch(r"[a-zA-Z_][a-zA-Z_0-9]{0,63}", value)


def _unknown_options(extra):
    return tuple(
        f"Unknown option {name if _identifier(name) else f'#{index}'}."
        for index, name in enumerate(sorted(extra), 1)
    )


class UnsupportedProfileOptions(ValueError):
    """The supported portion is only for explaining conflicts, never for persistence."""

    def __init__(self, profile, extra):
        self.profile = profile
        self.diagnostics = _unknown_options(extra)
        super().__init__("The export profile must contain only supported settings. " + " ".join(self.diagnostics))


def _v1_to_v2(values):
    # Version 1 never owned grouping. An empty tuple preserves the current grouping.
    return {**values, "grouping_columns": []}


_MIGRATIONS = {1: _v1_to_v2}
_PROFILE_FIELDS = frozenset(field.name for field in fields(ExportOptionProfile))
_V1_FIELDS = frozenset({
    "name", "base_preset", "export_type", "sorting_parameter", "violin_plot_min_samplesize",
    "summary_plot_scale", "hide_ok_results", "local_html", "google_sheets", "industrial_context",
})


def _require_version(version):
    if type(version) is not int or not 1 <= version <= _PROFILE_VERSION:
        if type(version) is int and version > _PROFILE_VERSION:
            raise ValueError(
                f"Unsupported export profile version {version}. This build supports up to version "
                f"{_PROFILE_VERSION}. Open it in a newer Metroliza version. Nothing was applied."
            )
        raise ValueError("Unsupported export profile version. Use a compatible Metroliza version.")


def _decode_profile(values, version, *, portable=False):
    _require_version(version)
    expected = _V1_FIELDS if version == 1 else _PROFILE_FIELDS
    if not isinstance(values, dict):
        raise ValueError("The export profile must contain all supported settings.")
    extra = values.keys() - expected
    missing = expected - values.keys()
    if missing:
        raise ValueError(f"Missing export settings: {', '.join(sorted(missing))}. " + " ".join(_unknown_options(extra)))
    values = {key: values[key] for key in expected}
    while version < _PROFILE_VERSION:
        values = _MIGRATIONS[version](values)
        version += 1
    if type(values["grouping_columns"]) is list:
        values["grouping_columns"] = tuple(values["grouping_columns"])
    profile = ExportOptionProfile(**values)
    try:
        if portable:
            profile = _portable_profile(profile)
        else:
            profile.validate()
    except ValueError as exc:
        raise ValueError(" ".join((str(exc), *_unknown_options(extra)))) from exc
    if extra:
        raise UnsupportedProfileOptions(profile, extra)
    return profile


class _DuplicateProfileField(ValueError):
    """The portable document repeats a member."""


def _unique_json_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise _DuplicateProfileField("The export profile contains a duplicate JSON field.")
    return result


def _portable_profile(profile):
    name = profile.name
    if not isinstance(name, str) or name != name.strip() or any(
        category(char) in {"Cc", "Zl", "Zp"}
        or "\u202a" <= char <= "\u202e" or "\u2066" <= char <= "\u2069"
        for char in name
    ):
        raise ValueError("The export profile contains an invalid name.")
    try:
        name.encode("utf-8")
        profile = replace(profile, name=normalize("NFC", name))
    except UnicodeError as exc:
        raise ValueError("The export profile contains an invalid name.") from exc
    profile.validate()
    return profile


def match_imported_export_profile_name(profile, saved_profiles):
    """Retain the stored name and ID when a portable import matches one saved profile."""
    key = normalize("NFC", profile.name).casefold()
    matches = [saved for saved in saved_profiles if normalize("NFC", saved.name).casefold() == key]
    if len(matches) > 1:
        raise ValueError("More than one saved export profile matches this name. Rename the incoming profile and retry.")
    if matches:
        return replace(profile, name=matches[0].name)
    return profile


def read_export_option_profile(path):
    path = Path(path)
    if not path_is_file(path):
        raise OSError("Choose a regular export profile file.")
    with path.open("rb") as source:
        raw = source.read(_MAX_PROFILE_BYTES + 1)
    if len(raw) > _MAX_PROFILE_BYTES:
        raise ValueError("The export profile exceeds the 16 KiB limit.")
    try:
        document = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_json_object)
    except _DuplicateProfileField:
        raise
    except (ValueError, RecursionError) as exc:
        raise ValueError("The export profile must contain valid UTF-8 JSON.") from exc
    if not isinstance(document, dict) or document.get("format") != _PROFILE_FORMAT:
        raise ValueError("Expected a Metroliza Reports export profile document.")
    _require_version(document.get("version"))
    if document.keys() != {"format", "version", "profile"}:
        raise ValueError("Expected a Metroliza Reports export profile document.")
    return _decode_profile(document["profile"], document["version"], portable=True)


def write_export_option_profile(path, profile):
    profile = _portable_profile(profile)
    raw = json.dumps(
        {"format": _PROFILE_FORMAT, "version": _PROFILE_VERSION, "profile": asdict(profile)},
        ensure_ascii=False, indent=2,
    ).encode("utf-8") + b"\n"
    if len(raw) > _MAX_PROFILE_BYTES:
        raise ValueError("The export profile exceeds the 16 KiB limit.")
    output = QSaveFile(str(path))
    output.setDirectWriteFallback(False)
    if not output.open(QIODeviceBase.OpenModeFlag.WriteOnly):
        raise OSError("Could not open the export profile file for writing.")
    if output.write(raw) != len(raw):
        output.cancelWriting()
        raise OSError("Could not write the export profile file.")
    if not output.commit():
        raise OSError("Could not save the export profile file.")


def _unsupported_groups(settings):
    return [group for group in settings.childGroups()
            if group.startswith(_PROFILE_GROUP_PREFIX) and group not in _SUPPORTED_GROUPS]


class ExportOptionProfiles:
    def __init__(self, path=None, *, workspace_context=None):
        self.workspace_context = workspace_context
        self.path = Path(path) if path is not None else local_metroliza_directory() / "profiles" / "reports-export.ini"

    def _settings(self):
        settings = QSettings(str(self.path), QSettings.Format.IniFormat)
        settings.sync()
        return settings

    def load(self):
        profiles, _warnings = self.load_with_diagnostics()
        return profiles

    def load_with_diagnostics(self):
        """Load supported profiles and report any omitted settings without exposing their contents."""
        settings = self._settings()
        if settings.status() != QSettings.Status.NoError:
            return [], ("Could not read saved export profiles. Check access to your local Metroliza settings.",)
        warnings = []
        unsupported = _unsupported_groups(settings)
        if unsupported:
            warnings.append("Some export profiles use an unsupported version. Open them with a compatible Metroliza version.")
        profiles = {}
        # A newer copy owns its key even if damaged. Never revive stale settings.
        for group, version in _SUPPORTED_GROUPS.items():
            settings.beginGroup(group)
            for key in settings.childKeys():
                profiles.pop(key, None)
                try:
                    profiles[key] = self._read_saved(settings, key, version)
                except UnsupportedProfileOptions as exc:
                    warnings.append("Skipped an incompatible export profile. " + " ".join(exc.diagnostics))
                except (TypeError, ValueError, RecursionError):
                    warnings.append("Some saved export profiles are invalid. Recreate them with Save options as…")
            settings.endGroup()
        for group in unsupported:
            settings.beginGroup(group)
            for key in settings.childKeys():
                profiles.pop(key, None)
            settings.endGroup()
        return sorted(profiles.values(), key=lambda profile: profile.name.casefold()), tuple(dict.fromkeys(warnings))

    @staticmethod
    def _read_saved(settings, key, version):
        raw = settings.value(key, "", type=str)
        if len(raw.encode("utf-8")) > _MAX_PROFILE_BYTES:
            raise ValueError("Invalid profile size.")
        profile = _decode_profile(json.loads(raw, object_pairs_hook=_unique_json_object), version)
        if profile.profile_id != key:
            raise ValueError("Invalid profile ID.")
        return profile

    def save(self, profile):
        profile.validate()
        raw = json.dumps(asdict(profile), ensure_ascii=False)
        if len(raw.encode("utf-8")) > _MAX_PROFILE_BYTES:
            raise ValueError("The export profile exceeds the 16 KiB limit.")
        self.path.parent.mkdir(parents=True, mode=INHERITING_PRIVATE_MODE, exist_ok=True)
        settings = self._settings()
        if settings.status() != QSettings.Status.NoError:
            raise OSError("Could not read the existing export profiles.")
        key = profile.profile_id
        if any(settings.contains(f"{group}/{key}") for group in _unsupported_groups(settings)):
            raise ValueError("A profile with this name uses an unsupported version. Save with another name.")
        settings.beginGroup(_PROFILE_GROUP)
        previous = settings.value(key)
        if previous == raw:
            return
        settings.setValue(key, raw)
        settings.sync()
        if settings.status() != QSettings.Status.NoError:
            if previous is None:
                settings.remove(key)
            else:
                settings.setValue(key, previous)
            raise OSError("Could not save the export option profile.")
        if self.workspace_context is not None:
            self.workspace_context.mark_preset_changed(stored=True)
