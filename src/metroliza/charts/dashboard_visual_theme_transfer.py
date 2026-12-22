"""Transfer a single dashboard visual theme as a versioned JSON document."""

from collections.abc import Mapping
import json
import os
from pathlib import Path
import re
from typing import Any

from metroliza.charts.dashboard_visual_options import (
    dashboard_visual_palette_presets,
    dashboard_visual_swatch_palette,
    normalize_dashboard_visual_settings,
)
from metroliza.shared.path_checks import path_is_file
from metroliza.shared.staging_directories import staging_directory
from metroliza.shared.sqlite_snapshot import SQLiteSnapshotPublicationError, atomic_publish_no_replace

_FORMAT = "metroliza-dashboard-visual-theme"
_VERSION = 1
_MAX_THEME_BYTES = 16 * 1024
_V1_VISUAL_FIELDS = (
    "preset",
    "recipe",
    "palette_preset",
    "palette_mode",
    "palette",
    "anchor_color",
    "gradient_spread",
    "distinguish",
    "marker_size",
    "population_baseline",
    "comparison_focus",
    "stat_lines",
    "reference_lines",
)
_V1_OPACITY_KEYS = {
    "default", "histogram", "grouped_histogram", "distribution", "iqr", "scatter", "trend", "model_curve",
}
_V1_ROLE_FIELDS = {
    "opacity", "marker_size", "marker_symbol", "outline_width", "outline_color_mode", "outline_color",
}
_V1_REFERENCE_FIELDS = {"color", "dash", "width", "opacity"}
_V1_REFERENCE_DASHES = {"solid", "dash", "dot", "dashdot"}
_HEX_COLOR = re.compile(r"#(?:[0-9a-f]{3}|[0-9a-f]{6})")
_INVALID_SETTINGS = "The dashboard visual theme contains invalid or unsupported settings."


def _portable_visuals(settings: Mapping[str, Any]) -> dict[str, Any]:
    portable = {key: settings[key] for key in _V1_VISUAL_FIELDS}
    for role, fields in (
        ("population_baseline", _V1_ROLE_FIELDS | {"color", "draw_first"}),
        ("comparison_focus", _V1_ROLE_FIELDS),
    ):
        style = {key: value for key, value in portable[role].items() if key in fields}
        if "opacity" in style:
            opacity = style.pop("opacity")
            supported = {key: value for key, value in opacity.items() if key in _V1_OPACITY_KEYS}
            if supported:
                style["opacity"] = supported
        portable[role] = style
    portable["reference_lines"] = {
        key: {
            field: value
            for field, value in settings["reference_lines"][key].items()
            if field in _V1_REFERENCE_FIELDS
        }
        for key in ("lsl", "usl", "nominal")
    }
    portable["stat_lines"] = {
        key: settings["stat_lines"][key]
        for key in ("accent_by_stat", "width", "global_color", "opacity")
        if key in settings["stat_lines"]
    }
    if "marker_opacity" in settings:
        portable["marker_opacity"] = settings["marker_opacity"]
    return portable


def _unique_json_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("The dashboard visual theme contains a duplicate JSON field.")
    return result


def _same_visual_values(value: Any, normalized: Any) -> bool:
    if isinstance(normalized, dict):
        return (
            isinstance(value, dict)
            and value.keys() == normalized.keys()
            and all(_same_visual_values(value[key], item) for key, item in normalized.items())
        )
    if isinstance(normalized, list):
        return (
            isinstance(value, list)
            and len(value) == len(normalized)
            and all(_same_visual_values(item, expected) for item, expected in zip(value, normalized))
        )
    if isinstance(value, bool) or isinstance(normalized, bool):
        return value is normalized
    return value == normalized


def _validate_dialog_styles(settings: Mapping[str, Any]) -> None:
    references = settings["reference_lines"].values()
    colors = [settings["anchor_color"], *settings["palette"]]
    if "global_color" in settings["stat_lines"]:
        colors.append(settings["stat_lines"]["global_color"])
    colors.extend(style["color"] for style in references)
    for role in ("population_baseline", "comparison_focus"):
        colors.extend(
            settings[role][key] for key in ("color", "outline_color") if key in settings[role]
        )
    if not all(_HEX_COLOR.fullmatch(color) for color in colors):
        raise ValueError(_INVALID_SETTINGS)
    if any(style["dash"] not in _V1_REFERENCE_DASHES for style in references):
        raise ValueError(_INVALID_SETTINGS)
    # These two dialog controls hold two decimals. Reference widths are also
    # kept separately at their original precision by the dialog.
    for number in (settings["marker_size"], settings["stat_lines"]["width"]):
        if round(number, 2) != number:
            raise ValueError(_INVALID_SETTINGS)


