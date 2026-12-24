"""Who may call each route that takes an id. Every such route needs a case in `ACCESS_CASES`.

`owner_fixture` names a fixture that creates the resource and returns `Owned`.
"""

from dataclasses import dataclass, field
from typing import Literal

from fastapi.routing import iter_route_contexts


@dataclass(frozen=True)
class AccessCase:
    method: str
    path_template: str
    owner_fixture: str
    expect_other: Literal[403, 404] = 404
    # "owner": other users get `expect_other`. "self": the id indexes the caller's own
    # list, so there is no other-user case. "any_user": open to any signed-in user.
    scope: Literal["owner", "self", "any_user"] = "owner"
    body: dict | list | None = None


@dataclass
class Owned:
    token: str  # the session of the user entitled to the resource
    params: dict = field(default_factory=dict)  # fills the path template


ACCESS_CASES: list[AccessCase] = [
    AccessCase("GET", "/photos/{key}", "owned_profile_photo"),
    AccessCase("GET", "/photos/{key}", "owned_interest_photo"),
    AccessCase("DELETE", "/me/profile-photos/{photo_id}", "owned_profile_photo"),
    AccessCase("DELETE", "/me/interest-photos/{photo_id}", "owned_interest_photo"),
    AccessCase("PATCH", "/me/tags/{photo_tag_id}", "owned_tag", body={"status": "accepted"}),
    AccessCase("GET", "/dates/{date_id}/turns", "done_date"),
    AccessCase("GET", "/dates/{date_id}/stream", "done_date"),
    AccessCase(
        "POST",
        "/practice/{date_id}/corrections",
        "done_date",
        body=[{"turn_idx": 0, "reason": "too_formal"}],
    ),
    AccessCase("DELETE", "/me/style-notes/{i}", "owned_style_note", scope="self"),
    AccessCase("GET", "/activity", "owned_activity", scope="self"),
    AccessCase("GET", "/chats/{chat_id}", "owned_chat"),
    AccessCase("GET", "/chats/{chat_id}/messages", "owned_chat"),
    AccessCase("POST", "/chats/{chat_id}/messages", "owned_chat", body={"body": "Hello!"}),
    AccessCase("POST", "/chats/{chat_id}/unmatch", "owned_chat"),
    AccessCase("POST", "/users/{user_id}/block", "blockable_user", scope="any_user"),
    AccessCase("GET", "/premieres/{date_id}", "ready_premiere"),
    AccessCase("POST", "/premieres/{date_id}/together", "ready_premiere"),
    AccessCase("POST", "/premieres/sessions/{session_id}/join", "invited_session"),
    AccessCase("POST", "/premieres/{date_id}/solo", "ready_premiere"),
    AccessCase("GET", "/premieres/{date_id}/reactions", "ready_premiere"),
    AccessCase(
        "POST", "/premieres/{date_id}/reactions", "ready_premiere",
        body={"turn_idx": 1, "kind": "laugh"},
    ),
    AccessCase("GET", "/premieres/{date_id}/stream", "watched_premiere"),
    AccessCase("POST", "/premieres/{date_id}/finished", "ready_premiere"),
    AccessCase("GET", "/premieres/{date_id}/recap", "ready_premiere"),
    AccessCase("POST", "/drop/{item_id}", "owned_drop_item", body={"action": "pass"}),
    # Only someone who has liked the caller: anyone else is a 404.
    AccessCase("POST", "/likes-you/{user_id}", "liker", body={"action": "pass"}),
]


def unregistered_routes(app, cases: list[AccessCase]) -> set[tuple[str, str]]:
    """The (method, path) of every route with a path parameter that has no case."""
    routes = {
        (method, route.path)
        for route in iter_route_contexts(app.routes)
        if "{" in (route.path or "")
        for method in set(route.methods or ()) - {"HEAD", "OPTIONS"}
    }
    return routes - {(case.method, case.path_template) for case in cases}


async def check_access(client, case: AccessCase, owned: Owned, other_token: str) -> None:
    async def call(token: str | None) -> int:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        path = case.path_template.format(**owned.params)
        response = await client.request(case.method, path, headers=headers, json=case.body)
        return response.status_code

    refused = (401, 403, 404, 405)
    assert (status := await call(None)) == 401, f"signed out: {status}"
    if case.scope == "owner":
        assert (status := await call(other_token)) == case.expect_other, f"other user: {status}"
    elif case.scope == "any_user":
        status = await call(other_token)
        assert status not in refused and status < 500, f"other user: {status}"
    if case.scope != "any_user":
        # Last, because it may delete the resource. It proves the refusals above are not
        # just a resource that was never there.
        status = await call(owned.token)
        assert status not in refused and status < 500, f"owner: {status}"
