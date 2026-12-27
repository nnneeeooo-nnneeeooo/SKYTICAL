"""Build once for isolated, read-only site checks. Standalone tests still build."""
from datetime import datetime
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

CLOCK = "SKYTICAL_TEST_SITE_STARTED"


def shared_start():
    value = os.environ.get(CLOCK)
    return datetime.fromisoformat(value) if value else None


def ensure_site(build):
    started = shared_start()
    if started is not None:
        assert (build.SITE_DIR / "index.html").is_file()
        return started
    started = build.now_utc()
    with patch.object(build, "now_utc", return_value=started):
        assert build.main() == 0
    return started


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root / "pipeline"))
    import build

    if not sys.argv[1:]:
        sys.exit("Pass the read-only site suites explicitly")
    # Never reuse a previous run's output. Pass the clock only to these children.
    os.environ.pop(CLOCK, None)
    started = ensure_site(build)
    sys.exit(subprocess.call(
        [sys.executable, "-m", "pytest", "-q", "--durations=10", *sys.argv[1:]],
        cwd=root, env=dict(os.environ, **{CLOCK: started.isoformat()})))
