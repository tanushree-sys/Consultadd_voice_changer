"""Authenticated listener/engineer routes. Host controls remain local-only."""

import asyncio
import contextlib
import ipaddress
import json
from pathlib import Path
import queue
import secrets
from urllib.parse import urlsplit

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse

from rvc.realtime.bridge import BLOCK_SIZE, SAMPLE_RATE, bridge

router = APIRouter()
PAGE = Path(__file__).with_name("bridge_listener.html")


def trusted_transport(websocket):
    """Require TLS remotely; allow HTTP only on true loopback (e.g. SSH).

    The Host check also prevents a localhost reverse proxy from accidentally
    making plaintext remote access count as local access.
    """
    if websocket.url.scheme == "wss":
        return True
    try:
        peer = ipaddress.ip_address(websocket.client.host)
        host = websocket.url.hostname
        local_host = host == "localhost" or ipaddress.ip_address(host).is_loopback
        return peer.is_loopback and local_host
    except (ValueError, AttributeError):
        return False


def same_origin(websocket):
    origin = websocket.headers.get("origin", "")
    try:
        parsed = urlsplit(origin)
        expected_scheme = "https" if websocket.url.scheme == "wss" else "http"
        default_port = 443 if expected_scheme == "https" else 80
        return (
            parsed.scheme == expected_scheme
            and parsed.hostname == websocket.url.hostname
            and (parsed.port or default_port) == (websocket.url.port or default_port)
            and not parsed.username
            and not parsed.password
        )
    except ValueError:
        return False


def _page_response(path, microphone=False):
    nonce = secrets.token_urlsafe(24)
    blob_policy = " blob:" if microphone else ""
    worker_policy = "blob:" if microphone else "'none'"
    return HTMLResponse(
        path.read_text(encoding="utf-8").replace("__NONCE__", nonce),
        headers={
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
            "Permissions-Policy": (
                "microphone=(self), camera=()"
                if microphone
                else "microphone=(), camera=()"
            ),
            "Content-Security-Policy": (
                f"default-src 'none'; script-src 'nonce-{nonce}'{blob_policy}; "
                f"worker-src {worker_policy}; "
                "style-src 'unsafe-inline'; connect-src 'self'; "
                "frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
            ),
        },
    )


@router.get("/listen", response_class=HTMLResponse)
def listener_page():
    return _page_response(PAGE)


@router.get("/engineer", response_class=HTMLResponse)
def engineer_page():
    return _page_response(PAGE.with_name("bridge_engineer.html"), microphone=True)


async def _send_audio(websocket, target, engineer_permission=False):
    while True:
        if engineer_permission and not bridge.status()["engineer_microphone_allowed"]:
            await websocket.send_json(
                {
                    "type": "error",
                    "message": "Host revoked engineer microphone permission or stopped the session.",
                }
            )
            return
        try:
            frame = await asyncio.to_thread(target.get, True, 0.5)
        except queue.Empty:
            if not bridge.status()["active"]:
                return
            continue
        if frame is None:
            return
        await asyncio.wait_for(websocket.send_bytes(frame), timeout=2)


async def _receive_peer(websocket, listener_id, role):
    while True:
        message = await websocket.receive()
        if message["type"] == "websocket.disconnect":
            return
        if role != "engineer":
            raise PermissionError("This connection is listen-only.")
        if message.get("bytes") is not None:
            bridge.receive_engineer_audio(listener_id, message["bytes"])
            continue
        text = message.get("text", "")
        if len(text) > 1024:
            raise ValueError("Control message too large.")
        control = json.loads(text)
        if not isinstance(control, dict) or control.get("type") != "microphone":
            raise ValueError("Unknown engineer control message.")
        command_id = control.get("id")
        if command_id is not None and (
            type(command_id) is not int or not 0 <= command_id <= 2**53 - 1
        ):
            raise ValueError("Invalid microphone command id.")
        bridge.set_engineer_microphone(listener_id, control.get("enabled"))
        reply = {"type": "microphone_ack", "enabled": control["enabled"]}
        if command_id is not None:
            reply["id"] = command_id
        await websocket.send_json(reply)


@router.websocket("/ws")
async def listen(websocket: WebSocket):
    if not trusted_transport(websocket) or not same_origin(websocket):
        await websocket.close(code=1008)
        return
    await websocket.accept()
    listener_id = None
    tasks = []
    try:
        # Keep the credential out of URL queries, access logs and referrers.
        message = await asyncio.wait_for(websocket.receive_text(), timeout=5)
        if len(message) > 1024:
            raise PermissionError("Invalid authentication message.")
        payload = json.loads(message)
        if not isinstance(payload, dict):
            raise PermissionError("Invalid authentication message.")
        role = payload.get("role", "listener")
        listener_id, target = bridge.subscribe(payload.get("token"), role=role)
        can_speak = (
            role == "engineer" and bridge.status()["engineer_microphone_allowed"]
        )
        await websocket.send_json(
            {
                "type": "ready",
                "sample_rate": SAMPLE_RATE,
                "channels": 1,
                "encoding": "pcm_s16le",
                "block_size": BLOCK_SIZE,
                "role": role,
                "engineer_microphone_allowed": can_speak,
            }
        )
        tasks = [
            asyncio.create_task(_send_audio(websocket, target, can_speak)),
            asyncio.create_task(_receive_peer(websocket, listener_id, role)),
        ]
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    except (PermissionError, ValueError, TypeError, KeyError, asyncio.TimeoutError):
        with contextlib.suppress(RuntimeError, WebSocketDisconnect):
            await websocket.close(
                code=1008, reason="Session unavailable, expired or already in use."
            )
    except (RuntimeError, WebSocketDisconnect, asyncio.CancelledError):
        pass
    finally:
        # Revoke synchronously before awaiting cleanup: an ASGI cancellation
        # must never leave microphone permission or queued speech behind.
        if listener_id is not None:
            bridge.unsubscribe(listener_id)
        for task in tasks:
            task.cancel()
        if tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.gather(*tasks, return_exceptions=True)
        with contextlib.suppress(
            RuntimeError, WebSocketDisconnect, asyncio.CancelledError
        ):
            await websocket.close()
