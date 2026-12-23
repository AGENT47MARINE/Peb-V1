import httpx
import pytest
from fastapi import APIRouter, FastAPI, HTTPException

from access_cases import ACCESS_CASES, AccessCase, Owned, check_access, unregistered_routes


@pytest.fixture(params=ACCESS_CASES, ids=lambda case: f"{case.method} {case.path_template}")
def access(request):
    """A registered case and its resource. Synchronous, so it can request async fixtures."""
    return request.param, request.getfixturevalue(request.param.owner_fixture)


async def test_registered_route_checks_access(client, access):
    case, owned = access
    response = await client.post("/auth/signup", json={"username": "intruder", "pin": "1234"})
    await check_access(client, case, owned, response.json()["token"])


def test_every_param_route_in_access_registry(app):
    assert unregistered_routes(app, ACCESS_CASES) == set()


# The harness is tested against a stand-in app, so it is known to fail when it should.


def stub_app(*, checks_owner: bool) -> FastAPI:
    router = APIRouter(prefix="/things")

    @router.get("/{thing_id}")
    def thing(thing_id: int, authorization: str | None = None):
        return {}

    @router.delete("/{thing_id}", include_in_schema=False)
    def drop(thing_id: int):
        return {}

    app = FastAPI()
    app.include_router(router)

    @app.middleware("http")
    async def guard(request, call_next):
        from fastapi.responses import Response

        user = request.headers.get("authorization", "").removeprefix("Bearer ")
        if not user:
            return Response(status_code=401)
        if checks_owner and user != "owner":
            return Response(status_code=404)
        return await call_next(request)

    return app


def test_unregistered_param_routes_are_named():
    app = stub_app(checks_owner=True)
    case = AccessCase("GET", "/things/{thing_id}", "owned_thing")
    assert unregistered_routes(app, []) == {
        ("GET", "/things/{thing_id}"),
        ("DELETE", "/things/{thing_id}"),
    }
    assert unregistered_routes(app, [case]) == {("DELETE", "/things/{thing_id}")}


async def run_case(app, **case_fields):
    case = AccessCase("GET", "/things/{thing_id}", "unused", **case_fields)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        await check_access(client, case, Owned("owner", {"thing_id": 1}), "intruder")


async def test_check_access_passes_a_guarded_route():
    await run_case(stub_app(checks_owner=True))


async def test_check_access_catches_a_route_that_skips_ownership():
    with pytest.raises(AssertionError, match="other user: 200"):
        await run_case(stub_app(checks_owner=False))


async def test_check_access_self_and_any_user_scopes():
    await run_case(stub_app(checks_owner=True), scope="self")
    await run_case(stub_app(checks_owner=False), scope="any_user")
    with pytest.raises(AssertionError, match="other user: 404"):
        await run_case(stub_app(checks_owner=True), scope="any_user")


async def test_check_access_catches_a_route_open_to_the_signed_out():
    with pytest.raises(AssertionError, match="signed out: 200"):
        await run_case(FastAPI(routes=stub_app(checks_owner=True).routes[-1:]), scope="self")
