"""A cap on the size of a request body, enforced before the application has read it all."""

from __future__ import annotations

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

_LIFT = "tuvl.body_limit.lift"


class BodyTooLargeError(Exception):
    """The bytes received so far are over the limit."""


def lift_body_limit(scope: Scope) -> None:
    """For a route that bounds its body itself (an upload, by the trigger's ``upload`` settings): called
    before it reads. The route decides, never a header: the caller writes those."""
    lift = scope.get(_LIFT)
    if lift is not None:
        lift()


class BodyLimitMiddleware:
    """Answers ``413`` to a request whose body is over *limit* bytes: at once by its ``Content-Length``,
    and otherwise by the bytes actually received (a chunked body declares no length).

    A multipart body is not judged by its declared length, because the route may be an upload, which has
    a cap of its own and says so with :func:`lift_body_limit`; on any other route it is cut off at *limit*
    like every body. Paths under *uncapped* (the dev API, which writes project files) are left alone."""

    def __init__(self, app: ASGIApp, limit: int, uncapped: tuple[str, ...] = ()) -> None:
        self.app = app
        self.limit = limit
        self.uncapped = uncapped

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or self.limit <= 0 or self._uncapped(scope["path"]):
            await self.app(scope, receive, send)
            return
        headers = dict(scope["headers"])
        multipart = headers.get(b"content-type", b"").lower().startswith(b"multipart/form-data")
        declared = headers.get(b"content-length", b"")
        if not multipart and declared.isdigit() and int(declared) > self.limit:
            await self._refuse(scope, receive, send)
            return

        received = 0
        capped = True
        over = False
        started = False

        def lift() -> None:
            nonlocal capped
            capped = False

        scope[_LIFT] = lift

        async def counted() -> Message:
            nonlocal received, over
            message = await receive()
            if capped and message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.limit:
                    over = True
                    raise BodyTooLargeError
            return message

        async def watched(message: Message) -> None:
            nonlocal started
            if over and not started:
                # FastAPI turns an error while it reads a declared body into its own 400
                return
            started = started or message["type"] == "http.response.start"
            await send(message)

        try:
            await self.app(scope, counted, watched)
        except Exception:
            if started or not over:
                raise
        if over and not started:
            await self._refuse(scope, receive, send)

    def _uncapped(self, path: str) -> bool:
        return any(path == prefix or path.startswith(f"{prefix}/") for prefix in self.uncapped)

    async def _refuse(self, scope: Scope, receive: Receive, send: Send) -> None:
        response = JSONResponse(
            {"detail": f"The request body is larger than {self.limit} bytes."}, status_code=413
        )
        await response(scope, receive, send)
