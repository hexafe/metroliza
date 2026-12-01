"""Persist protected local export option profiles without source or output bindings."""

from dataclasses import asdict, dataclass, fields, replace
from hashlib import sha256
import json
from pathlib import Path
from unicodedata import category, normalize

from PyQt6.QtCore import QIODeviceBase, QSaveFile, QSettings

from metroliza.exporting.contracts import ExportOptions, validate_export_options
from metroliza.exporting.export_preset_utils import get_export_preset_ids
from metroliza.shared.local_app_paths import local_metroliza_directory


_PROFILE_GROUP_PREFIX = "export_options_v"
_PROFILE_GROUP = f"{_PROFILE_GROUP_PREFIX}1"
_PROFILE_FORMAT = "metroliza-reports-export-profile"
_PROFILE_VERSION = 1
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
        if self.base_preset not in get_export_preset_ids():
            raise ValueError("Unknown base export preset.")
        if any(type(value) is not bool for value in (
            self.hide_ok_results, self.local_html, self.google_sheets, self.industrial_context,
        )):
            raise ValueError("Invalid saved output choices.")
        if (type(self.violin_plot_min_samplesize) is not int or self.violin_plot_min_samplesize < 2
                or type(self.summary_plot_scale) is not int or self.summary_plot_scale < 0):
            raise ValueError("Invalid saved chart limits.")
        validate_export_options(ExportOptions(preset=self.base_preset, **self.chart_options()))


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
        profile.validate()
    except (TypeError, ValueError) as exc:
        raise ValueError("The export profile contains invalid settings.") from exc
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
    if not path.is_file():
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
    if (not isinstance(document, dict) or document.keys() != {"format", "version", "profile"}
            or document["format"] != _PROFILE_FORMAT):
        raise ValueError("Expected a Metroliza Reports export profile document.")
    if type(document["version"]) is not int or document["version"] != _PROFILE_VERSION:
        raise ValueError("Unsupported export profile version. Use a compatible Metroliza version.")
    profile_fields = document["profile"]
    if not isinstance(profile_fields, dict) or profile_fields.keys() != {field.name for field in fields(ExportOptionProfile)}:
        raise ValueError("The export profile must contain all and only the supported settings.")
    return _portable_profile(ExportOptionProfile(**profile_fields))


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


class ExportOptionProfiles:
    def __init__(self, path=None):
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
        if any(group != _PROFILE_GROUP and group.startswith(_PROFILE_GROUP_PREFIX)
               for group in settings.childGroups()):
            warnings.append("Some export profiles use an unsupported version. Open them with a compatible Metroliza version.")
        settings.beginGroup(_PROFILE_GROUP)
        profiles = []
        keys = settings.childKeys()
        for key in keys:
            try:
                raw = settings.value(key, "", type=str)
                if len(raw) > _MAX_PROFILE_BYTES:
                    continue
                profile = ExportOptionProfile(**json.loads(raw))
                profile.validate()
                if profile.profile_id == key:
                    profiles.append(profile)
            except (TypeError, ValueError, RecursionError):
                continue
        if len(profiles) != len(keys):
            warnings.append("Some saved export profiles are invalid. Recreate them with Save options as…")
        return sorted(profiles, key=lambda profile: profile.name.casefold()), tuple(warnings)

    def save(self, profile):
        profile.validate()
        raw = json.dumps(asdict(profile), ensure_ascii=False)
        self.path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        settings = self._settings()
        if settings.status() != QSettings.Status.NoError:
            raise OSError("Could not read the existing export profiles.")
        settings.beginGroup(_PROFILE_GROUP)
        key = profile.profile_id
        previous = settings.value(key)
        settings.setValue(key, raw)
        settings.sync()
        if settings.status() != QSettings.Status.NoError:
            if previous is None:
                settings.remove(key)
            else:
                settings.setValue(key, previous)
            raise OSError("Could not save the export option profile.")
