"""Default-off startup, explicit offline verification and reversible recovery."""

import ast
import base64
from datetime import datetime, timedelta
import logging
from pathlib import Path
import re
import socket
from unittest.mock import Mock

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
import pytest

from metroliza.app import (
    bootstrap, gc_policy, license_bootstrap, license_key_manager, qt_teardown, startup_stall_probe,
)
from metroliza.app.license_key_manager import LicenseKeyManager
from metroliza.resources import app_assets, base64_encoded_files


@pytest.fixture
def desktop(monkeypatch, tmp_path):
    """Run the actual startup routing and license check without opening a window."""
    monkeypatch.chdir(tmp_path)
    for name in (
        bootstrap.STARTUP_SMOKE_ENV, bootstrap.PDF_PARSER_SMOKE_FIXTURE_ENV,
        "METROLIZA_STARTUP_UI_SMOKE", "METROLIZA_RECIPE_QUALIFICATION_ROOT",
        bootstrap.LICENSE_MODE_ENV,
    ):
        monkeypatch.delenv(name, raising=False)

    app = Mock()
    app.exec.return_value = 0
    factory = Mock()
    factory.return_value.start_local_bugreport_history = None
    monkeypatch.setattr(bootstrap, "initialize_logging", Mock())
    monkeypatch.setattr(bootstrap, "_start_interactive_bugreport_history", lambda: False)
    monkeypatch.setattr(bootstrap, "get_or_create_qapplication", Mock(return_value=app))
    monkeypatch.setattr(gc_policy, "install", Mock())
    monkeypatch.setattr(startup_stall_probe, "install_if_requested", Mock())
    monkeypatch.setattr(bootstrap, "create_startup_splash", Mock())
    monkeypatch.setattr(bootstrap, "load_main_window_factory", lambda: factory)
    monkeypatch.setattr(bootstrap, "_schedule_splash_finish_then_warmup", Mock())
    monkeypatch.setattr(bootstrap, "_schedule_startup_ui_smoke_exit", Mock())
    monkeypatch.setattr(qt_teardown, "shutdown_qt", Mock())
    monkeypatch.setattr(bootstrap, "show_invalid_license_message", Mock())
    monkeypatch.setattr(socket, "create_connection", Mock(side_effect=OSError("offline")))
    return factory


@pytest.mark.parametrize("value", [None, "", "0", " FALSE ", "no", "off", "invalid"])
def test_default_and_disabled_desktop_skip_verification(monkeypatch, desktop, value):
    if value is not None:
        monkeypatch.setenv(bootstrap.LICENSE_MODE_ENV, value)
    monkeypatch.setattr(LicenseKeyManager, "read_license_key_file", Mock(side_effect=PermissionError))
    monkeypatch.setattr(LicenseKeyManager, "generate_hardware_id", Mock(side_effect=OSError))

    assert bootstrap.load_startup_config().license_verification_enabled is False
    assert bootstrap.bootstrap_application() == 0
    desktop.assert_called_once_with(bootstrap.VersionDate.VERSION_LABEL, None)
    desktop.return_value.show.assert_called_once_with()
    bootstrap.show_invalid_license_message.assert_not_called()
    LicenseKeyManager.read_license_key_file.assert_not_called()
    LicenseKeyManager.generate_hardware_id.assert_not_called()
    socket.create_connection.assert_not_called()
    messages = bootstrap.create_startup_splash.return_value.show_message.call_args_list
    assert all(call.kwargs["phase"] != "license" for call in messages)


@pytest.mark.parametrize("value", ["1", " TRUE ", "yes", "on"])
def test_opt_in_rejects_unreadable_file_and_explains_recovery(monkeypatch, desktop, value):
    monkeypatch.setenv(bootstrap.LICENSE_MODE_ENV, value)
    monkeypatch.setattr(LicenseKeyManager, "read_license_key_file", Mock(side_effect=PermissionError))
    monkeypatch.setattr(LicenseKeyManager, "generate_hardware_id", lambda: "synthetic")
    assert bootstrap.load_startup_config().license_verification_enabled is True
    assert bootstrap.bootstrap_application() == 1
    desktop.assert_not_called()
    bootstrap.create_startup_splash.return_value.show_message.assert_called_once_with(
        "Checking license...", phase="license",
    )
    bootstrap.show_invalid_license_message.assert_called_once()
    _, message, identifier = bootstrap.show_invalid_license_message.call_args.args
    assert identifier == "synthetic"
    assert "private" in message.lower() and "send" not in message.lower()
    assert bootstrap.LICENSE_MODE_ENV in message and "restart" in message.lower()
    monkeypatch.setenv(bootstrap.LICENSE_MODE_ENV, "0")
    assert bootstrap.bootstrap_application() == 0
    desktop.return_value.show.assert_called_once_with()
    socket.create_connection.assert_not_called()


