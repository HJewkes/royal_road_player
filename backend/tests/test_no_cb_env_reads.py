"""The voice comes from typed settings only, never from the spike's CB_* variables."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CB_NAME = re.compile(r"\bCB_[A-Z0-9_]+")


def test_no_cb_environment_variable_is_named():
    """Catches a spike hack pasted back, e.g. os.environ.get("CB_PITCH_RANGE")."""
    sources = [p for tree in ("backend/src", "scripts") for p in (ROOT / tree).rglob("*") if p.suffix in {".py", ".sh"}]

    found = {f"{p.relative_to(ROOT)}: {name}" for p in sources for name in CB_NAME.findall(p.read_text(encoding="utf-8"))}

    assert sources
    assert not found
