"""Spec 10.9: no API response or SSE payload carries what an agent privately thought or scored.

`full_loop_client` seeds a whole loop with FakeLLM through the API and the worker:
onboarding, practice dates, first drops with trailers, likes that open chats, messages with
a persona reply, premieres watched solo and together with reactions, a recap and "Likes you".
Then every GET route is called as each tester, every SSE stream is drained for 2 s, and
`assert_no_private` runs on every payload. A GET route that is neither walked nor skipped
here with a reason fails the test, so a route added later cannot escape the walk.
"""

import asyncio
import itertools
import json
import string

import httpx

from access_cases import ACCESS_CASES
from date_fixtures import auth, parse_sse
from full_loop import PRIVATE_MARKERS, FullLoop
from helpers import TEST_DSN, all_
from pebblin_api.privacy import assert_no_private
from pebblin_core.config import Settings

DRAIN_SECONDS = 2.0

# GET routes not walked, each with its reason.
SKIPPED = {
    "/docs": "HTML documentation page, not app data",
    "/docs/oauth2-redirect": "HTML documentation page, not app data",
    "/redoc": "HTML documentation page, not app data",
}
# GET routes mounted only when `dev_mode` is on. None today: every dev route is a POST or a
# DELETE. One added later must be walked or listed here with the reason "dev-only".
DEV_ONLY: dict[str, str] = {}
SSE = {"/events", "/dates/{date_id}/stream", "/premieres/{date_id}/stream"}
# Streams with a cursor start from the beginning, so every stored event is replayed.
SSE_QUERY = {"/events": "?after_id=0"}


def get_routes(app) -> set[str]:
    from fastapi.routing import iter_route_contexts

    return {
        route.path
        for route in iter_route_contexts(app.routes)
        if "GET" in (route.methods or ())
    }


def params_of(template: str) -> list[str]:
    return [name for _, name, _, _ in string.Formatter().parse(template) if name]


def check_text(where: str, text: str) -> None:
    for marker in PRIVATE_MARKERS:
        assert marker not in text, f"{where}: private text {marker!r} in the response"


async def drain(live_url: str, path: str, token: str) -> list[dict]:
    """Every event the stream sends within `DRAIN_SECONDS`, or until it ends."""
    events, buffer = [], ""
    async with httpx.AsyncClient(base_url=live_url, timeout=30) as http:
        async with http.stream("GET", path, headers=auth(token)) as response:
            if response.status_code != 200:
                await response.aread()
                return [{"status": response.status_code, "body": response.text}]
            assert response.headers["content-type"].startswith("text/event-stream")
            try:
                async with asyncio.timeout(DRAIN_SECONDS):
                    async for chunk in response.aiter_text():
                        buffer += chunk
            except TimeoutError:
                pass
    check_text(path, buffer)
    complete = buffer[: buffer.rfind("\n\n") + 2] if "\n\n" in buffer else ""
    events = parse_sse(complete)
    return [{"status": 200, **event} for event in events] or [{"status": 200}]


async def test_no_private_anywhere(full_loop_client: FullLoop):
    loop = full_loop_client
    await loop.check_seeded()

    routes = get_routes(loop.app)
    assert all(reason for reason in SKIPPED.values())
    unregistered = {
        t for t in routes if params_of(t) and t not in {c.path_template for c in ACCESS_CASES}
    }
    assert not unregistered, f"GET routes with ids but no access case: {unregistered}"

    walked: dict[str, list[int]] = {}
    data_events = dict.fromkeys(SSE, 0)
    for template in sorted(routes - SKIPPED.keys()):
        names = params_of(template)
        missing = [name for name in names if not loop.params.get(name)]
        assert not missing, f"{template}: the loop seeded no {missing}"
        combos = itertools.product(*(loop.params[name] for name in names))
        for values, (who, token) in itertools.product(combos, loop.callers.items()):
            path = template.format(**dict(zip(names, values)))
            where = f"GET {path} as {who}"
            if template in SSE:
                for event in await drain(loop.live_url, path + SSE_QUERY.get(template, ""), token):
                    walked.setdefault(template, []).append(event["status"])
                    if "data" in event:
                        data_events[template] += event.get("event") != "ready"  # no content
                        assert_no_private(event["data"])
                        check_text(where, json.dumps(event["data"]))
                continue
            response = await loop.client.get(path, headers=auth(token))
            walked.setdefault(template, []).append(response.status_code)
            assert response.status_code < 500, f"{where}: {response.status_code}"
            if response.headers.get("content-type", "").startswith("application/json"):
                assert_no_private(response.json())
                check_text(where, response.text)

    not_walked = routes - SKIPPED.keys() - walked.keys()
    assert not not_walked, f"GET routes neither walked nor skipped with a reason: {not_walked}"
    # A walk that only ever met refusals would prove nothing.
    unreached = {t for t, statuses in walked.items() if 200 not in statuses}
    assert not unreached, f"GET routes that never answered 200: {unreached}"
    # Nor would a stream that only ever sent keep-alives: each must carry real events.
    silent = {t for t, count in data_events.items() if count == 0}
    assert not silent, f"SSE streams that sent no data event: {silent}"


async def test_dev_routes_add_no_get(full_loop_client: FullLoop):
    """Dev routes exist only with `dev_mode` on; any GET among them must be listed."""
    from pebblin_api.app import create_app

    dev_app = create_app(Settings(_env_file=None, database_url=TEST_DSN, dev_mode=True))
    extra = get_routes(dev_app) - get_routes(full_loop_client.app)
    assert extra <= DEV_ONLY.keys(), f"dev-only GET routes neither walked nor listed: {extra}"
    assert all(reason == "dev-only" for reason in DEV_ONLY.values())


async def test_the_loop_stores_private_data(full_loop_client: FullLoop):
    """The walk means something only if the database holds what must not leak."""
    db = full_loop_client.db
    [(thoughts, deltas)] = await all_(
        db,
        "SELECT count(*) FILTER (WHERE inner_thought LIKE 'PRIVATE-THOUGHT%%'), "
        "count(*) FILTER (WHERE interest_delta <> 0) FROM date_turns",
    )
    assert thoughts > 0 and deltas > 0
    [(trailer_signals,)] = await all_(db, "SELECT count(*) FROM trailers WHERE signals ? 'reciprocity'")
    [(review_signals,)] = await all_(
        db, "SELECT count(*) FROM premiere_reviews WHERE signals ? 'reciprocity'"
    )
    assert trailer_signals >= 3 and review_signals == 2