@pytest.mark.parametrize("value", ["0", "1"])
def test_noninteractive_smoke_probes_hardware_without_validating(monkeypatch, desktop, value):
    monkeypatch.setenv(bootstrap.STARTUP_SMOKE_ENV, "1")
    monkeypatch.setenv(bootstrap.LICENSE_MODE_ENV, value)
    monkeypatch.setattr(LicenseKeyManager, "generate_hardware_id", Mock(return_value="synthetic"))
    monkeypatch.setattr(LicenseKeyManager, "read_license_key_file", Mock())
    assert bootstrap.bootstrap_application() == 0
    LicenseKeyManager.generate_hardware_id.assert_called_once_with()
    LicenseKeyManager.read_license_key_file.assert_not_called()
    desktop.assert_not_called()
    bootstrap.show_invalid_license_message.assert_not_called()


@pytest.mark.parametrize("ui_smoke", [False, True])
def test_unavailable_adapter_shows_recoverable_rejection(monkeypatch, desktop, ui_smoke):
    monkeypatch.setenv("METROLIZA_STARTUP_UI_SMOKE", str(int(ui_smoke)))
    monkeypatch.setenv(bootstrap.LICENSE_MODE_ENV, "yes")
    monkeypatch.setattr(LicenseKeyManager, "generate_hardware_id", Mock(side_effect=OSError))
    assert bootstrap.bootstrap_application() == 1
    desktop.assert_not_called()
    bootstrap.show_invalid_license_message.assert_called_once()
    assert bootstrap.show_invalid_license_message.call_args.args[-1] == "Unavailable"
    monkeypatch.delenv(bootstrap.LICENSE_MODE_ENV)
    assert bootstrap.bootstrap_application() == 0
    desktop.return_value.show.assert_called_once_with()
    assert bootstrap._schedule_startup_ui_smoke_exit.called is ui_smoke


def test_verifier_warning_excludes_backend_details(caplog):
    verifier = Mock()
    verifier.verify.side_effect = ValueError("synthetic-private-detail")
    with caplog.at_level(logging.WARNING, logger=LicenseKeyManager.__module__):
        assert not LicenseKeyManager.verify_signature(b"data", b"invalid", verifier)
    assert "Signature verification failed" in caplog.text
    assert "synthetic-private-detail" not in caplog.text


@pytest.fixture(scope="module")
def synthetic_license():
    """Only the temporary public key and synthetic token reach the verifier."""
    signing_key, public_key = LicenseKeyManager.generate_rsa_key_pair()
    public_der = public_key.public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    data = b"02:00:00:00:00:012030-01-02 12:00:00"
    signed = data + LicenseKeyManager.sign_data(data, signing_key)
    return base64.b64encode(public_der), base64.b64encode(signed).decode("ascii")


@pytest.mark.parametrize(("scenario", "valid"), [
    ("at-expiry", True), ("expired", False), ("clock-forward", False),
    ("clock-backward", True), ("new-adapter", False), ("bad-signature", False),
    ("malformed", False), ("missing", False),
])
def test_offline_opt_in_enforces_only_local_verdict_and_allows_recovery(
    desktop, monkeypatch, synthetic_license, scenario, valid,
):
    public_key, encoded_license = synthetic_license
    monkeypatch.setenv(bootstrap.LICENSE_MODE_ENV, "on")
    monkeypatch.setattr(license_bootstrap, "public_key_b64", public_key)
    expiry = datetime(2030, 1, 2, 12)
    clock = Mock(wraps=datetime)
    clock.now.return_value = expiry + {
        "expired": timedelta(seconds=1), "clock-forward": timedelta(days=365),
        "clock-backward": timedelta(days=-365),
    }.get(scenario, timedelta())
    monkeypatch.setattr(license_key_manager, "datetime", clock)
    monkeypatch.setattr(license_bootstrap, "datetime", clock)
    node = Mock(return_value=0x020000000002 if scenario == "new-adapter" else 0x020000000001)
    monkeypatch.setattr(license_key_manager.uuid, "getnode", node)
    path = Path("license.key")
    if scenario == "bad-signature":
        raw = base64.b64decode(encoded_license)
        encoded_license = base64.b64encode(raw[:-1] + bytes([raw[-1] ^ 1])).decode("ascii")
    elif scenario == "malformed":
        encoded_license = "invalid!"
    if scenario != "missing":
        path.write_text(encoded_license, encoding="ascii")

    assert bootstrap.bootstrap_application() == (0 if valid else 1)
    if valid:
        days = (expiry - clock.now.return_value).days
        desktop.assert_called_once_with(bootstrap.VersionDate.VERSION_LABEL, days)
        bootstrap.show_invalid_license_message.assert_not_called()
    else:
        desktop.assert_not_called()
        bootstrap.show_invalid_license_message.assert_called_once()
    if scenario == "missing":
        assert not path.exists()
    else:
        assert path.read_text(encoding="ascii") == encoded_license

    # A corrected clock or restored adapter works immediately with verification still on.
    if scenario in {"clock-forward", "new-adapter"}:
        clock.now.return_value = expiry - timedelta(days=1)
        node.return_value = 0x020000000001
        assert bootstrap.bootstrap_application() == 0
        desktop.assert_called_once_with(bootstrap.VersionDate.VERSION_LABEL, 1)

    # Clearing an inherited opt-in always recovers without editing the file or device.
    desktop.reset_mock()
    bootstrap.show_invalid_license_message.reset_mock()
    node.reset_mock()
    clock.reset_mock()
    monkeypatch.delenv(bootstrap.LICENSE_MODE_ENV)
    assert bootstrap.bootstrap_application() == 0
    desktop.assert_called_once_with(bootstrap.VersionDate.VERSION_LABEL, None)
    desktop.return_value.show.assert_called_once_with()
    bootstrap.show_invalid_license_message.assert_not_called()
    node.assert_not_called()
    clock.now.assert_not_called()
    socket.create_connection.assert_not_called()


