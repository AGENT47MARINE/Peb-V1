"""One `LISTEN pebblin` connection for the whole API process, fanned out in memory.

The worker and the API send `NOTIFY pebblin, '{"ch": "<channel>", ...}'` after committing.
Each open stream subscribes to its channel and treats a message as a cue to read the
database from where it last was, so a message dropped or missed costs nothing but delay.
"""

import asyncio
import json
import logging

import psycopg
from psycopg import AsyncConnection

from pebblin_core.activity import CHANNEL

log = logging.getLogger(__name__)

QUEUE_SIZE = 256


class EventHub:
    def __init__(self, dsn: str, *, retry_seconds: float = 1.0) -> None:
        self._dsn = dsn
        self._retry_seconds = retry_seconds
        self._subscribers: dict[str, set[asyncio.Queue]] = {}
        self._conn: AsyncConnection | None = None
        self._task: asyncio.Task | None = None

    async def start(self) -> None:
        """Listen before returning, so nothing sent after start is missed."""
        self._conn = await self._connect()
        self._task = asyncio.create_task(self._run(), name="event-hub")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        if self._conn is not None:
            await self._conn.close()

    def subscribe(self, channel: str) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue(QUEUE_SIZE)
        self._subscribers.setdefault(channel, set()).add(queue)
        return queue

    def unsubscribe(self, channel: str, queue: asyncio.Queue) -> None:
        queues = self._subscribers.get(channel, set())
        queues.discard(queue)
        if not queues:
            self._subscribers.pop(channel, None)

    def subscribers(self, channel: str) -> int:
        return len(self._subscribers.get(channel, ()))

    async def _connect(self) -> AsyncConnection:
        conn = await AsyncConnection.connect(
            self._dsn, autocommit=True, application_name="pebblin-hub"
        )
        await conn.execute(f"LISTEN {CHANNEL}")
        return conn

    async def _run(self) -> None:
        while True:
            try:
                async for note in self._conn.notifies():
                    self._dispatch(note.payload)
            except psycopg.Error:
                log.warning("event hub lost its connection; reconnecting")
            await self._reconnect()

    async def _reconnect(self) -> None:
        await self._conn.close()
        while True:
            await asyncio.sleep(self._retry_seconds)
            try:
                self._conn = await self._connect()
                break
            except psycopg.Error:
                log.warning("event hub cannot reach the database yet")
        # Anything sent while the hub was away was missed: every stream reads again.
        for channel, queues in self._subscribers.items():
            for queue in queues:
                self._offer(queue, {"ch": channel, "resync": True})

    def _dispatch(self, payload: str) -> None:
        try:
            message = json.loads(payload)
            channel = message["ch"]
        except (ValueError, TypeError, KeyError):
            log.warning("event hub ignored a malformed notification")
            return
        for queue in self._subscribers.get(channel, ()):
            self._offer(queue, message)

    @staticmethod
    def _offer(queue: asyncio.Queue, message: dict) -> None:
        try:
            queue.put_nowait(message)
        except asyncio.QueueFull:
            pass  # the stream has unread cues already, and will read everything new anyway
