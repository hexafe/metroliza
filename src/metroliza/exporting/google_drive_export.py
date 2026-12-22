"""Google Drive upload + conversion helpers for Excel exports.

This module owns the full Drive export lifecycle used by reporting workflows:

* OAuth credential and token handling (`credentials.json` / `token.json`), including
  interactive authorization and refresh-token based renewal.
* Drive folder discovery/creation and size-routed multipart/resumable upload that
  converts local `.xlsx` files into Google Sheets.
* Error mapping and retry boundaries that classify failures into auth,
  quota/rate-limit, transient/network/server, and non-retryable response errors.

Retry behavior is intentionally narrow:

* OAuth refresh does not retry locally; network/HTTP failures are classified and
  delegated to callers via typed exceptions.
* Upload retries only for transient/quota/network classes, sleeping a fixed delay
  between attempts.

Callers should branch on `GoogleDriveAuthError`, `GoogleDriveQuotaError`,
`GoogleDriveTransientError`, and `GoogleDriveResponseError` to decide whether to
re-prompt users, back off, or fail fast.
"""

from __future__ import annotations

import json
import logging
import mimetypes
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from metroliza.shared.log_context import build_google_conversion_log_extra, get_operation_logger
from metroliza.shared.path_checks import path_exists, path_is_file
from metroliza.shared.runtime_backend_policy import is_frozen_runtime
from metroliza.shared.staging_directories import INHERITING_PRIVATE_MODE

GOOGLE_DRIVE_UPLOAD_URL = (
    "https://www.googleapis.com/upload/drive/v3/files"
    "?uploadType=multipart&fields=id,webViewLink,webContentLink"
)
GOOGLE_DRIVE_RESUMABLE_UPLOAD_URL = (
    "https://www.googleapis.com/upload/drive/v3/files"
    "?uploadType=resumable&fields=id,webViewLink,webContentLink"
)
GOOGLE_DRIVE_FILES_URL = "https://www.googleapis.com/drive/v3/files"
GOOGLE_SHEETS_SPREADSHEET_URL = "https://sheets.googleapis.com/v4/spreadsheets/{spreadsheet_id}"
GOOGLE_DRIVE_SCOPE = "https://www.googleapis.com/auth/drive.file"
GOOGLE_OAUTH_SCOPES = (GOOGLE_DRIVE_SCOPE,)
GOOGLE_DRIVE_REPORTS_FOLDER_NAME = "metroliza_reports"
GOOGLE_OAUTH_TOKEN_HOSTS = {"oauth2.googleapis.com", "accounts.google.com"}
GOOGLE_DRIVE_RESUMABLE_CHUNK_BYTES = 8 * 1024 * 1024
GOOGLE_DRIVE_RESUMABLE_THRESHOLD_BYTES = GOOGLE_DRIVE_RESUMABLE_CHUNK_BYTES
logger = get_operation_logger(logging.getLogger(__name__), "google_conversion")

_PERSISTED_TOKEN_FIELDS = frozenset(
    {
        "access_token",
        "refresh_token",
        "scopes",
        "scope",
        "token_type",
        "expires_at",
    }
)


class GoogleDriveExportError(RuntimeError):
    """Base exception for Google Drive export failures."""


class GoogleDriveAuthError(GoogleDriveExportError):
    """Authentication or authorization failure."""


class GoogleDriveOAuthSupportError(GoogleDriveAuthError):
    """The optional dependency for interactive sign-in could not be loaded."""

    def __init__(self, *, missing: bool, frozen: bool) -> None:
        problem = "is missing" if missing else "could not load"
        if frozen:
            guidance = "Use a Metroliza distribution with Google Sheets support to sign in."
        else:
            reinstall = "" if missing else " --force-reinstall"
            guidance = (
                "From the Metroliza source directory, run "
                f"python -m pip install -r requirements-google.txt{reinstall} in the app's Python environment, "
                "then retry Google Sheets export."
            )
        super().__init__(f"Google OAuth support {problem}. {guidance}")


class GoogleDriveQuotaError(GoogleDriveExportError):
    """API quota/rate-limit failure."""


class GoogleDriveTransientError(GoogleDriveExportError):
    """Retryable transient/network/server failure."""


class GoogleDriveResponseError(GoogleDriveExportError):
    """Unexpected response payload shape or non-retryable API failure."""


def _is_google_api_host(host: str) -> bool:
    """Return whether *host* is an approved Google API transport host."""

    return (
        host in GOOGLE_OAUTH_TOKEN_HOSTS
        or host == "googleapis.com"
        or host.endswith(".googleapis.com")
    )


def _urlopen_google_https(request: urllib.request.Request, *, timeout: float) -> Any:
    """Open a request only after enforcing the Google HTTPS transport boundary."""

    parsed = urllib.parse.urlparse(request.full_url)
    host = (parsed.hostname or "").lower()
    if (
        parsed.scheme.lower() != "https"
        or not _is_google_api_host(host)
        or parsed.username
        or parsed.password
        or parsed.fragment
    ):
        raise GoogleDriveResponseError(
            "Refusing Google API request outside the approved HTTPS transport boundary."
        )

    # B310 is guarded here: the URL was just restricted to HTTPS and approved Google API hosts.
    return urllib.request.urlopen(request, timeout=timeout)  # nosec B310



class GoogleDriveCanceledError(GoogleDriveExportError):
    """Google export canceled cooperatively by caller/UI."""


class GoogleDriveTimeoutError(GoogleDriveTransientError):
    """Google export exceeded configured timeout budget."""


def default_google_token_path() -> Path:
    """Return the private per-user OAuth token path."""

    return Path.home() / ".metroliza" / "google" / "token.json"


