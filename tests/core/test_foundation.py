import asyncio
import sys
from pathlib import Path

from pebblin_core.winloop import use_selector_loop


def test_selector_loop_on_windows():
    use_selector_loop()
    if sys.platform == "win32":
        assert isinstance(asyncio.get_event_loop_policy(), asyncio.WindowsSelectorEventLoopPolicy)


async def test_extensions(raw_conn):
    await raw_conn.execute("CREATE EXTENSION IF NOT EXISTS vector; CREATE EXTENSION IF NOT EXISTS postgis;")
    v = (await (await raw_conn.execute("SELECT extversion FROM pg_extension WHERE extname='vector'")).fetchone())[0]
    assert tuple(map(int, v.split(".")[:2])) >= (0, 8)


def test_repo_not_in_onedrive():
    assert "onedrive" not in str(Path(__file__).resolve()).lower()


def test_torch_is_cpu_build():
    import torch

    assert torch.version.cuda is None
