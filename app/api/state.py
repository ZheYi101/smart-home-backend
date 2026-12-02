from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.control.events import EventBus
from app.domain.devices import utc_now
from app.persistence.devices import SQLiteDeviceRepository


def build_state_router(events: EventBus, repository: SQLiteDeviceRepository) -> APIRouter:
    router = APIRouter()

    @router.websocket("/ws/state")
    async def state_socket(websocket: WebSocket) -> None:
        await websocket.accept()
        queue = events.subscribe()
        try:
            for device in repository.list():
                await websocket.send_json({
                    "type": "device.state",
                    "data": device.model_dump(by_alias=True),
                    "at": utc_now(),
                })
            while True:
                message = await queue.get()
                await websocket.send_json(message)
        except WebSocketDisconnect:
            pass
        except Exception:
            pass
        finally:
            events.unsubscribe(queue)

    return router