@dataclass(frozen=True)
class TokenStore:
    """Persist OAuth tokens through private, atomic local files."""

    path: Path

    def load(self) -> dict[str, Any]:
        if not path_exists(self.path):
            raise GoogleDriveAuthError(
                "Missing token.json for Google Drive export. "
                "Please complete OAuth authorization first."
            )
        _reject_token_symlink(self.path)
        _harden_private_file(self.path)
        return _read_json_file(self.path)

    def save(self, token_payload: dict[str, Any]) -> None:
        _reject_token_symlink(self.path)
        parent = self.path.parent
        parent.mkdir(parents=True, exist_ok=True, mode=INHERITING_PRIVATE_MODE)
        _harden_private_directory(parent)
        payload = _persistable_token_payload(token_payload)
        temporary_path = parent / f".{self.path.name}.{os.getpid()}.{time.time_ns()}.tmp"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        descriptor = os.open(temporary_path, flags, 0o600)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            _harden_private_file(temporary_path)
            os.replace(temporary_path, self.path)
            _harden_private_file(self.path)
            _fsync_directory(parent)
        except BaseException:
            temporary_path.unlink(missing_ok=True)
            raise


def _persistable_token_payload(token_payload: dict[str, Any]) -> dict[str, Any]:
    """Drop OAuth client metadata that already lives in credentials.json."""

    return {
        key: value
        for key, value in token_payload.items()
        if key in _PERSISTED_TOKEN_FIELDS and value is not None
    }


def _reject_token_symlink(path: Path) -> None:
    if path.is_symlink():
        raise GoogleDriveAuthError(f"Refusing OAuth token symlink: {path}")


def _harden_private_directory(path: Path) -> None:
    if os.name == "posix":
        path.chmod(0o700)


def _harden_private_file(path: Path) -> None:
    if os.name == "posix":
        path.chmod(0o600)


def _fsync_directory(path: Path) -> None:
    if os.name != "posix":
        return
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _resolve_token_path(token_path: str | Path | None) -> Path:
    return Path(token_path).expanduser() if token_path is not None else default_google_token_path()


def _migrate_legacy_token_if_present(token_store: TokenStore) -> None:
    """Move the old cwd token cache after a successful private write."""

    if path_exists(token_store.path):
        return
    legacy_path = Path("token.json")
    try:
        if legacy_path.resolve(strict=False) == token_store.path.resolve(strict=False):
            return
    except OSError:
        return
    if not path_exists(legacy_path):
        return
    _reject_token_symlink(legacy_path)
    if not path_is_file(legacy_path):
        raise GoogleDriveAuthError(f"Legacy OAuth token path is not a regular file: {legacy_path}")
    payload = _read_json_file(legacy_path)
    token_store.save(payload)
    legacy_path.unlink()

def _build_google_log_extra(*, file_ref="", error=None, outcome="") -> dict[str, str]:
    return build_google_conversion_log_extra(
        file_ref=file_ref,
        error_class=type(error).__name__ if error is not None else "",
        outcome=outcome,
    )


@dataclass(frozen=True)
class GoogleDriveConversionResult:
    """Structured output from a Drive upload + conversion attempt.

    Attributes:
        file_id: Google Drive file identifier for the converted Spreadsheet. Always
            present for successful uploads.
        web_url: Browser-accessible Drive/Sheets URL for the converted file. May be
            absent in raw API responses, in which case response parsing raises.
        local_xlsx_path: Filesystem path to the original local workbook fallback.
            Empty only in intermediate parsed responses before enrichment.
        fallback_message: User-facing guidance that explains fallback behavior.
            Empty only in intermediate parsed responses before enrichment.
        warnings: Human-readable warning summaries emitted during validation.
            Empty when no validation warnings are detected.
        warning_details: Structured warning records for logs/UI detail views.
            Empty when no validation warnings are detected.
        converted_tab_titles: Worksheet titles confirmed post-conversion when
            validation is enabled. Empty when not validated.
    """

    file_id: str
    web_url: str
    local_xlsx_path: str
    fallback_message: str
    warnings: tuple[str, ...] = ()
    warning_details: tuple[dict[str, str], ...] = ()
    converted_tab_titles: tuple[str, ...] = ()


def _read_json_file(path: Path) -> dict[str, Any]:
    """Load and decode a JSON file used by OAuth/token workflows.

    Args:
        path: Path to a JSON document on disk.

    Returns:
        Parsed JSON object.

    Side Effects:
        Reads from the filesystem.

    Raises:
        GoogleDriveAuthError: If the file does not exist or contains invalid JSON.
    """

    if not path_exists(path):
        raise GoogleDriveAuthError(f"Required file not found: {path}")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise GoogleDriveAuthError(f"Invalid JSON content in {path}: {exc}") from exc


def _resolve_credentials_path(credentials_path: str) -> Path:
    """Resolve a credentials path across normal and bundled runtime layouts.

    Relative paths are attempted in this order:

    1. Current working directory.
    2. Application root inferred from this module location.
    3. Executable directory (frozen/Nuitka runtime).

    This allows `credentials.json` included as bundled data to be discovered in
    onefile/standalone builds even when the process working directory differs.
    """

    path = Path(credentials_path)
    if path.is_absolute():
        return path

    candidates: list[Path] = [path]
    module_root = Path(__file__).resolve().parents[3]
    candidates.append(module_root / path)

    executable_path = getattr(sys, "executable", "")
    if executable_path:
        candidates.append(Path(executable_path).resolve().parent / path)

    for candidate in candidates:
        if path_exists(candidate):
            return candidate.resolve()
    return path


def _read_credentials(credentials_path: Path) -> dict[str, Any]:
    """Read and validate OAuth client metadata from `credentials.json`.

    Args:
        credentials_path: Path to an OAuth client secret JSON file.

    Returns:
        The `installed` or `web` OAuth client section.

    Side Effects:
        Reads from the filesystem via `_read_json_file`.

    Raises:
        GoogleDriveAuthError: If required OAuth fields are missing or malformed.
    """

    payload = _read_json_file(credentials_path)
    installed = payload.get("installed") or payload.get("web")
    if not isinstance(installed, dict):
        raise GoogleDriveAuthError("credentials.json must include an 'installed' or 'web' OAuth client section.")

    for key in ("client_id", "client_secret", "token_uri"):
        if not installed.get(key):
            raise GoogleDriveAuthError(f"credentials.json missing required field: {key}")

    credentials = dict(installed)
    credentials["token_uri"] = _validate_google_oauth_token_uri(credentials["token_uri"])
    return credentials


