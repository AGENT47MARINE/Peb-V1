"""The eval scripts' tests. `scripts/` goes on the path, so a test imports `eval_leak` as
the script itself imports `eval_common`."""

import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
