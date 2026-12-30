"""Shared pieces of the fetch tests: mock servers and reply builders.

Nothing here awaits, so the async tests and the sync tests generated from them
use the same helpers.
"""

import contextlib
import json
import socket
import threading
import time
from collections.abc import AsyncIterator, Iterator, Mapping, Sequence
from contextlib import contextmanager
from typing import Any

import httpx2

ORIGIN = "https://api.example.org"
BASE = f"{ORIGIN}/v2"
SIGNED = "https://storage.googleapis.com/bucket/object?X-Goog-Signature=redacted"


def json_response(
    status: int, body: object, headers: Mapping[str, str] | None = None
) -> httpx2.Response:
    content_type = "application/problem+json" if status >= 400 else "application/json"
    return httpx2.Response(
        status,
        headers={"content-type": content_type, **(headers or {})},
        content=json.dumps(body).encode(),
    )


def problem(
    status: int,
    code: str,
    *,
    retryable: bool = False,
    headers: Mapping[str, str] | None = None,
) -> httpx2.Response:
    return json_response(
        status,
        {
            "type": f"/codes/{code}",
            "title": code,
            "status": status,
            "detail": f"refused with {code}",
            "code": code,
            "trace_id": "trace",
            "retryable": retryable,
        },
        headers,
    )


class Body(httpx2.SyncByteStream, httpx2.AsyncByteStream):
    """A response body served piece by piece, counting the pieces read."""

    def __init__(self, pieces: Sequence[bytes] | Iterator[bytes]) -> None:
        self._pieces = iter(pieces)
        self.read = 0

    def __iter__(self) -> Iterator[bytes]:
        for piece in self._pieces:
            self.read += 1
            yield piece

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for piece in self:
            yield piece


def redirect(location: str = SIGNED) -> httpx2.Response:
    return httpx2.Response(302, headers={"location": location})


def parquet(data: bytes) -> httpx2.Response:
    return httpx2.Response(
        200, headers={"content-type": "application/vnd.apache.parquet"}, content=data
    )


class Server:
    """Serves queued responses and records the requests that took them."""

    def __init__(self, *responses: httpx2.Response | Exception) -> None:
        self.responses = list(responses)
        self.requests: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if not self.responses:
            raise AssertionError(f"unexpected {request.method} {request.url}")
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    def calls(self) -> list[str]:
        return [f"{r.method} {r.url.copy_with(query=None)}" for r in self.requests]

    def body(self, index: int) -> Any:
        return json.loads(self.requests[index].content)


@contextmanager
def stalling_server(*, first_chunk_after: float) -> Iterator[str]:
    """Serve one response that sends its headers, one body chunk after
    `first_chunk_after` seconds, and then nothing until the block ends.

    Yields:
        The server's `http://127.0.0.1:<port>`.
    """
    done = threading.Event()
    listener = socket.create_server(("127.0.0.1", 0))

    def serve() -> None:
        connection, _ = listener.accept()
        with connection:
            connection.recv(65536)
            connection.sendall(
                b"HTTP/1.1 200 OK\r\ncontent-type: application/json\r\n"
                b"transfer-encoding: chunked\r\n\r\n"
            )
            time.sleep(first_chunk_after)
            connection.sendall(b"1\r\n{\r\n")
            done.wait()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{listener.getsockname()[1]}"
    finally:
        done.set()
        thread.join(timeout=5)
        listener.close()


@contextmanager
def trickling_server(*, chunks: int, every: float) -> Iterator[str]:
    """Serve one 200 that sends its headers at once and then `chunks` one-byte
    chunks, each `every` seconds after the last, stopping when the block ends or
    the client hangs up.

    Yields:
        The server's `http://127.0.0.1:<port>`.
    """
    done = threading.Event()
    listener = socket.create_server(("127.0.0.1", 0))

    def serve() -> None:
        connection, _ = listener.accept()
        # A client that gave up on the body closes its end mid-send.
        with connection, contextlib.suppress(OSError):
            connection.recv(65536)
            connection.sendall(
                b"HTTP/1.1 200 OK\r\ncontent-type: application/octet-stream\r\n"
                b"transfer-encoding: chunked\r\n\r\n"
            )
            for index in range(chunks):
                if done.wait(every):
                    return
                connection.sendall(b"1\r\n" + bytes([index % 256]) + b"\r\n")
            connection.sendall(b"0\r\n\r\n")

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{listener.getsockname()[1]}"
    finally:
        done.set()
        thread.join(timeout=5)
        listener.close()


@contextmanager
def silent_server(*, close_after: float) -> Iterator[str]:
    """Accept one connection, send nothing on it, and close it after
    `close_after` seconds, so a client that waits on the TLS handshake fails
    then rather than hanging.

    Yields:
        The server's `https://127.0.0.1:<port>`.
    """
    listener = socket.create_server(("127.0.0.1", 0))

    def serve() -> None:
        connection, _ = listener.accept()
        with connection:
            time.sleep(close_after)

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        yield f"https://127.0.0.1:{listener.getsockname()[1]}"
    finally:
        thread.join(timeout=close_after + 5)
        listener.close()