def _validate_google_oauth_token_uri(token_uri: str) -> str:
    """Return a validated Google OAuth token endpoint URL."""
    parsed = urllib.parse.urlparse(str(token_uri))
    host = (parsed.hostname or "").lower()
    if (
        parsed.scheme != "https"
        or host not in GOOGLE_OAUTH_TOKEN_HOSTS
        or not parsed.path.endswith("/token")
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise GoogleDriveAuthError(
            "credentials.json token_uri must use the Google HTTPS OAuth token endpoint."
        )
    return str(token_uri)


def _interactive_oauth_authorization(credentials_path: Path, token_path: Path) -> dict[str, Any]:
    """Run browser-based OAuth and persist a fresh token payload.

    Args:
        credentials_path: Path to OAuth client secrets.
        token_path: Destination path for persisted token payload.

    Returns:
        Newly authorized token payload compatible with refresh flow.

    Side Effects:
        Opens an interactive local-server OAuth flow in the browser and writes
        `token.json` to disk.

    Raises:
        GoogleDriveAuthError: If authorization is canceled, times out, or fails.
    """

    try:
        from google_auth_oauthlib.flow import InstalledAppFlow
    except ImportError as exc:
        missing = isinstance(exc, ModuleNotFoundError) and exc.name in {
            "google_auth_oauthlib", "google_auth_oauthlib.flow",
        }
        raise GoogleDriveOAuthSupportError(
            missing=missing,
            frozen=is_frozen_runtime() or "__compiled__" in globals(),
        ) from exc

    flow = InstalledAppFlow.from_client_secrets_file(str(credentials_path), scopes=list(GOOGLE_OAUTH_SCOPES))
    try:
        credentials = flow.run_local_server(
            host="127.0.0.1",
            port=0,
            open_browser=True,
            authorization_prompt_message="Please complete Google authorization in your browser.\n{url}\n",
            success_message="Google authorization completed. You can close this browser tab.",
            timeout_seconds=120,
        )
    except TypeError:
        credentials = flow.run_local_server(
            host="127.0.0.1",
            port=0,
            open_browser=True,
            authorization_prompt_message="Please complete Google authorization in your browser.\n{url}\n",
            success_message="Google authorization completed. You can close this browser tab.",
        )
    except Exception as exc:
        raise GoogleDriveAuthError(
            "Google OAuth authorization was canceled or timed out. "
            "Please try again to enable Google Sheets export."
        ) from exc

    expires_at = time.time() + 3600
    if getattr(credentials, "expiry", None) is not None:
        expires_at = credentials.expiry.timestamp()

    credential_scopes = list(getattr(credentials, "scopes", None) or [GOOGLE_DRIVE_SCOPE])
    scope_value = getattr(credentials, "scope", None) or " ".join(credential_scopes)

    token_payload: dict[str, Any] = {
        "access_token": credentials.token,
        "refresh_token": credentials.refresh_token,
        "scopes": credential_scopes,
        "scope": scope_value,
        "token_type": "Bearer",
        "expires_at": expires_at,
    }
    _save_token_payload(token_path, token_payload)
    return token_payload


def _load_token_payload(token_path: Path) -> dict[str, Any]:
    """Load a persisted OAuth token payload.

    Args:
        token_path: Path to `token.json`.

    Returns:
        Parsed token payload.

    Side Effects:
        Reads from the filesystem.

    Raises:
        GoogleDriveAuthError: If the token file is missing or unreadable JSON.
    """

    return TokenStore(token_path).load()


def _token_is_valid(token_payload: dict[str, Any]) -> bool:
    """Check whether a token payload has a non-expiring access token.

    The check includes a 60-second safety buffer so requests do not start with an
    about-to-expire token.

    Args:
        token_payload: Token payload dictionary.

    Returns:
        `True` when `access_token` exists and `expires_at` is sufficiently in the
        future.
    """

    access_token = token_payload.get("access_token")
    expires_at = token_payload.get("expires_at")
    if not access_token or not expires_at:
        return False
    return float(expires_at) > (time.time() + 60)


def _refresh_access_token(token_payload: dict[str, Any], credentials: dict[str, Any]) -> dict[str, Any]:
    """Refresh an OAuth access token using the stored refresh token.

    Args:
        token_payload: Existing token payload (mutated in-place before return).
        credentials: OAuth client metadata (`client_id`, `client_secret`,
            `token_uri`).

    Returns:
        Updated token payload with refreshed access token and expiry.

    Side Effects:
        Performs a network POST to the OAuth token endpoint and mutates
        `token_payload`.

    Raises:
        GoogleDriveAuthError: If refresh token is missing, refresh is unauthorized,
            or response lacks an access token.
        GoogleDriveQuotaError: If the endpoint reports quota/rate-limit issues.
        GoogleDriveTransientError: If network/server failures occur.
        GoogleDriveResponseError: For other non-retryable token endpoint failures.
    """

    refresh_token = token_payload.get("refresh_token")
    if not refresh_token:
        raise GoogleDriveAuthError(
            "token.json is missing refresh_token. Re-authenticate to continue Google Drive export."
        )

    refresh_form = urllib.parse.urlencode(
        {
            "client_id": credentials["client_id"],
            "client_secret": credentials["client_secret"],
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        }
    ).encode("utf-8")

    token_uri = _validate_google_oauth_token_uri(credentials["token_uri"])
    request = urllib.request.Request(
        token_uri,
        data=refresh_form,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )

    try:
        with _urlopen_google_https(request, timeout=30) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise map_google_http_error(exc.code, body) from exc
    except urllib.error.URLError as exc:
        raise map_google_network_error("OAuth token refresh failed", exc) from exc

    if "access_token" not in payload:
        raise GoogleDriveAuthError("OAuth refresh response did not include access_token.")

    expires_in = int(payload.get("expires_in", 3600))
    token_payload["access_token"] = payload["access_token"]
    token_payload["expires_at"] = time.time() + expires_in
    if payload.get("refresh_token"):
        token_payload["refresh_token"] = payload["refresh_token"]
    token_payload.setdefault("scope", GOOGLE_DRIVE_SCOPE)
    token_payload.setdefault("token_type", payload.get("token_type", "Bearer"))
    return token_payload


def _save_token_payload(token_path: Path, token_payload: dict[str, Any]) -> None:
    """Persist OAuth token payload to disk.

    Args:
        token_path: Destination `token.json` path.
        token_payload: Token payload to serialize.

    Side Effects:
        Writes JSON to the filesystem.
    """

    TokenStore(token_path).save(token_payload)


def _ensure_access_token(credentials_path: Path, token_path: Path) -> str:
    """Return a valid OAuth access token, authorizing or refreshing as needed.

    Flow:
        1. Read OAuth client credentials.
        2. Load existing token payload or launch interactive authorization.
        3. Reuse valid token, otherwise refresh; if refresh is impossible, force a
           new interactive authorization.

    Side Effects:
        Reads credentials/token files, may trigger browser OAuth, performs token
        refresh network calls, and writes updated token payloads.

    Raises:
        GoogleDriveAuthError: For missing/invalid credentials, failed interactive
            auth, missing refresh token, or auth-rejected refresh.
        GoogleDriveQuotaError: If token refresh is rate-limited.
        GoogleDriveTransientError: If refresh fails due to transient network/server
            issues.
        GoogleDriveResponseError: For non-retryable refresh endpoint responses.
    """

    credentials = _read_credentials(credentials_path)
    if path_exists(token_path):
        token_payload = _load_token_payload(token_path)
        persistable_payload = _persistable_token_payload(token_payload)
        if persistable_payload != token_payload:
            _save_token_payload(token_path, persistable_payload)
            token_payload = persistable_payload
    else:
        token_payload = _interactive_oauth_authorization(credentials_path, token_path)

    if _token_is_valid(token_payload):
        return str(token_payload["access_token"])

    if not token_payload.get("refresh_token"):
        token_payload = _interactive_oauth_authorization(credentials_path, token_path)
        if _token_is_valid(token_payload):
            return str(token_payload["access_token"])

    refreshed = _refresh_access_token(token_payload, credentials)
    _save_token_payload(token_path, refreshed)
    return str(refreshed["access_token"])


def parse_drive_conversion_response(payload: dict[str, Any]) -> GoogleDriveConversionResult:
    """Parse required Drive conversion fields from upload response JSON.

    Args:
        payload: Raw Drive upload response payload.

    Returns:
        Partially populated conversion result containing Drive identifiers/URL.

    Raises:
        GoogleDriveResponseError: If required identifiers or URLs are missing.
    """

    file_id = payload.get("id")
    web_url = payload.get("webViewLink") or payload.get("webContentLink") or payload.get("alternateLink")
    if not file_id or not web_url:
        raise GoogleDriveResponseError("Drive conversion response missing id and/or sheet URL fields.")
    return GoogleDriveConversionResult(
        file_id=file_id,
        web_url=web_url,
        local_xlsx_path="",
        fallback_message="",
    )


def parse_spreadsheet_tab_titles(payload: dict[str, Any]) -> tuple[str, ...]:
    """Extract worksheet titles from a Google Sheets metadata response."""
    sheets = payload.get("sheets")
    if not isinstance(sheets, list):
        raise GoogleDriveResponseError("Google Sheets validation response missing sheets list.")

    titles: list[str] = []
    for sheet in sheets:
        if not isinstance(sheet, dict):
            continue
        properties = sheet.get("properties")
        if not isinstance(properties, dict):
            continue
        title = properties.get("title")
        if isinstance(title, str) and title:
            titles.append(title)
    if not titles:
        raise GoogleDriveResponseError("Google Sheets validation response did not include tab titles.")
    return tuple(titles)


def _fetch_converted_tab_titles(access_token: str, spreadsheet_id: str) -> tuple[str, ...]:
    query = urllib.parse.urlencode({"fields": "sheets(properties(title))"})
    request = urllib.request.Request(
        f"{GOOGLE_SHEETS_SPREADSHEET_URL.format(spreadsheet_id=urllib.parse.quote(spreadsheet_id, safe=''))}?{query}",
        headers={"Authorization": f"Bearer {access_token}"},
        method="GET",
    )
    try:
        with _urlopen_google_https(request, timeout=30) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body_text = exc.read().decode("utf-8", errors="replace")
        raise map_google_http_error(exc.code, body_text) from exc
    except urllib.error.URLError as exc:
        raise map_google_network_error("Google Sheets validation failed", exc) from exc
    return parse_spreadsheet_tab_titles(payload)


def _build_sheet_validation_warnings(
    *,
    expected_sheet_names: list[str] | None,
    converted_tab_titles: tuple[str, ...],
) -> tuple[tuple[str, ...], tuple[dict[str, str], ...]]:
    expected_titles = tuple(str(name) for name in expected_sheet_names or [] if str(name).strip())
    if not expected_titles or converted_tab_titles == expected_titles:
        return (), ()

    missing_titles = tuple(title for title in expected_titles if title not in converted_tab_titles)
    unexpected_titles = tuple(title for title in converted_tab_titles if title not in expected_titles)
    detail = {
        "expected": ", ".join(expected_titles),
        "actual": ", ".join(converted_tab_titles),
        "missing": ", ".join(missing_titles),
        "unexpected": ", ".join(unexpected_titles),
    }
    if missing_titles:
        summary = "Google Sheets conversion is missing expected workbook tabs."
    else:
        summary = "Google Sheets conversion tab order differs from the exported workbook."
    return (summary,), (detail,)


def map_google_http_error(status_code: int, payload_text: str) -> GoogleDriveExportError:
    """Classify Google API HTTP errors into domain-specific exception types.

    Args:
        status_code: HTTP status code.
        payload_text: Raw API response body text.

    Returns:
        A typed `GoogleDriveExportError` subclass representing retryability.

    Retry/Failure Taxonomy:
        * `GoogleDriveAuthError`: auth/permission failures (non-retryable until
          credentials or scopes change).
        * `GoogleDriveQuotaError`: rate-limit/quota failures (retryable with
          backoff).
        * `GoogleDriveTransientError`: 5xx/internal backend failures (retryable).
        * `GoogleDriveResponseError`: other non-retryable API failures.
    """

    reason = ""
    message = payload_text
    try:
        payload = json.loads(payload_text)
        error_payload = payload.get("error", {})
        message = error_payload.get("message", message)
        errors = error_payload.get("errors", [])
        if errors and isinstance(errors, list):
            first = errors[0]
            if isinstance(first, dict):
                reason = str(first.get("reason", "")).lower()
    except json.JSONDecodeError:
        reason = ""

    lower_message = str(message).lower()
    if status_code in (401, 403) and ("auth" in lower_message or "credential" in lower_message or reason in {"autherror", "insufficientpermissions"}):
        return GoogleDriveAuthError(f"Google auth error ({status_code}): {message}")
    if reason in {"userratelimitexceeded", "ratelimitexceeded", "quotaexceeded"}:
        return GoogleDriveQuotaError(f"Google quota error ({status_code}): {message}")
    if status_code >= 500 or reason in {"backenderror", "internalerror"}:
        return GoogleDriveTransientError(f"Google transient error ({status_code}): {message}")
    if status_code == 429:
        return GoogleDriveQuotaError(f"Google rate limit error ({status_code}): {message}")
    return GoogleDriveResponseError(f"Google API error ({status_code}): {message}")


def map_google_network_error(context: str, exc: urllib.error.URLError) -> GoogleDriveTransientError:
    """Wrap network-layer request failures as transient Drive export errors.

    Args:
        context: Human-readable request context.
        exc: Underlying URL/network error.

    Returns:
        `GoogleDriveTransientError` suitable for retry flows.
    """

    return GoogleDriveTransientError(f"{context} due to network error: {exc}")


def _build_upload_request_body(*, boundary: str, metadata: dict[str, Any], file_mime_type: str, file_bytes: bytes) -> bytes:
    """Build multipart/related payload for Drive file upload + conversion.

    Args:
        boundary: MIME boundary token.
        metadata: Drive file metadata body.
        file_mime_type: MIME type of uploaded workbook bytes.
        file_bytes: Local workbook bytes.

    Returns:
        Encoded multipart request body.
    """

    metadata_part = (
        f"--{boundary}\r\n"
        "Content-Type: application/json; charset=UTF-8\r\n\r\n"
        f"{json.dumps(metadata)}\r\n"
    ).encode("utf-8")
    file_part_header = (
        f"--{boundary}\r\n"
        f"Content-Type: {file_mime_type}\r\n\r\n"
    ).encode("utf-8")
    closing = f"\r\n--{boundary}--\r\n".encode("utf-8")
    return metadata_part + file_part_header + file_bytes + closing


def _request_json(request: urllib.request.Request, *, context: str) -> dict[str, Any]:
    """Execute an HTTP request and parse JSON response with typed error mapping.

    Args:
        request: Prepared urllib request object.
        context: Context string used for mapped network errors.

    Returns:
        Parsed JSON response object.

    Side Effects:
        Performs a network call.

    Raises:
        GoogleDriveAuthError: For auth-related HTTP responses.
        GoogleDriveQuotaError: For quota/rate-limit HTTP responses.
        GoogleDriveTransientError: For transient HTTP/network responses.
        GoogleDriveResponseError: For other non-retryable HTTP responses.
    """

    try:
        with _urlopen_google_https(request, timeout=60) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body_text = exc.read().decode("utf-8", errors="replace")
        raise map_google_http_error(exc.code, body_text) from exc
    except urllib.error.URLError as exc:
        raise map_google_network_error(context, exc) from exc


def _ensure_reports_folder(access_token: str) -> str:
    """Ensure the reports folder exists and return its Drive folder id.

    The function first searches for an existing `metroliza_reports` folder; if none
    is found, it creates one.

    Args:
        access_token: Bearer token used for Drive API calls.

    Returns:
        Drive folder id for the reports folder.

    Side Effects:
        Performs Drive list/create network requests; may create a folder remotely.

    Raises:
        GoogleDriveAuthError: If access token lacks required Drive permissions.
        GoogleDriveQuotaError: If folder lookup/creation is rate-limited.
        GoogleDriveTransientError: For transient network/server failures.
        GoogleDriveResponseError: If folder creation succeeds without required id,
            or other non-retryable API responses.
    """

    folder_query = (
        f"name='{GOOGLE_DRIVE_REPORTS_FOLDER_NAME}' and "
        "mimeType='application/vnd.google-apps.folder' and trashed=false"
    )
    list_url = (
        f"{GOOGLE_DRIVE_FILES_URL}?"
        f"q={urllib.parse.quote(folder_query)}&"
        "fields=files(id,name)&"
        "pageSize=1&"
        "spaces=drive"
    )
    list_request = urllib.request.Request(
        list_url,
        headers={"Authorization": f"Bearer {access_token}"},
        method="GET",
    )
    payload = _request_json(list_request, context="Google Drive folder lookup failed")
    files = payload.get("files")
    if isinstance(files, list) and files:
        folder_id = files[0].get("id")
        if folder_id:
            return str(folder_id)

    create_request = urllib.request.Request(
        f"{GOOGLE_DRIVE_FILES_URL}?fields=id",
        data=json.dumps(
            {
                "name": GOOGLE_DRIVE_REPORTS_FOLDER_NAME,
                "mimeType": "application/vnd.google-apps.folder",
            }
        ).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json; charset=UTF-8",
        },
        method="POST",
    )
    created = _request_json(create_request, context="Google Drive folder creation failed")
    folder_id = created.get("id")
    if not folder_id:
        raise GoogleDriveResponseError("Google Drive folder creation response missing id.")
    return str(folder_id)


