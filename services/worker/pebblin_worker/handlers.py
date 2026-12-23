"""Job handlers by kind. Later tasks add theirs to `HANDLERS`."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from psycopg import AsyncConnection

from pebblin_core.config import Settings
from pebblin_core.jobs import Job


@dataclass
class Deps:
    """What handlers and ticks share. Models stay None until first needed."""

    settings: Settings
    llm: Any = None  # the pebblin_core.llm gateway
    cpu_models: Any = None


# A handler commits its own writes before any NOTIFY; what it leaves open is committed
# when it returns and rolled back when it raises.
Handler = Callable[[AsyncConnection, Job, Deps], Awaitable[None]]

HANDLERS: dict[str, Handler] = {}
