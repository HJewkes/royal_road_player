"""publish_feed.py's command line must never reach R2 on --help or a bad flag.

Regression for A-60: flags were read off sys.argv by hand, so --help (or any
typo) fell through to a real upload. Every test mocks the R2 boundary.
"""
import importlib.util
import io
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "publish_feed.py"


@pytest.fixture
def publish_feed(monkeypatch, tmp_path):
    spec = importlib.util.spec_from_file_location("publish_feed_under_test", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    settings = SimpleNamespace(
        exports_dir=tmp_path / "exports",
        delivery_base_url="https://example.invalid",
        delivery_path_prefix="ab-test",
        r2_bucket="test-bucket",
    )
    module.get_settings = MagicMock(return_value=settings)
    module._upload_configured = MagicMock(return_value=True)
    module._build_feeds = MagicMock(return_value={"book": "<rss/>"})
    module._r2_client = MagicMock(name="r2_client")
    module._r2_client.return_value.get_object.return_value = {"Body": io.BytesIO(b"<rss/>")}
    module._remote_objects = MagicMock(return_value={})
    module.discover_episodes = MagicMock(return_value={})
    module._upload = MagicMock(name="upload")
    return module


def test_help_exits_zero_without_loading_settings_or_uploading(publish_feed, capsys):
    with pytest.raises(SystemExit) as exc:
        publish_feed.main(["--help"])

    assert exc.value.code == 0
    assert "--dry-run" in capsys.readouterr().out
    publish_feed.get_settings.assert_not_called()
    publish_feed._r2_client.assert_not_called()
    publish_feed._upload.assert_not_called()


def test_unknown_flag_exits_two_without_uploading(publish_feed):
    with pytest.raises(SystemExit) as exc:
        publish_feed.main(["--bogus"])

    assert exc.value.code == 2
    publish_feed.get_settings.assert_not_called()
    publish_feed._r2_client.assert_not_called()
    publish_feed._upload.assert_not_called()


def test_dry_run_never_uploads(publish_feed):
    assert publish_feed.main(["--dry-run"]) == 0

    publish_feed._upload.assert_not_called()


def test_no_upload_never_builds_r2_client(publish_feed):
    assert publish_feed.main(["--no-upload"]) == 0

    publish_feed._r2_client.assert_not_called()
    publish_feed._upload.assert_not_called()