def _decode_upload_response(body: bytes, *, context: str) -> dict[str, Any]:
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise GoogleDriveResponseError(f"{context} returned invalid JSON.") from exc
    if not isinstance(payload, dict):
        raise GoogleDriveResponseError(f"{context} returned a non-object JSON payload.")
    return payload


def _upload_response_status(response: Any) -> int:
    status = getattr(response, "status", None)
    if status is None:
        getcode = getattr(response, "getcode", None)
        status = getcode() if callable(getcode) else 200
    return int(status or 200)


def _upload_response_headers(response: Any) -> dict[str, str]:
    headers = getattr(response, "headers", None)
    if headers is None:
        return {}
    return {
        name: str(value)
        for name in ("Location", "Range")
        if (value := headers.get(name)) is not None
    }


def _notify_resumable_retry(
    *,
    attempt: int,
    max_retries: int,
    upload_started_at: float,
    error: GoogleDriveExportError,
    status_callback: Any,
) -> None:
    if not callable(status_callback):
        return
    elapsed_seconds = int(time.monotonic() - upload_started_at)
    mm, ss = divmod(elapsed_seconds, 60)
    status_callback(
        f"uploading retry {attempt + 1}/{max_retries}, "
        f"elapsed {mm:02d}:{ss:02d}: {error}"
    )


