"""Run unit tests with dummy configuration and no external network access."""
import os
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root))
    sys.path.insert(0, str(root / "tests"))
    dummy_env = {
        "APP_ENV": "local",
        "DATABASE_URL": "sqlite://",
        "SECRET_KEY": "offline-unit-test-key-not-for-use",
        "INTERNAL_API_TOKEN": "offline-unit-test-token-not-for-use",
        "OPENAI_API_KEY": "",
        "AWS_ACCESS_KEY_ID": "offline-test",
        "AWS_SECRET_ACCESS_KEY": "offline-test",
        "AWS_EC2_METADATA_DISABLED": "true",
        "S3_BUCKET": "offline-test",
        "PUBLIC_BASE_URL": "https://example.invalid",
        "MAKE_GENERATION_WEBHOOK_URL": "https://example.invalid/webhook",
        "MAKE_FILE_GATEWAY": "false",
    }
    # Avoid loading the developer's .env; relative test assets use __file__.
    original_cwd = Path.cwd()
    with tempfile.TemporaryDirectory() as scratch, patch.dict(os.environ, dummy_env):
        try:
            os.chdir(scratch)
            with (
                patch.object(socket.socket, "connect", side_effect=AssertionError("Network disabled in unit tests")),
                patch.object(socket.socket, "connect_ex", side_effect=AssertionError("Network disabled in unit tests")),
                patch.object(socket, "getaddrinfo", side_effect=AssertionError("DNS disabled in unit tests")),
                patch.object(socket, "create_connection", side_effect=AssertionError("Network disabled in unit tests")),
            ):
                suite = unittest.defaultTestLoader.discover(str(root / "tests"), pattern="test_*.py")
                result = unittest.TextTestRunner(verbosity=1).run(suite)
                return 0 if result.wasSuccessful() else 1
        finally:
            os.chdir(original_cwd)


if __name__ == "__main__":
    raise SystemExit(main())