def _apply_portable_palette(settings: dict[str, Any]) -> dict[str, Any]:
    palette = settings["palette"]
    if palette == dashboard_visual_swatch_palette(settings, count=len(palette)):
        return settings
    if settings["preset"] == "auto":
        raise ValueError("The dashboard visual theme swatches do not match Metroliza's automatic palette.")
    preset = dashboard_visual_palette_presets().get(settings["palette_preset"], {})
    if settings["palette_mode"] != "fixed" and preset.get("kind") not in {"sequential", "diverging"}:
        raise ValueError("The dashboard visual theme swatches do not match its generated gradient.")
    # Named sequential/diverging palettes also render from a fixed color
    # sequence, including when a gradient mode is selected in the dialog.
    return normalize_dashboard_visual_settings({
        **settings,
        "preset": "custom",
        "recipe": "custom",
        "palette_preset": "custom",
        "palette_mode": "fixed",
    })


def _validated_visuals(settings: Any) -> dict[str, Any]:
    if not isinstance(settings, dict) or settings.keys() - {"marker_opacity"} != set(_V1_VISUAL_FIELDS):
        raise ValueError(_INVALID_SETTINGS)
    # Validate explicit swatches independently of the current recipe's defaults.
    try:
        normalized = normalize_dashboard_visual_settings(settings)
        palette = normalize_dashboard_visual_settings({"palette": settings["palette"]})["palette"]
    except (OverflowError, RecursionError) as exc:
        raise ValueError(_INVALID_SETTINGS) from exc
    canonical = _portable_visuals(normalized)
    canonical["palette"] = palette
    if not _same_visual_values(settings, canonical):
        raise ValueError(_INVALID_SETTINGS)
    if normalized["recipe"] == "distinct" or (
        normalized["recipe"] == "custom" and normalized["preset"] != "custom"
    ):
        raise ValueError(_INVALID_SETTINGS)
    normalized["palette"] = palette
    _validate_dialog_styles(normalized)
    return _apply_portable_palette(normalized)


def read_dashboard_visual_theme(path: str | Path) -> dict[str, Any]:
    """Validate a portable document, then return normalized dialog settings."""

    path = Path(path)
    if not path_is_file(path):
        raise OSError("Choose a regular dashboard visual theme file.")
    with path.open("rb") as source:
        raw = source.read(_MAX_THEME_BYTES + 1)
    if len(raw) > _MAX_THEME_BYTES:
        raise ValueError("The dashboard visual theme exceeds the 16 KiB limit.")
    try:
        document = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_json_object)
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("The dashboard visual theme must contain valid UTF-8 JSON.") from exc
    if (
        not isinstance(document, dict)
        or document.keys() != {"format", "version", "settings"}
        or document["format"] != _FORMAT
    ):
        raise ValueError("Expected a Metroliza dashboard visual theme document.")
    if type(document["version"]) is not int or document["version"] != _VERSION:
        raise ValueError("Unsupported dashboard visual theme version.")
    return _validated_visuals(document["settings"])


def write_dashboard_visual_theme(path: str | Path, settings: Mapping[str, Any]) -> None:
    """Publish a complete theme file at a new filename."""

    path = Path(path)
    portable = _portable_visuals(normalize_dashboard_visual_settings(settings))
    # Removing a role's dataset-specific keys can leave it empty. Apply the
    # same role defaults the receiver would use before serializing.
    normalized = normalize_dashboard_visual_settings(portable)
    portable = _portable_visuals(normalized)
    portable["palette"] = dashboard_visual_swatch_palette(normalized, count=len(portable["palette"]))
    _validated_visuals(portable)
    payload = {"format": _FORMAT, "version": _VERSION, "settings": portable}
    raw = json.dumps(payload, indent=2, sort_keys=True, allow_nan=False).encode("utf-8") + b"\n"
    if len(raw) > _MAX_THEME_BYTES:
        raise ValueError("The dashboard visual theme exceeds the 16 KiB limit.")
    with staging_directory(path.parent, prefix=".metroliza-theme-") as staging:
        temporary = Path(staging) / "theme.json"
        temporary.write_bytes(raw)
        try:
            atomic_publish_no_replace(temporary, path, platform=os.name)
        except SQLiteSnapshotPublicationError as exc:
            raise OSError("The theme file could not be published at the chosen destination.") from exc