def _send_resumable_request_with_retries(
    request: urllib.request.Request,
    *,
    context: str,
    allow_incomplete: bool,
    max_retries: int,
    retry_delay_seconds: float,
    status_callback: Any,
    upload_started_at: float,
    file_ref: str,
    lifecycle_check: Any,
) -> tuple[int, bytes, dict[str, str]]:
    """Send one resumable protocol request with the bounded upload retry policy."""

    for attempt in range(1, max_retries + 1):
        lifecycle_check()
        mapped: GoogleDriveExportError | None = None
        cause: BaseException | None = None
        try:
            with _urlopen_google_https(request, timeout=60) as response:
                status = _upload_response_status(response)
                body = response.read()
                headers = _upload_response_headers(response)
            if status in (200, 201) or (allow_incomplete and status == 308):
                return status, body, headers
            mapped = map_google_http_error(status, body.decode("utf-8", errors="replace"))
        except urllib.error.HTTPError as exc:
            if allow_incomplete and exc.code == 308:
                return exc.code, exc.read(), _upload_response_headers(exc)
            mapped = map_google_http_error(
                exc.code,
                exc.read().decode("utf-8", errors="replace"),
            )
            cause = exc
        except urllib.error.URLError as exc:
            mapped = map_google_network_error(context, exc)
            cause = exc

        if (
            isinstance(mapped, (GoogleDriveTransientError, GoogleDriveQuotaError))
            and attempt < max_retries
        ):
            _notify_resumable_retry(
                attempt=attempt,
                max_retries=max_retries,
                upload_started_at=upload_started_at,
                error=mapped,
                status_callback=status_callback,
            )
            logger.warning(
                "Google resumable upload retry",
                extra=_build_google_log_extra(file_ref=file_ref, error=mapped, outcome="retry"),
            )
            lifecycle_check()
            time.sleep(retry_delay_seconds)
            continue

        if mapped is None:
            mapped = GoogleDriveTransientError(
                f"{context} exhausted retries without a response."
            )
        logger.error(
            "Google resumable upload failed",
            extra=_build_google_log_extra(file_ref=file_ref, error=mapped, outcome="failed"),
        )
        if cause is not None:
            raise mapped from cause
        raise mapped

    raise GoogleDriveTransientError(f"{context} exhausted retries without a response.")


