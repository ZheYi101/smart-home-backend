import asyncio
from contextlib import suppress

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from starlette.concurrency import run_in_threadpool

from app.api.auth import COOKIE, same_origin
from app.application.accounts import Accounts
from app.control.events import EventBus
from app.domain.devices import utc_now
from app.persistence.devices import SQLiteDeviceRepository


def build_state_router(
    events: EventBus, repository: SQLiteDeviceRepository, accounts: Accounts,
) -> APIRouter:
    router = APIRouter()

    @router.websocket("/ws/state")
    async def state_socket(websocket: WebSocket) -> None:
        token = websocket.cookies.get(COOKIE)
        if not same_origin(websocket) or not await run_in_threadpool(accounts.user, token):
            await websocket.close(code=4401)
            return
        await websocket.accept()
        queue = events.subscribe()

        async def disconnected() -> None:
            while (await websocket.receive())["type"] != "websocket.disconnect":
                pass

        receiver = asyncio.create_task(disconnected())
        pending = asyncio.create_task(queue.get())
        try:
            for device in await run_in_threadpool(repository.list):
                await websocket.send_json({
                    "type": "device.state",
                    "data": device.model_dump(by_alias=True),
                    "at": utc_now(),
                })
            while not receiver.done():
                await asyncio.wait((receiver, pending), timeout=15,
                                   return_when=asyncio.FIRST_COMPLETED)
                if receiver.done():
                    break
                if not await run_in_threadpool(accounts.user, token):
                    await websocket.close(code=4401)
                    break
                if pending.done():
                    await websocket.send_json(pending.result())
                    pending = asyncio.create_task(queue.get())
        except (WebSocketDisconnect, OSError):
            pass
        finally:
            events.unsubscribe(queue)
            for task in (receiver, pending):
                task.cancel()
                with suppress(asyncio.CancelledError, WebSocketDisconnect, OSError):
                    await task

    return router
