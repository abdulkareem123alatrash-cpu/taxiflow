"""The WebSocket every app connects to for live updates: /ws?token=..."""

import jwt
from fastapi import APIRouter, WebSocket, WebSocketDisconnect, status

from ..config import get_settings
from ..db import SessionLocal
from ..models import Role, User
from ..realtime import hub
from ..security import ALGORITHM

router = APIRouter()


@router.websocket("/ws")
async def websocket(ws: WebSocket, token: str = ""):
    # Browsers cannot send headers on a WebSocket, so the login token comes in the URL
    try:
        user_id = int(jwt.decode(token, get_settings().secret_key, algorithms=[ALGORITHM])["sub"])
    except (jwt.PyJWTError, KeyError, ValueError):
        await ws.close(code=status.WS_1008_POLICY_VIOLATION)
        return
    with SessionLocal() as db:
        user = db.get(User, user_id)
        if user is None or not user.is_active:
            await ws.close(code=status.WS_1008_POLICY_VIOLATION)
            return
        role = user.role

    await ws.accept()
    channels = [f"user:{user_id}"]
    if role in (Role.admin, Role.operator):
        channels.append("staff")
    for channel in channels:
        hub.join(ws, channel)
    await ws.send_json({"type": "hello", "channels": channels})
    try:
        while True:
            message = await ws.receive_text()
            if message == "ping":                 # keeps mobile connections alive
                await ws.send_text('{"type":"pong"}')
    except WebSocketDisconnect:
        pass
    finally:
        hub.leave(ws)
