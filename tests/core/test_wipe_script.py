"""scripts/wipe.ps1, tested without ever running its destructive steps.

Every run here passes `-WhatIf`, and also shadows `docker`, `Remove-Item` and
`Get-ChildItem` with harmless functions (PowerShell resolves a function before a cmdlet or
an executable), so even a broken `-WhatIf` could not reach the shared database container or
the real photo folder.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "wipe.ps1"
POWERSHELL = shutil.which("powershell.exe") or shutil.which("pwsh")
SHADOWS = (
    "function docker { 'FAKE docker ' + ($args -join ' ') }; "
    "function Remove-Item { 'FAKE Remove-Item' }; "
    "function Get-ChildItem { 'FAKE Get-ChildItem' }; "
)

pytestmark = pytest.mark.skipif(POWERSHELL is None, reason="needs PowerShell")


def dry_run(typed: str) -> subprocess.CompletedProcess:
    command = f"{SHADOWS}& '{SCRIPT}' -WhatIf; exit $LASTEXITCODE"
    return subprocess.run(
        [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", command],
        input=typed + "\n", capture_output=True, text=True, timeout=60,
    )


def test_script_names_the_right_targets():
    text = SCRIPT.read_text(encoding="utf-8")
    assert "$Photos = 'C:\\dev\\pebblin-data\\photos'" in text
    assert "docker compose -f $Compose down -v" in text
    assert "Join-Path (Split-Path $PSScriptRoot -Parent) 'docker\\compose.yml'" in text
    # The prompt (PowerShell shows it on the console, not on redirected output) and the
    # exact, case-sensitive comparison, before anything else happens.
    assert "Read-Host 'Type WIPE to delete everything'" in text
    assert "if ($answer -cne 'WIPE')" in text
    assert text.index("-cne 'WIPE'") < text.index("if ($WhatIf)") < text.index("down -v\n")
    # Plain names, so the shadows above stand in for them.
    assert "Microsoft.PowerShell" not in text and "docker.exe" not in text


def test_wipe_typed_prints_the_commands_and_deletes_nothing():
    result = dry_run("WIPE")
    assert result.returncode == 0, result.stdout + result.stderr
    out = result.stdout
    assert "What if: docker compose -f" in out and "compose.yml\" down -v" in out
    assert "What if: delete everything inside C:\\dev\\pebblin-data\\photos" in out
    assert "Nothing was deleted (-WhatIf)." in out
    assert "FAKE" not in out  # with -WhatIf, not even the stand-ins are called


@pytest.mark.parametrize("typed", ["wipe", "Wipe", "WIPE ", " WIPE", "WIPE!", "yes", "", "y"])
def test_anything_but_exactly_wipe_is_refused(typed):
    result = dry_run(typed)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Nothing was deleted." in result.stdout
    assert "What if" not in result.stdout and "FAKE" not in result.stdout