def _validate_resumable_session_url(session_url: str) -> str:
    parsed = urllib.parse.urlparse(session_url)
    host = (parsed.hostname or "").lower()
    if (
        parsed.scheme != "https"
        or not (host == "googleapis.com" or host.endswith(".googleapis.com"))
        or parsed.username
        or parsed.password
        or parsed.fragment
    ):
        raise GoogleDriveResponseError(
            "Google Drive resumable upload returned an invalid session URL."
        )
    return session_url


def _next_resumable_offset(range_header: str) -> int:
    try:
        unit, byte_range = range_header.split("=", 1)
        start_text, end_text = byte_range.split("-", 1)
        start = int(start_text)
        end = int(end_text)
    except (AttributeError, TypeError, ValueError) as exc:
        raise GoogleDriveResponseError(
            "Google Drive resumable upload returned an invalid Range header."
        ) from exc
    if unit.strip().lower() != "bytes" or start != 0 or end < start:
        raise GoogleDriveResponseError(
            "Google Drive resumable upload returned an invalid Range header."
        )
    return end + 1


def _upload_workbook_resumable(
    *,
    excel_file: Path,
    excel_mime: str,
    metadata: dict[str, Any],
    access_token: str,
    max_retries: int,
    retry_delay_seconds: float,
    status_callback: Any,
    upload_started_at: float,
    lifecycle_check: Any,
) -> dict[str, Any]:
    total_bytes = excel_file.stat().st_size
    session_request = urllib.request.Request(
        GOOGLE_DRIVE_RESUMABLE_UPLOAD_URL,
        data=json.dumps(metadata).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json; charset=UTF-8",
            "X-Upload-Content-Type": excel_mime,
            "X-Upload-Content-Length": str(total_bytes),
        },
        method="POST",
    )
    _, _, session_headers = _send_resumable_request_with_retries(
        session_request,
        context="Google Drive resumable upload session creation failed",
        allow_incomplete=False,
        max_retries=max_retries,
        retry_delay_seconds=retry_delay_seconds,
        status_callback=status_callback,
        upload_started_at=upload_started_at,
        file_ref=str(excel_file),
        lifecycle_check=lifecycle_check,
    )
    session_url = _validate_resumable_session_url(session_headers.get("Location", ""))

    next_offset = 0
    with excel_file.open("rb") as handle:
        while next_offset < total_bytes:
            handle.seek(next_offset)
            chunk = handle.read(
                min(GOOGLE_DRIVE_RESUMABLE_CHUNK_BYTES, total_bytes - next_offset)
            )
            if not chunk:
                raise GoogleDriveResponseError(
                    "Local workbook ended before resumable upload completed."
                )
            chunk_end = next_offset + len(chunk) - 1
            chunk_request = urllib.request.Request(
                session_url,
                data=chunk,
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Content-Type": excel_mime,
                    "Content-Length": str(len(chunk)),
                    "Content-Range": f"bytes {next_offset}-{chunk_end}/{total_bytes}",
                },
                method="PUT",
            )
            status, body, response_headers = _send_resumable_request_with_retries(
                chunk_request,
                context="Google Drive resumable chunk upload failed",
                allow_incomplete=True,
                max_retries=max_retries,
                retry_delay_seconds=retry_delay_seconds,
                status_callback=status_callback,
                upload_started_at=upload_started_at,
                file_ref=str(excel_file),
                lifecycle_check=lifecycle_check,
            )
            if status in (200, 201):
                return _decode_upload_response(
                    body,
                    context="Google Drive resumable upload",
                )

            acknowledged_offset = _next_resumable_offset(response_headers.get("Range", ""))
            if acknowledged_offset <= next_offset or acknowledged_offset > chunk_end + 1:
                raise GoogleDriveResponseError(
                    "Google Drive resumable upload acknowledged an invalid byte offset."
                )
            if acknowledged_offset >= total_bytes:
                raise GoogleDriveResponseError(
                    "Google Drive resumable upload completed without file metadata."
                )
            next_offset = acknowledged_offset

    raise GoogleDriveTransientError(
        "Google Drive resumable upload ended without a conversion response."
    )