@pytest.mark.parametrize("failure", ["clock", "file"])
def test_verified_launch_survives_unavailable_countdown(monkeypatch, desktop, synthetic_license, failure):
    public_key, encoded_license = synthetic_license
    monkeypatch.setenv(bootstrap.LICENSE_MODE_ENV, "on")
    monkeypatch.setattr(license_bootstrap, "public_key_b64", public_key)
    monkeypatch.setattr(LicenseKeyManager, "generate_hardware_id", lambda: "02:00:00:00:00:01")
    clock = Mock(wraps=datetime)
    clock.now.side_effect = [datetime(2030, 1, 1), OSError("clock unavailable")]
    monkeypatch.setattr(license_key_manager, "datetime", clock)
    monkeypatch.setattr(license_bootstrap, "datetime", clock)
    reads = [encoded_license, PermissionError() if failure == "file" else encoded_license]
    monkeypatch.setattr(LicenseKeyManager, "read_license_key_file", Mock(side_effect=reads))
    assert bootstrap.bootstrap_application() == 0
    desktop.assert_called_once_with(bootstrap.VersionDate.VERSION_LABEL, None)
    bootstrap.show_invalid_license_message.assert_not_called()


def test_bundled_verification_keys_are_public_only():
    for source in (app_assets, base64_encoded_files, license_bootstrap):
        der = base64.b64decode(source.public_key_b64, validate=True)
        key = serialization.load_der_public_key(der)
        assert isinstance(key, rsa.RSAPublicKey)
        assert key.key_size == 2048
        canonical = key.public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        if der != canonical:
            pytest.fail(f"Unexpected bytes in {source.__name__} verification key")


def _contains_private_key(raw):
    if re.search(rb"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----", raw):
        return True
    if not raw.startswith(b"\x30\x82"):
        return False
    try:
        serialization.load_der_private_key(raw, password=None)
    except ValueError:
        return False
    except TypeError:  # Encrypted key requiring a password.
        return True
    return True


def test_signing_material_guard_detects_ephemeral_key():
    private_key, _ = LicenseKeyManager.generate_rsa_key_pair()
    for encoding in (serialization.Encoding.PEM, serialization.Encoding.DER):
        assert _contains_private_key(private_key.private_bytes(
            encoding, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
        ))


def test_no_signing_material_in_license_or_asset_literals():
    # AST joins the adjacent Base64 fragments used in app_assets. Report only file/line.
    for source in (bootstrap, license_bootstrap, license_key_manager, app_assets, base64_encoded_files):
        path = Path(source.__file__)
        for node in ast.walk(ast.parse(path.read_bytes())):
            if not isinstance(node, ast.Constant) or not isinstance(node.value, (str, bytes)):
                continue
            raw = node.value.encode() if isinstance(node.value, str) else node.value
            if _contains_private_key(raw):
                pytest.fail(f"Private key in {path.name}:{node.lineno}")
            compact = b"".join(raw.split())
            if re.fullmatch(rb"[A-Za-z0-9+/]{64,}={0,2}", compact) and len(compact) % 4 == 0:
                if _contains_private_key(base64.b64decode(compact, validate=True)):
                    pytest.fail(f"Encoded private key in {path.name}:{node.lineno}")
