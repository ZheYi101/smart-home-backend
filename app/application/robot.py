"""E2 机器人用例：规划、仿真推进、状态持久化与实时事件。"""
import asyncio
import math

from app.control.events import EventBus
from app.domain.devices import utc_now
from app.domain.robot import CoveragePlan, RobotAction, RobotError, RobotList, RobotState, TrailPoint
from app.persistence.devices import SQLiteDeviceRepository
from app.persistence.layout import SQLiteLayoutRepository
from app.persistence.robot import SQLiteRobotRepository
from app.policy import robot as policy

ROBOT_TYPE = "builtin.robot_vacuum"
DEFAULT_TICK_SECONDS = 0.08
DEFAULT_STEP_CM = 55
BATTERY_PER_CM = 0.003
LOW_BATTERY = 15
TRAIL_LIMIT = 300


class ManageRobots:
    def __init__(
        self,
        robots: SQLiteRobotRepository,
        devices: SQLiteDeviceRepository,
        layouts: SQLiteLayoutRepository,
        events: EventBus,
        *,
        tick_seconds: float = DEFAULT_TICK_SECONDS,
        step_cm: float = DEFAULT_STEP_CM,
    ) -> None:
        self._robots = robots
        self._devices = devices
        self._layouts = layouts
        self._events = events
        self._tick_seconds = tick_seconds
        self._step_cm = step_cm
        self._tasks: dict[str, asyncio.Task] = {}
        self._cache: dict[str, RobotState] = {}
        self._sync_counter: dict[str, int] = {}
        self._generation: dict[str, int] = {}
        self._paused_from: dict[str, str] = {}
        self._closed = False

    def list(self) -> RobotList:
        # 设备表是机器人实例的权威来源；首次发现时补建运行时状态。
        items = []
        for device in self._devices.list(type_id=ROBOT_TYPE):
            state = self._cache.get(device.device_id) or self._require(device.device_id)
            items.append(state)
        return RobotList(items=items)

    def get(self, device_id: str) -> RobotState:
        state = self._cache.get(device_id) or self._require(device_id)
        return state

    def _require(self, device_id: str) -> RobotState:
        device = self._devices.get(device_id)
        if device is None or device.type_id != ROBOT_TYPE:
            raise RobotError("ROBOT_NOT_FOUND", "未找到扫地机器人设备", 404, deviceId=device_id)
        state = self._robots.get(device_id)
        if state is None:
            x, y = self._initial_position(device.item_id, device.floor_id)
            state = RobotState(
                device_id=device_id, item_id=device.item_id, floor_id=device.floor_id,
                name=device.name, x_cm=x, y_cm=y, dock_x_cm=x, dock_y_cm=y,
                message="就绪，可开始覆盖清扫", updated_at=utc_now(),
            )
            state = self._robots.save(state)
        self._cache[device_id] = state
        return state

    def _initial_position(self, item_id: str, floor_id: str) -> tuple[float, float]:
        home = self._layouts.read()
        if home:
            for floor in home.floors:
                if floor.id == floor_id:
                    for item in floor.items:
                        if item.id == item_id and hasattr(item.position, "x_cm"):
                            return float(item.position.x_cm), float(item.position.y_cm)
        return 0.0, 0.0

    def _floor_dict(self, floor_id: str) -> dict:
        home = self._layouts.read()
        floor = next((item for item in home.floors if item.id == floor_id), None) if home else None
        if floor is None:
            raise RobotError("FLOOR_NOT_FOUND", "机器人所在楼层不存在，请刷新布局", 404, floorId=floor_id)
        return floor.model_dump(by_alias=False)

    def _grid(self, state: RobotState) -> policy.GridMap:
        return policy.build_grid(
            self._floor_dict(state.floor_id),
            floor_id=state.floor_id,
            start=(state.dock_x_cm if state.dock_x_cm is not None else state.x_cm,
                   state.dock_y_cm if state.dock_y_cm is not None else state.y_cm),
            ignore_item_ids={state.item_id},
        )

    def plan(self, device_id: str) -> CoveragePlan:
        state = self._require(device_id)
        grid = self._grid(state)
        return policy.plan_coverage(grid, (state.x_cm, state.y_cm))

    async def command(self, device_id: str, action: RobotAction) -> RobotState:
        state = self._require(device_id)
        device = self._devices.get(device_id)
        if device is None:
            raise RobotError("ROBOT_NOT_FOUND", "机器人设备已移除", 404, deviceId=device_id)
        if action in ("start", "resume", "dock") and not device.online:
            raise RobotError("ROBOT_OFFLINE", "机器人离线，请先恢复在线状态", 409, deviceId=device_id)
        if action == "start":
            if state.battery_percent < 5:
                raise RobotError("BATTERY_LOW", "电量过低，请先回充", 409, deviceId=device_id)
            self._stop_task(device_id)
            grid = self._grid(state)
            plan = policy.plan_coverage(grid, (state.x_cm, state.y_cm))
            if not plan.free_cells:
                state = state.model_copy(update={
                    "status": "unreachable", "path": [], "covered_cells": 0, "total_cells": 0,
                    "coverage_percent": 0, "message": plan.message,
                })
                return self._publish(state, sync_device=True)
            state = state.model_copy(update={
                "status": "cleaning", "path": plan.path, "covered_cells": 0,
                "total_cells": plan.free_cells, "coverage_percent": 0,
                "message": plan.message,
            })
            self._start_task(device_id)
            return self._publish(state, sync_device=True)
        if action == "pause":
            self._stop_task(device_id)
            if state.status in ("cleaning", "returning"):
                self._paused_from[device_id] = state.status
                state = state.model_copy(update={"status": "paused", "message": "已暂停，可继续清扫"})
                return self._publish(state, sync_device=True)
            return state
        if action == "resume":
            if state.status != "paused":
                raise RobotError("ROBOT_NOT_PAUSED", "机器人当前不在暂停状态", 409, deviceId=device_id)
            if state.battery_percent < 5:
                raise RobotError("BATTERY_LOW", "电量过低，请先回充", 409, deviceId=device_id)
            previous = self._paused_from.pop(device_id, "cleaning")
            state = state.model_copy(update={
                "status": previous, "message": "已继续执行",
            })
            if not state.path:
                grid = self._grid(state)
                plan = policy.plan_coverage(grid, (state.x_cm, state.y_cm))
                state = state.model_copy(update={
                    "status": "cleaning", "path": plan.path, "total_cells": plan.free_cells,
                })
            self._start_task(device_id)
            return self._publish(state, sync_device=True)
        if action == "stop":
            self._stop_task(device_id)
            state = state.model_copy(update={
                "status": "idle", "path": [], "message": "已停止清扫",
            })
            return self._publish(state, sync_device=True)
        # dock
        self._stop_task(device_id)
        grid = self._grid(state)
        route = policy.plan_dock(grid, (state.x_cm, state.y_cm), grid.dock)
        if not route:
            state = state.model_copy(update={
                "status": "unreachable", "path": [],
                "message": "充电座被家具或墙体封堵，无法回充，请先清理通路",
            })
            return self._publish(state, sync_device=True)
        state = state.model_copy(update={
            "status": "returning", "path": [grid.point(cell) for cell in route],
            "message": "正在返回充电座",
        })
        self._start_task(device_id)
        return self._publish(state, sync_device=True)

    def on_layout_changed(self, floor_id: str) -> None:
        """布局保存后对正在清扫的机器人即时重规划，验证绕行或不可达反馈。"""
        for state in self._robots.list():
            if state.floor_id != floor_id or state.status not in ("cleaning", "paused", "returning"):
                continue
            try:
                grid = self._grid(state)
            except RobotError:
                # 布局保存回调不能因为机器人数据异常阻断正常保存。
                continue
            if state.status == "returning":
                route = policy.plan_dock(grid, (state.x_cm, state.y_cm), grid.dock)
                updated = state.model_copy(update={
                    "path": [grid.point(cell) for cell in route],
                    "message": "布局已变化，" + ("已重新规划回充路径" if route else "充电座不可达，请先清理通路"),
                })
                if not route:
                    updated = updated.model_copy(update={"status": "unreachable"})
            else:
                plan = policy.plan_coverage(grid, (state.x_cm, state.y_cm))
                updated = state.model_copy(update={
                    "floor_id": floor_id, "path": plan.path, "total_cells": plan.free_cells,
                    "message": "布局已变化，" + plan.message,
                })
            self._publish(updated, sync_device=True)
            if updated.status in ("cleaning", "returning") and updated.path:
                self._start_task(updated.device_id)
            else:
                self._stop_task(updated.device_id)

    def restore_tasks(self) -> None:
        """服务重启后恢复持久化的清扫、回充与充电任务。"""
        for state in self._robots.list():
            if state.status not in ("cleaning", "returning", "charging"):
                continue
            device = self._devices.get(state.device_id)
            if device is None or not device.online:
                self._publish(state.model_copy(update={
                    "status": "paused", "path": [], "message": "设备离线，清扫已暂停",
                }))
                continue
            if state.status in ("cleaning", "returning") and not state.path:
                self._publish(state.model_copy(update={
                    "status": "idle", "path": [], "message": "重启后路径已清空，请重新开始清扫",
                }))
                continue
            self._start_task(state.device_id)

    def on_home_changed(self) -> None:
        """整屋结构或楼层归档后，停止已移除设备的仿真并清理缓存。"""
        active = {device.device_id: device.floor_id for device in self._devices.list(type_id=ROBOT_TYPE)}
        for device_id, state in list(self._cache.items()):
            if device_id not in active:
                self._stop_task(device_id)
                self._paused_from.pop(device_id, None)
                self._sync_counter.pop(device_id, None)
                self._generation.pop(device_id, None)
                del self._cache[device_id]
            elif state.floor_id != active[device_id]:
                self._stop_task(device_id)
                self._publish(state.model_copy(update={
                    "status": "idle", "path": [], "message": "所在楼层已调整，请重新选择楼层清扫",
                }), sync_device=True)

    def _start_task(self, device_id: str) -> None:
        if self._closed or device_id in self._tasks:
            return
        generation = self._generation.get(device_id, 0)
        task = asyncio.create_task(self._run(device_id, generation))
        self._tasks[device_id] = task
        task.add_done_callback(lambda finished: self._tasks.pop(device_id, None))

    def _stop_task(self, device_id: str) -> None:
        self._generation[device_id] = self._generation.get(device_id, 0) + 1
        task = self._tasks.pop(device_id, None)
        if task and not task.done():
            task.cancel()

    def _publish(self, state: RobotState, *, sync_device: bool = False) -> RobotState:
        saved = self._robots.save(state)
        self._cache[saved.device_id] = saved
        self._events.publish("robot.state", saved.model_dump(by_alias=True))
        if sync_device:
            if self._devices.get(saved.device_id) is None:
                self._stop_task(saved.device_id)
                return saved
            try:
                snapshot = self._devices.apply_state(saved.device_id, {
                    "power": saved.status in ("cleaning", "paused", "returning", "charging"),
                    "status": saved.status,
                    "batteryPercent": round(saved.battery_percent, 1),
                })
            except RuntimeError:
                self._stop_task(saved.device_id)
                return saved
            self._events.publish("device.state", snapshot.model_dump(by_alias=True))
        return saved

    async def _run(self, device_id: str, generation: int) -> None:
        try:
            while not self._closed and self._generation.get(device_id, 0) == generation:
                state = self._cache.get(device_id) or self._require(device_id)
                if state.status not in ("cleaning", "returning", "charging"):
                    return
                if state.status == "charging":
                    battery = min(100.0, state.battery_percent + 2.0)
                    done = battery >= 100.0
                    state = state.model_copy(update={
                        "battery_percent": battery,
                        "status": "idle" if done else "charging",
                        "message": "充电完成，可开始清扫" if done else "正在回充",
                    })
                    self._publish(state, sync_device=True)
                    if done:
                        return
                    await asyncio.sleep(self._tick_seconds)
                    continue
                if not state.path:
                    if state.status == "returning":
                        state = state.model_copy(update={
                            "status": "charging", "path": [], "message": "已回充，正在充电",
                        })
                        self._publish(state, sync_device=True)
                        continue
                    state = state.model_copy(update={
                        "status": "unreachable" if "不可达" in state.message else "idle",
                        "path": [], "coverage_percent": 100.0,
                        "message": "清扫完成：" + state.message if "不可达" not in state.message else state.message,
                    })
                    self._publish(state, sync_device=True)
                    return
                target = state.path[0]
                dx, dy = target.x_cm - state.x_cm, target.y_cm - state.y_cm
                distance = math.hypot(dx, dy)
                step = min(self._step_cm, distance)
                if distance <= 1e-6:
                    remaining = state.path[1:]
                    covered = min(state.total_cells, state.covered_cells + 1)
                    state = state.model_copy(update={
                        "x_cm": target.x_cm, "y_cm": target.y_cm, "path": remaining,
                        "covered_cells": covered,
                        "coverage_percent": round(covered / state.total_cells * 100, 1) if state.total_cells else 0,
                    })
                    self._publish(state)
                    await asyncio.sleep(self._tick_seconds)
                    continue
                nx = state.x_cm + dx / distance * step
                ny = state.y_cm + dy / distance * step
                battery = max(0.0, state.battery_percent - step * BATTERY_PER_CM)
                trail = list(state.trail)
                if not trail or math.hypot(nx - trail[-1].x_cm, ny - trail[-1].y_cm) >= 35:
                    trail.append(TrailPoint(
                        x_cm=round(nx, 1), y_cm=round(ny, 1),
                        heading_deg=policy.heading_between((state.x_cm, state.y_cm), (nx, ny)),
                        at=utc_now(),
                    ))
                    if len(trail) > TRAIL_LIMIT:
                        trail = trail[-TRAIL_LIMIT:]
                state = state.model_copy(update={
                    "x_cm": round(nx, 2), "y_cm": round(ny, 2),
                    "heading_deg": policy.heading_between((state.x_cm, state.y_cm), (nx, ny)),
                    "battery_percent": battery, "trail": trail,
                })
                if state.status == "cleaning" and battery < LOW_BATTERY:
                    grid = self._grid(state)
                    route = policy.plan_dock(grid, (state.x_cm, state.y_cm))
                    if route:
                        state = state.model_copy(update={
                            "status": "returning",
                            "path": [grid.point(cell) for cell in route],
                            "message": f"电量低于 {LOW_BATTERY}%，自动返回充电座",
                        })
                    else:
                        state = state.model_copy(update={
                            "status": "unreachable", "path": [],
                            "message": f"电量低于 {LOW_BATTERY}%，且回充通路被封堵，请清理通路后再回充",
                        })
                        self._publish(state, sync_device=True)
                        return
                counter = self._sync_counter.get(device_id, 0) + 1
                self._sync_counter[device_id] = counter
                self._publish(state, sync_device=counter % 8 == 0)
                await asyncio.sleep(self._tick_seconds)
        except asyncio.CancelledError:
            return
        except Exception as error:  # 仿真异常不应影响其他账号或设备
            state = self._cache.get(device_id)
            if state and self._generation.get(device_id, 0) == generation:
                try:
                    self._publish(state.model_copy(update={
                        "status": "idle", "path": [], "message": f"清扫中断：{error}",
                    }), sync_device=True)
                except Exception:
                    pass

    async def shutdown(self) -> None:
        self._closed = True
        for task in list(self._tasks.values()):
            task.cancel()
        await asyncio.gather(*self._tasks.values(), return_exceptions=True)
        self._tasks.clear()
        self._cache.clear()
        self._generation.clear()
        self._paused_from.clear()
