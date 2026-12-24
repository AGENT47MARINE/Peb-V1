"""Bounds how large a request body may be, before anything reads or stores it: a photo
upload's by the photo limit, every other request's by `MAX_BODY_BYTES`.

FastAPI reads the whole body before a route, or even its sign-in check, runs, so the limit
has to sit in front of it.
"""

from fastapi import HTTPException
from fastapi.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

UPLOAD_PATHS = frozenset({"/me/profile-photos", "/me/interest-photos"})
FORM_OVERHEAD = 64 * 1024  # boundaries and part headers around the photo
MAX_BODY_BYTES = 64 * 1024
"""Any other request's body: the largest the app sends is a few kilobytes (final review C
minor)."""
TOO_LARGE = "That request is too large"


def too_large(max_photo_bytes: int) -> str:
    return f"That photo is larger than {max_photo_bytes // (1024 * 1024)} MB"


class UploadLimit:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        if scope["path"] in UPLOAD_PATHS:
            max_photo_bytes = scope["app"].state.settings.max_photo_bytes
            limit, detail = max_photo_bytes + FORM_OVERHEAD, too_large(max_photo_bytes)
        else:
            limit, detail = MAX_BODY_BYTES, TOO_LARGE
        length = dict(scope["headers"]).get(b"content-length", b"")
        if length.isdigit() and int(length) > limit:
            response = JSONResponse({"detail": detail}, 413)
            return await response(scope, receive, send)

        # The header may be missing or wrong, so also count what actually arrives.
        received = 0

        async def bounded_receive() -> Message:
            nonlocal received
            message = await receive()
            received += len(message.get("body", b""))
            if received > limit:
                raise HTTPException(413, detail)
            return message

        await self.app(scope, bounded_receive, send)
