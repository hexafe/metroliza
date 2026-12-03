"""Helpers for Google export stage/status and conversion metadata shaping."""

from __future__ import annotations

from metroliza.exporting.google_drive_export import GoogleDriveOAuthSupportMissing


_GOOGLE_STAGE_LABELS = {
    "generating": "Google export stage: generating workbook",
    "uploading": "Google export stage: uploading",
    "converting": "Google export stage: converting",
    "validating": "Google export stage: validating",
    "completed": "Google export stage: completed",
    "fallback": "Google export stage: fallback",
}


def build_google_stage_message(stage: str, detail: str = "") -> str | None:
    """Build the user-facing stage message line for Google conversion progress."""

    base = _GOOGLE_STAGE_LABELS.get(stage)
    if not base:
        return None

    normalized_detail = str(detail).strip()
    if stage == "fallback" and normalized_detail:
        lowered = normalized_detail.lower()
        if "timed out" in lowered or "timeout" in lowered:
            normalized_detail = f"timeout: {normalized_detail}"
        elif "auth" in lowered or "token" in lowered or "permission" in lowered:
            normalized_detail = f"authentication: {normalized_detail}"
        elif "network" in lowered or "tempor" in lowered or "unreachable" in lowered:
            normalized_detail = f"network: {normalized_detail}"

    if normalized_detail:
        return f"{base} ({normalized_detail})"
    return base


def build_google_conversion_metadata(conversion) -> dict:
    """Build completion metadata payload from a conversion result object."""

    return {
        "converted_file_id": conversion.file_id,
        "converted_url": conversion.web_url,
        "local_xlsx_path": conversion.local_xlsx_path,
        "fallback_message": conversion.fallback_message,
        "conversion_warnings": list(conversion.warnings),
        "conversion_warning_details": list(getattr(conversion, "warning_details", ())),
        "converted_tab_titles": list(getattr(conversion, "converted_tab_titles", ())),
    }


def build_google_fallback_metadata(*, excel_file: str, error: Exception) -> dict:
    """Build completion metadata payload for local-xlsx fallback after conversion error."""

    error_text = str(error).strip()
    reason = "unknown"
    lowered = error_text.lower()
    if "timed out" in lowered or "timeout" in lowered:
        reason = "timeout"
    elif "auth" in lowered or "token" in lowered or "permission" in lowered:
        reason = "authentication"
    elif "network" in lowered or "tempor" in lowered or "unreachable" in lowered:
        reason = "network"

    suffix = f" ({reason}: {error_text})" if error_text else ""
    metadata = {
        "fallback_reason": reason,
        "fallback_message": f"Google export failed; using local .xlsx fallback: {excel_file}{suffix}",
        "conversion_warnings": [error_text] if error_text else [],
    }
    if isinstance(error, GoogleDriveOAuthSupportMissing):
        metadata["google_oauth_support_guidance"] = error_text
    return metadata
