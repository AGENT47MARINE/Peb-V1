import subprocess
import sys


def test_api_never_imports_llm():
    """In a subprocess: other tests may already have imported the gateway into this one."""
    code = (
        "import pebblin_api.main, pebblin_api.app, sys; "
        "assert 'pebblin_core.llm' not in sys.modules"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