def _delete_drive_file_best_effort(access_token: str, file_id: str) -> None:
    """Delete a post-upload orphan without replacing the triggering exception."""

    try:
        request = urllib.request.Request(
            f"{GOOGLE_DRIVE_FILES_URL}/{urllib.parse.quote(file_id, safe='')}",
            headers={"Authorization": f"Bearer {access_token}"},
            method="DELETE",
        )
        with _urlopen_google_https(request, timeout=30) as response:
            response.read()
    except Exception as exc:
        try:
            logger.warning(
                "Google Drive orphan cleanup failed",
                extra=_build_google_log_extra(
                    file_ref=file_id,
                    error=exc,
                    outcome="cleanup_failed",
                ),
            )
        except Exception:
            pass


def upload_and_convert_workbook(
    excel_path: str,
    credentials_path: str = "credentials.json",
    token_path: str | Path | None = None,
    expected_sheet_names: list[str] | None = None,
    max_retries: int = 3,
    retry_delay_seconds: float = 1.0,
    status_callback=None,
    should_cancel=None,
    overall_timeout_seconds: float | None = None,
    stage_timeout_seconds: dict[str, float] | None = None,
) -> GoogleDriveConversionResult:
    """Upload a local workbook to Drive and convert it into Google Sheets.

    Args:
        excel_path: Path to the local `.xlsx` file.
        credentials_path: OAuth client credentials JSON path.
        token_path: Optional OAuth token JSON path. Defaults to the private
            per-user Metroliza application directory.
        expected_sheet_names: Optional sheet names for post-conversion validation.
        max_retries: Maximum upload attempts for retryable failures.
        retry_delay_seconds: Fixed delay between retry attempts.
        status_callback: Optional callback receiving lifecycle messages such as
            `uploading`, retry notices, `converting`, and `validating`.
        should_cancel: Optional callback returning truthy when cooperative cancel
            should stop export.
        overall_timeout_seconds: Optional timeout budget for full conversion call.
        stage_timeout_seconds: Optional per-stage timeout budgets. Supported keys:
            `auth`, `folder`, `upload`, and `validation`.

    Returns:
        Fully populated conversion result including Drive URL and local fallback.

    Side Effects:
        Reads local workbook bytes, reads/writes OAuth files, makes OAuth/Drive
        network calls, may create a Drive folder, and emits structured logs.

    Retry/Failure Boundaries:
        Multipart attempts and each resumable session/chunk request retry only for
        `GoogleDriveTransientError`, `GoogleDriveQuotaError`, and network errors
        mapped to transient errors. Auth and response-shape failures fail fast.

    Raises:
        GoogleDriveAuthError: For OAuth or Drive permission/authentication failures.
        GoogleDriveQuotaError: For quota/rate-limit failures after retries.
        GoogleDriveTransientError: For network/server failures after retries.
        GoogleDriveResponseError: For missing input file, malformed API payloads,
            and other non-retryable API failures.
    """

    excel_file = Path(excel_path)
    if not path_exists(excel_file):
        raise GoogleDriveResponseError(f"Excel export file not found: {excel_path}")

    started_at = time.monotonic()
    stage_started_at = {
        "auth": started_at,
        "folder": started_at,
        "upload": started_at,
        "validation": started_at,
    }
    stage_timeout_seconds = stage_timeout_seconds or {}

    def _raise_if_canceled():
        if callable(should_cancel) and should_cancel():
            raise GoogleDriveCanceledError("Google export canceled by user.")

    def _raise_if_timed_out(stage_name: str):
        now = time.monotonic()
        if overall_timeout_seconds is not None and (now - started_at) > float(overall_timeout_seconds):
            raise GoogleDriveTimeoutError(
                f"Google export timed out after {int(now - started_at)}s (overall budget {overall_timeout_seconds}s)."
            )
        stage_budget = stage_timeout_seconds.get(stage_name)
        if stage_budget is not None and (now - stage_started_at[stage_name]) > float(stage_budget):
            raise GoogleDriveTimeoutError(
                f"Google export timed out during {stage_name} after {int(now - stage_started_at[stage_name])}s "
                f"(stage budget {stage_budget}s)."
            )

    _raise_if_canceled()
    _raise_if_timed_out("auth")
    stage_started_at["auth"] = time.monotonic()
    resolved_token_path = _resolve_token_path(token_path)
    if token_path is None:
        _migrate_legacy_token_if_present(TokenStore(resolved_token_path))
    access_token = _ensure_access_token(
        _resolve_credentials_path(credentials_path),
        resolved_token_path,
    )
    _raise_if_canceled()
    _raise_if_timed_out("auth")
    stage_started_at["folder"] = time.monotonic()
    reports_folder_id = _ensure_reports_folder(access_token)
    _raise_if_canceled()
    _raise_if_timed_out("folder")

    excel_mime = mimetypes.guess_type(excel_file.name)[0] or (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    metadata = {
        "name": excel_file.stem,
        "mimeType": "application/vnd.google-apps.spreadsheet",
        "parents": [reports_folder_id],
    }

    payload: dict[str, Any] | None = None
    created_file_id = ""
    if callable(status_callback):
        status_callback("uploading")
    stage_started_at["upload"] = time.monotonic()

    def _check_upload_lifecycle() -> None:
        _raise_if_canceled()
        _raise_if_timed_out("upload")

    try:
        if excel_file.stat().st_size < GOOGLE_DRIVE_RESUMABLE_THRESHOLD_BYTES:
            boundary = f"metroliza-{int(time.time() * 1000)}"
            body = _build_upload_request_body(
                boundary=boundary,
                metadata=metadata,
                file_mime_type=excel_mime,
                file_bytes=excel_file.read_bytes(),
            )
            request = urllib.request.Request(
                GOOGLE_DRIVE_UPLOAD_URL,
                data=body,
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Content-Type": f"multipart/related; boundary={boundary}",
                },
                method="POST",
            )

            for attempt in range(1, max_retries + 1):
                _check_upload_lifecycle()
                try:
                    with _urlopen_google_https(request, timeout=60) as response:
                        payload = _decode_upload_response(
                            response.read(),
                            context="Google Drive multipart upload",
                        )
                    break
                except urllib.error.HTTPError as exc:
                    body_text = exc.read().decode("utf-8", errors="replace")
                    mapped = map_google_http_error(exc.code, body_text)
                    if (
                        isinstance(mapped, (GoogleDriveTransientError, GoogleDriveQuotaError))
                        and attempt < max_retries
                    ):
                        if callable(status_callback):
                            elapsed_seconds = int(
                                time.monotonic() - stage_started_at["upload"]
                            )
                            mm, ss = divmod(elapsed_seconds, 60)
                            status_callback(
                                f"uploading retry {attempt + 1}/{max_retries}, "
                                f"elapsed {mm:02d}:{ss:02d}: {mapped}"
                            )
                        logger.warning(
                            "Google upload retry after HTTP error",
                            extra=_build_google_log_extra(
                                file_ref=str(excel_file),
                                error=mapped,
                                outcome="retry",
                            ),
                        )
                        _check_upload_lifecycle()
                        time.sleep(retry_delay_seconds)
                        continue
                    logger.error(
                        "Google upload failed with HTTP error",
                        extra=_build_google_log_extra(
                            file_ref=str(excel_file),
                            error=mapped,
                            outcome="failed",
                        ),
                    )
                    raise mapped from exc
                except urllib.error.URLError as exc:
                    mapped = map_google_network_error("Google Drive upload failed", exc)
                    if attempt < max_retries:
                        if callable(status_callback):
                            elapsed_seconds = int(
                                time.monotonic() - stage_started_at["upload"]
                            )
                            mm, ss = divmod(elapsed_seconds, 60)
                            status_callback(
                                f"uploading retry {attempt + 1}/{max_retries}, "
                                f"elapsed {mm:02d}:{ss:02d}: {mapped}"
                            )
                        logger.warning(
                            "Google upload retry after network error",
                            extra=_build_google_log_extra(
                                file_ref=str(excel_file),
                                error=mapped,
                                outcome="retry",
                            ),
                        )
                        _check_upload_lifecycle()
                        time.sleep(retry_delay_seconds)
                        continue
                    logger.error(
                        "Google upload failed with network error",
                        extra=_build_google_log_extra(
                            file_ref=str(excel_file),
                            error=mapped,
                            outcome="failed",
                        ),
                    )
                    raise mapped from exc
        else:
            payload = _upload_workbook_resumable(
                excel_file=excel_file,
                excel_mime=excel_mime,
                metadata=metadata,
                access_token=access_token,
                max_retries=max_retries,
                retry_delay_seconds=retry_delay_seconds,
                status_callback=status_callback,
                upload_started_at=stage_started_at["upload"],
                lifecycle_check=_check_upload_lifecycle,
            )

        if payload is None:
            exhausted_error = GoogleDriveTransientError(
                "Google Drive upload exhausted retries without response payload."
            )
            logger.error(
                "Google upload exhausted retries",
                extra=_build_google_log_extra(
                    file_ref=str(excel_file),
                    error=exhausted_error,
                    outcome="failed",
                ),
            )
            raise exhausted_error

        payload_file_id = payload.get("id")
        if isinstance(payload_file_id, str) and payload_file_id:
            created_file_id = payload_file_id
        _check_upload_lifecycle()

        parsed = parse_drive_conversion_response(payload)
        if callable(status_callback):
            status_callback("converting")

        converted_tab_titles: tuple[str, ...] = ()
        warnings: tuple[str, ...] = ()
        warning_details: tuple[dict[str, str], ...] = ()

        if expected_sheet_names:
            _raise_if_canceled()
            stage_started_at["validation"] = time.monotonic()
            if callable(status_callback):
                status_callback("validating")
            _raise_if_timed_out("validation")
            converted_tab_titles = _fetch_converted_tab_titles(access_token, parsed.file_id)
            _raise_if_canceled()
            _raise_if_timed_out("validation")
            warnings, warning_details = _build_sheet_validation_warnings(
                expected_sheet_names=expected_sheet_names,
                converted_tab_titles=converted_tab_titles,
            )

        fallback_message = ""
        if warnings:
            fallback_message = (
                "Conversion completed with warnings. "
                f"Use local .xlsx fallback if needed: {excel_file}"
            )

        result = GoogleDriveConversionResult(
            file_id=parsed.file_id,
            web_url=parsed.web_url,
            local_xlsx_path=str(excel_file),
            fallback_message=fallback_message,
            warnings=warnings,
            warning_details=warning_details,
            converted_tab_titles=converted_tab_titles,
        )
        logger.info(
            "Google Sheets conversion completed",
            extra=_build_google_log_extra(
                file_ref=result.web_url or result.file_id,
                outcome="success",
            ),
        )
        return result
    except Exception:
        if created_file_id:
            _delete_drive_file_best_effort(access_token, created_file_id)
        raise
