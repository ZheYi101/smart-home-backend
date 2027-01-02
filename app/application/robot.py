"""E2 机器人用例：规划、仿真推进、状态持久化与实时事件。"""
from __future__ import annotations

import asyncio
import math
from datetime import datetime
from uuid import uuid4

from app.control.events import EventBus
from app.domain.devices import utc_now
from app.domain.robot import (
    CoveragePlan, GridPoint, RobotAction, RobotError, RobotList, RobotRun, RobotRunList, RobotRunStatus,
    RobotScope, RobotState, SuctionLevel, TrailPoint,
)
from app.persistence.devices import SQLiteDeviceRepository
from app.persistence.layout import SQLiteLayoutRepository
from app.persistence.robot import SQLiteRobotRepository
from app.persistence.robot_runs import SQLiteRobotRunRepository
from app.policy import robot as policy

ROBOT_TYPE = "builtin.robot_vacuum"
# 带开关能力的设备是门；电动窗的开合是 opening 数值，不影响地面通行。
DOOR_TYPES = ("builtin.smart-door",)
DEFAULT_TICK_SECONDS = 0.08
DEFAULT_STEP_CM = 55
BATTERY_PER_CM = 0.003
CHARGE_PER_TICK = 2.0
LOW_BATTERY = 15.0
TRAIL_STEP_CM = 35
TRAIL_TURN_MIN_CM = 10  # 转折点与上一个轨迹点的最小间距，避免同一点重复记录
TRAIL_LIMIT = 1200
# 位姿每 tick 只更新缓存并广播；每 8 个 tick 随设备同步落库一次，状态迁移时立即落库。
PERSIST_EVERY = 8
ACTIVE = ("cleaning", "returning", "charging")
# 任务未收尾的状态：面板按此显示「已运行」时长，暂停也算任务还没结束。
RUNNING = (*ACTIVE, "paused")
# 吸力档位对行进的影响：速度倍率与耗电倍率（相对标准档）。
SUCTION_EFFECT = {
    "quiet": {"speed": 0.6, "battery": 0.6}, "standard": {"speed": 1.0, "battery": 1.0}, "strong": {"speed": 1.3, "battery": 1.8},
}
SUCTION_TEXT = {"quiet": "安静", "standard": "标准", "strong": "强力"}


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
        runs: SQLiteRobotRunRepository | None = None,
    ) -> None:
        self._robots = robots
        self._devices = devices
        self._layouts = layouts
        self._events = events
        self._tick_seconds = tick_seconds
        self._step_cm = step_cm
        # 清扫记录仓储：缺省 None（不记历史），只在任务收尾时写入。
        self._runs = runs
        self._tasks: dict[str, asyncio.Task] = {}
        self._cache: dict[str, RobotState] = {}
        self._ticks: dict[str, int] = {}
        self._generation: dict[str, int] = {}
        self._closed = False
        self._door_events: asyncio.Queue | None = None
        self._door_listener: asyncio.Task | None = None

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

    def runs(self, device_id: str, limit: int = 20) -> RobotRunList:
        """某台机器人的清扫历史，最新的在前；未接记录仓储时返回空列表。"""
        self._require(device_id)
        if self._runs is None:
            return RobotRunList()
        return self._runs.list(device_id, limit)

    def _require(self, device_id: str) -> RobotState:
        # 缓存里有正在推进的最新位姿；只有首次见到设备时才读库补建。
        cached = self._cache.get(device_id)
        if cached is not None:
            return cached
        device = self._devices.get(device_id)
        if device is None or device.type_id != ROBOT_TYPE:
            raise RobotError("ROBOT_NOT_FOUND", "未找到扫地机器人设备", 404, deviceId=device_id)
        state = self._robots.get(device_id)
        if state is None:
            x, y = self._initial_position(device.item_id, device.floor_id)
            state = RobotState(
                device_id=device_id, item_id=device.item_id, floor_id=device.floor_id,
                name=device.name, x_cm=x, y_cm=y, dock_x_cm=x, dock_y_cm=y,
                message="就绪，可开始清扫", updated_at=utc_now(),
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

    def _closed_doors(self, floor: dict) -> dict[str, str]:
        """楼层里关着的智能门：门洞 id → 门名。普通门洞没有设备，始终可通行；锁不影响通行，只看开合。"""
        closed: dict[str, str] = {}
        for opening in floor.get("doorways", []):
            device_id = opening.get("device_id")
            if not device_id:
                continue
            device = self._devices.get(device_id)
            if device is not None and device.values.get("open") is not True:
                closed[opening["id"]] = str(opening.get("name") or "门")
        return closed

    def _grid(self, state: RobotState, floor: dict) -> policy.GridMap:
        return policy.build_grid(
            floor,
            floor_id=state.floor_id,
            start=(state.dock_x_cm if state.dock_x_cm is not None else state.x_cm,
                   state.dock_y_cm if state.dock_y_cm is not None else state.y_cm),
            ignore_item_ids={state.item_id},
            closed_opening_ids=set(self._closed_doors(floor)),
        )

    def _targets(self, state: RobotState, floor: dict, grid: policy.GridMap, scope: RobotScope | None) -> set | None:
        """把清扫范围换算成目标格；整层清扫返回 None。"""
        if scope is None or scope.is_empty:
            return None
        if scope.boxes:
            cells = policy.cells_in_zones(grid, scope.boxes)
        else:
            cells = policy.cells_in_rooms(grid, floor.get("rooms", []), scope.room_ids)
        if not cells:
            raise RobotError("ROBOT_SCOPE_EMPTY", "所选范围内没有可通行的地面，请调整范围", 422, deviceId=state.device_id)
        return cells

    def _plan(self, state: RobotState, scope: RobotScope | None) -> CoveragePlan:
        floor = self._floor_dict(state.floor_id)
        grid = self._grid(state, floor)
        plan = policy.plan_coverage(grid, (state.x_cm, state.y_cm), self._targets(state, floor, grid, scope))
        closed = list(self._closed_doors(floor).values())
        return plan.model_copy(update={
            "scope": None if scope is None or scope.is_empty else scope,
            "closed_doors": closed, "message": self._door_aware_message(plan, closed),
        })

    @staticmethod
    def _door_aware_message(plan: CoveragePlan, closed: list[str]) -> str:
        """有门关着且存在不可达格时，把原因说成门而不是泛泛的「家具或墙体」或「没有可到达的地面」。"""
        if not closed or not plan.unreachable_cells:
            return plan.message
        if not plan.target_cells:
            return f"{'、'.join(closed)}未开，所选范围内没有可到达的地面，请先开门"
        return policy.coverage_summary(plan.target_cells, plan.unreachable_cells, closed)

    def plan(self, device_id: str, scope: RobotScope | None = None) -> CoveragePlan:
        state = self._require(device_id)
        return self._plan(state, scope)

    @staticmethod
    def _apply_plan(state: RobotState, plan: CoveragePlan, **changes) -> RobotState:
        return state.model_copy(update={
            "path": plan.path, "marks": plan.marks, "total_cells": plan.target_cells,
            "unreachable_cells": plan.unreachable_cells, "closed_doors": plan.closed_doors,
            "cell_cm": plan.cell_cm, "message": plan.message, **changes,
        })

    @staticmethod
    def _drop_leg(state: RobotState, **changes) -> RobotState:
        """结束当前一段行进：清空路径与标记。"""
        return state.model_copy(update={"path": [], "marks": [], **changes})

    async def command(self, device_id: str, action: RobotAction, scope: RobotScope | None = None, suction: SuctionLevel | None = None) -> RobotState:
        state = self._require(device_id)
        device = self._devices.get(device_id)
        if device is None:
            raise RobotError("ROBOT_NOT_FOUND", "机器人设备已移除", 404, deviceId=device_id)
        if action in ("start", "resume", "dock", "suction") and not device.online:
            raise RobotError("ROBOT_OFFLINE", "机器人离线，请先恢复在线状态", 409, deviceId=device_id)
        low = RobotError("BATTERY_LOW", f"电量低于 {LOW_BATTERY:.0f}%，请先回充", 409, deviceId=device_id)
        if action == "start":
            if state.battery_percent < LOW_BATTERY:
                raise low
            plan = self._plan(state, scope)
            self._abandon_run(state, "已重新开始清扫，上一次清扫提前结束")
            self._stop_task(device_id)
            state = state.model_copy(update={"started_at": None})
            if not plan.free_cells or not plan.target_cells:
                state = self._drop_leg(
                    state, status="unreachable", covered_cells=0, coverage_percent=0,
                    total_cells=plan.target_cells, unreachable_cells=plan.unreachable_cells,
                    closed_doors=plan.closed_doors, cell_cm=plan.cell_cm, message=plan.message,
                )
                return self._publish(state, persist=True, sync_device=True)
            state = self._apply_plan(
                state, plan, status="cleaning", covered_cells=0, coverage_percent=0, trail=[],
                resume_path=[], resume_marks=[], paused_from="", scope=plan.scope,
                pending_status="", pending_result="",
            )
            self._start_task(device_id)
            return self._publish(state, persist=True, sync_device=True)
        if action == "pause":
            self._stop_task(device_id)
            if state.status in ("cleaning", "returning"):
                state = state.model_copy(update={
                    "status": "paused", "paused_from": state.status, "message": "已暂停，可继续清扫",
                })
                return self._publish(state, persist=True, sync_device=True)
            return state
        if action == "resume":
            if state.status != "paused":
                raise RobotError("ROBOT_NOT_PAUSED", "机器人当前不在暂停状态", 409, deviceId=device_id)
            if state.battery_percent < LOW_BATTERY:
                raise low
            state = state.model_copy(update={
                "status": state.paused_from or "cleaning", "paused_from": "", "message": "已继续执行",
            })
            if not state.path:
                plan = self._plan(state, state.scope)
                state = self._apply_plan(state, plan, status="cleaning")
            self._start_task(device_id)
            return self._publish(state, persist=True, sync_device=True)
        if action == "stop":
            self._abandon_run(state, "已停止清扫")
            self._stop_task(device_id)
            state = self._drop_leg(
                state, status="idle", resume_path=[], resume_marks=[], paused_from="", message="已停止清扫",
                pending_status="", pending_result="",
            )
            return self._publish(state, persist=True, sync_device=True)
        if action == "suction":
            if suction is None:
                raise RobotError("SUCTION_REQUIRED", "请指定吸力档位", 422, deviceId=device_id)
            state = state.model_copy(update={"suction": suction, "message": f"已切换到{SUCTION_TEXT[suction]}吸力"})
            return self._publish(state, persist=True, sync_device=True)
        # dock：手动回充只充电，不续扫。先算路线再停旧任务：楼层读不到时进行中的任务不受影响。
        floor = self._floor_dict(state.floor_id)
        grid = self._grid(state, floor)
        route = policy.plan_dock(grid, (state.x_cm, state.y_cm), grid.dock)
        # 没扫完就被回充顶掉的那次记一条「已停止」，结果同时写进 pending_result：充电途中再叫停不会重记。
        abandoned = self._abandon_run(state, "已手动回充，清扫未完成")
        self._stop_task(device_id)
        result = "已手动回充，清扫未完成" if abandoned else ""
        if not route:
            closed = list(self._closed_doors(floor).values())
            state = self._drop_leg(state, status="unreachable", closed_doors=closed,
                                   message=self._dock_blocked_message(closed), pending_status="", pending_result=result)
            return self._publish(state, persist=True, sync_device=True)
        state = state.model_copy(update={
            "status": "returning", "path": [grid.point(cell) for cell in route], "marks": [False] * len(route),
            "resume_path": [], "resume_marks": [], "paused_from": "", "message": "正在返回充电座",
            "pending_status": "", "pending_result": result,
        })
        self._start_task(device_id)
        return self._publish(state, persist=True, sync_device=True)

    def _record_run(self, state_before: RobotState, status: RobotRunStatus, *, message: str | None = None) -> None:
        """任务收尾写一条清扫记录：计数与范围取收尾前的状态，历史故障绝不影响推进循环。

        只在任务运行中收尾时写；started_at 缺失就用收尾时刻兜底，时长不小于 0。
        pending_result 非空说明这次任务的结果早已记过（扫完回座，或被手动回充顶掉），
        之后回充、充电途中再被打断都不再记：一次任务只有一条记录。
        """
        if self._runs is None or state_before.status not in RUNNING or state_before.pending_result:
            return
        finished = utc_now()
        started = state_before.started_at or finished
        try:
            span = (datetime.fromisoformat(finished.replace("Z", "+00:00"))
                    - datetime.fromisoformat(started.replace("Z", "+00:00")))
            duration_seconds = max(0.0, span.total_seconds())
        except ValueError:
            duration_seconds = 0.0
        try:
            self._runs.add(RobotRun(
                id=uuid4().hex, device_id=state_before.device_id, floor_id=state_before.floor_id,
                started_at=started, finished_at=finished, status=status, scope=state_before.scope,
                covered_cells=state_before.covered_cells, total_cells=state_before.total_cells,
                unreachable_cells=state_before.unreachable_cells, cell_cm=state_before.cell_cm,
                duration_seconds=duration_seconds,
                message=state_before.message if message is None else message,
            ))
        except Exception:
            # 记录历史失败只影响列表展示，不能让清扫、落库或广播中断。
            pass

    def _abandon_run(self, state: RobotState, message: str) -> bool:
        """新指令顶掉了还没扫完的任务（叫停、重新开始、手动回充）：被顶掉的那次按「已停止」记一条，不能凭空消失。"""
        if state.status in ("cleaning", "paused") or state.resume_path:
            self._record_run(state, "stopped", message=message)
            return True
        return False

    def _snapshot_states(self) -> dict[str, RobotState]:
        """数据库里的快照叠加内存缓存；缓存里有正在推进的最新位姿。"""
        states = {state.device_id: state for state in self._robots.list()}
        states.update(self._cache)
        return states

    def on_layout_changed(self, floor_id: str) -> None:
        """布局保存后：充电座先跟上机器人家具的新位置，再对未完成的机器人即时重规划。"""
        self._follow_dock(floor_id)
        self._replan_floor(floor_id, "布局已变化")

    def _follow_dock(self, floor_id: str) -> None:
        """充电座跟着机器人家具走：家具挪到哪里，充电座（和正停在座上的机器人）就跟到哪里。

        正在执行任务的机器人只换充电座、位置不动，紧随其后的重规划会按新座重算路线；
        停在旧座上的机器人（待机/失联/充电中）连位置一起搬，免得它留在空荡荡的旧座旁。
        """
        try:
            floor = self._floor_dict(floor_id)
        except RobotError:
            # 布局保存回调不能因为楼层读不到而阻断正常保存。
            return
        positions: dict[str, tuple[float, float]] = {}
        for item in floor.get("items", []):
            position = item.get("position") or {}
            x, y = position.get("x_cm"), position.get("y_cm")
            if item.get("id") and isinstance(x, (int, float)) and isinstance(y, (int, float)):
                positions[str(item["id"])] = (float(x), float(y))
        for state in self._snapshot_states().values():
            if state.floor_id != floor_id or state.item_id not in positions:
                continue
            try:
                new_x, new_y = positions[state.item_id]
                old_x, old_y = state.dock_x_cm, state.dock_y_cm
                if old_x is not None and old_y is not None and math.hypot(new_x - old_x, new_y - old_y) < 1.0:
                    continue
                changes: dict[str, float] = {"dock_x_cm": new_x, "dock_y_cm": new_y}
                if (state.status in ("idle", "unreachable", "charging")
                        and old_x is not None and old_y is not None
                        and math.hypot(state.x_cm - old_x, state.y_cm - old_y) < 35.0):
                    changes["x_cm"] = new_x
                    changes["y_cm"] = new_y
                self._publish(state.model_copy(update=changes), persist=True, sync_device=True)
            except Exception:
                # 单个机器人跟座失败不能影响其它机器人，更不能阻断布局保存。
                continue

    def on_device_state(self, device: dict) -> None:
        """门的开合变化后重规划同楼层进行中的任务：关着的门按墙体处理，门后区域变为不可达。"""
        if device.get("typeId") not in DOOR_TYPES or "open" not in (device.get("values") or {}):
            return
        self._replan_floor(device.get("floorId") or "", "门状态已变化")

    def _replan_floor(self, floor_id: str, reason: str) -> None:
        for state in self._snapshot_states().values():
            if state.floor_id != floor_id or state.status not in ("cleaning", "paused", "returning"):
                continue
            try:
                floor = self._floor_dict(state.floor_id)
                grid = self._grid(state, floor)
            except RobotError:
                # 布局保存回调不能因为机器人数据异常阻断正常保存。
                continue
            closed = list(self._closed_doors(floor).values())
            if state.status == "returning":
                route = policy.plan_dock(grid, (state.x_cm, state.y_cm), grid.dock)
                if route:
                    updated = state.model_copy(update={
                        "path": [grid.point(cell) for cell in route], "marks": [False] * len(route),
                        "message": reason + "，已重新规划回充路径",
                    })
                else:
                    # 扫完回座的任务在 _finish_leg 已落记录（_record_run 按 pending_result 跳过）；
                    # 低电量或手动回充被打断时在这里收尾。
                    self._record_run(state, "partial", message=self._return_blocked_message(state, closed))
                    updated = self._drop_leg(state, status="unreachable", closed_doors=closed,
                                             message=self._return_blocked_message(state, closed),
                                             pending_status="", pending_result="")
            else:
                targets = self._remaining_cells(state, grid)
                if not targets:
                    # 剩余目标格全没了（比如被新放的家具盖住）：按扫完收尾——记一条历史并回座充电，
                    # 不能停在「清扫中」却没有路可走。_finish_leg 自己落库、广播并启动回充。
                    self._finish_leg(state, reason + "，剩余区域已没有可清扫的地面")
                    settled = self._cache[state.device_id]
                    if settled.status in ACTIVE:
                        self._start_task(settled.device_id)
                    else:
                        self._stop_task(settled.device_id)
                    continue
                plan = policy.plan_coverage(grid, (state.x_cm, state.y_cm), targets)
                message = self._door_aware_message(plan, closed)
                if plan.target_cells:
                    updated = self._apply_plan(
                        state, plan, total_cells=state.covered_cells + plan.target_cells,
                        closed_doors=closed, message=f"{reason}，{message}",
                    )
                else:
                    self._record_run(state, "partial", message=f"{reason}，{message}")
                    updated = self._drop_leg(state, status="unreachable", closed_doors=closed,
                                             message=f"{reason}，{message}")
            self._publish(updated, persist=True, sync_device=True)
            if updated.status in ("cleaning", "returning") and updated.path:
                self._start_task(updated.device_id)
            else:
                self._stop_task(updated.device_id)

    @staticmethod
    def _remaining_cells(state: RobotState, grid: policy.GridMap) -> set[tuple[int, int]]:
        """尚未覆盖的目标格：由剩余路径上的首次到达标记换算到（可能已变化的）新栅格。"""
        targets: set[tuple[int, int]] = set()
        for point, mark in zip(state.path, state.marks):
            if not mark:
                continue
            cell = grid.cell_of(point)
            if cell not in grid.free:
                cell = grid.nearest_free(point.x_cm, point.y_cm)
            if cell is not None:
                targets.add(cell)
        return targets

    def _ensure_door_listener(self) -> None:
        """门事件监听只启动一次；工作区初始化与每次启动任务都会兜底调用，避免静默失效。"""
        if self._door_listener is None and not self._closed:
            self._door_events = self._events.subscribe()
            self._door_listener = asyncio.get_running_loop().create_task(self._watch_doors())

    def restore_tasks(self) -> None:
        """服务重启后恢复持久化的清扫、回充与充电任务，并开始监听门的开合。"""
        self._ensure_door_listener()
        for state in self._robots.list():
            if state.status not in ACTIVE:
                continue
            self._cache[state.device_id] = state
            device = self._devices.get(state.device_id)
            if device is None or not device.online:
                self._publish(state.model_copy(update={
                    "status": "paused", "paused_from": state.status, "path": [], "marks": [],
                    "message": "设备离线，清扫已暂停",
                }), persist=True, sync_device=True)
                continue
            if state.status in ("cleaning", "returning") and not state.path:
                self._record_run(state, "interrupted", message="重启后路径已清空，请重新开始清扫")
                self._publish(self._drop_leg(state, status="idle", message="重启后路径已清空，请重新开始清扫",
                                             pending_status="", pending_result=""),
                              persist=True, sync_device=True)
                continue
            self._start_task(state.device_id)

    def on_home_changed(self) -> None:
        """整屋结构或楼层归档后，停止已移除设备的仿真并清理缓存。"""
        active = {device.device_id: device.floor_id for device in self._devices.list(type_id=ROBOT_TYPE)}
        for device_id, state in list(self._cache.items()):
            if device_id not in active:
                self._stop_task(device_id)
                self._ticks.pop(device_id, None)
                self._generation.pop(device_id, None)
                del self._cache[device_id]
            elif state.floor_id != active[device_id]:
                self._stop_task(device_id)
                self._record_run(state, "interrupted", message="所在楼层已调整，请重新选择楼层清扫")
                self._publish(self._drop_leg(state, status="idle", message="所在楼层已调整，请重新选择楼层清扫"),
                              persist=True, sync_device=True)

    async def _watch_doors(self) -> None:
        """订阅设备状态：门的开合变化时重规划同楼层进行中的任务。其它事件直接丢弃，避免挤占队列。"""
        queue = self._door_events
        if queue is None:
            return
        while not self._closed:
            try:
                message = await queue.get()
            except asyncio.CancelledError:
                return
            if message.get("type") != "device.state":
                continue
            try:
                self.on_device_state(message.get("data") or {})
            except Exception:
                # 门事件处理不能影响其它机器人的推进。
                pass

    def _start_task(self, device_id: str) -> None:
        if self._closed or device_id in self._tasks:
            return
        self._ensure_door_listener()
        generation = self._generation.get(device_id, 0)
        task = asyncio.create_task(self._run(device_id, generation))
        self._tasks[device_id] = task
        task.add_done_callback(lambda finished: self._tasks.pop(device_id, None))

    def _stop_task(self, device_id: str) -> None:
        self._generation[device_id] = self._generation.get(device_id, 0) + 1
        task = self._tasks.pop(device_id, None)
        if task and not task.done():
            task.cancel()

    def _stamp(self, state: RobotState) -> RobotState:
        """补上与推进方式无关的时间字段，再进缓存、落库和广播。

        started_at 在任务从待机进入运行时记下、收尾时清空，暂停与回充续扫都算同一个任务；
        eta_seconds 按当前状态估算：行进看剩余路径长度，充电看还差多少电量，其余为空。
        """
        # 任务收尾即清轨迹：轨迹只属于进行中的任务，扫完回座充满后地图上不再留着线。
        if state.status not in RUNNING and state.trail:
            state = state.model_copy(update={"trail": []})
        effect = SUCTION_EFFECT.get(state.suction, SUCTION_EFFECT["standard"])
        speed = self._step_cm * effect["speed"] / self._tick_seconds if self._tick_seconds > 0 else 0.0
        if state.status in ("cleaning", "returning") and speed > 0:
            eta: float | None = policy.path_length_cm(state.x_cm, state.y_cm, state.path) / speed
        elif state.status == "charging":
            eta = max(0.0, (100.0 - state.battery_percent) / CHARGE_PER_TICK * self._tick_seconds)
        else:
            eta = None
        started = state.started_at
        if state.status in RUNNING:
            started = started or utc_now()
        else:
            started = None
        if eta == state.eta_seconds and started == state.started_at:
            return state
        return state.model_copy(update={"eta_seconds": eta, "started_at": started})

    def _publish(
        self,
        state: RobotState,
        *,
        persist: bool = False,
        sync_device: bool = False,
        trail_append: list[TrailPoint] | None = None,
        full: bool | None = None,
    ) -> RobotState:
        """更新缓存并广播。落库只发生在状态迁移、重规划或设备同步时；tick 之间只发增量。

        全量事件带完整 path 与 trail；增量事件省略这两项，改用 trailAppend 携带新增轨迹点。
        """
        state = self._stamp(state)
        saved = self._robots.save(state) if persist or sync_device else state
        self._cache[saved.device_id] = saved
        if full is None:
            full = persist or sync_device
        if full:
            payload = saved.model_dump(by_alias=True)
        else:
            payload = saved.model_dump(by_alias=True, exclude={"path", "trail"})
            payload["trailAppend"] = [point.model_dump(by_alias=True) for point in trail_append or []]
        self._events.publish("robot.state", payload)
        if sync_device:
            if self._devices.get(saved.device_id) is None:
                self._stop_task(saved.device_id)
                return saved
            try:
                snapshot = self._devices.apply_state(saved.device_id, {
                    "power": saved.status in ACTIVE,
                    "status": saved.status,
                    "batteryPercent": round(saved.battery_percent, 1),
                })
            except RuntimeError:
                self._stop_task(saved.device_id)
                return saved
            self._events.publish("device.state", snapshot.model_dump(by_alias=True))
        return saved

    def _advance(self, state: RobotState) -> tuple[RobotState, list[TrailPoint]]:
        """在一个 tick 的步长预算内沿路径前进：抵达即消化路径点，用剩余步长继续走。

        轨迹除了按距离采样的 tick 末位置，还记录途中经过的转折点，否则一个 tick 内拐了弯就会连成斜线。
        """
        effect = SUCTION_EFFECT.get(state.suction, SUCTION_EFFECT["standard"])
        x, y = state.x_cm, state.y_cm
        budget = self._step_cm * effect["speed"]
        path, marks = state.path, state.marks
        covered = state.covered_cells
        traveled = 0.0
        heading = state.heading_deg
        corners: list[tuple[float, float, float]] = []
        while budget > 1e-6 and path:
            target = path[0]
            dx, dy = target.x_cm - x, target.y_cm - y
            distance = math.hypot(dx, dy)
            if distance <= 1e-6:
                if marks and marks[0]:
                    covered = min(state.total_cells, covered + 1)
                if len(path) > 1 and policy.heading_between((target.x_cm, target.y_cm), (path[1].x_cm, path[1].y_cm)) != heading:
                    corners.append((target.x_cm, target.y_cm, heading))
                path, marks = path[1:], marks[1:]
                x, y = target.x_cm, target.y_cm
                continue
            step = min(budget, distance)
            heading = policy.heading_between((x, y), (target.x_cm, target.y_cm))
            x, y = x + dx / distance * step, y + dy / distance * step
            traveled += step
            budget -= step
        trail = state.trail
        appended: list[TrailPoint] = []
        if traveled > 0:
            x, y = round(x, 2), round(y, 2)
            samples = [*corners, (x, y, heading)]
            for index, (sx, sy, sample_heading) in enumerate(samples):
                # 转折点之间至少隔一格；tick 末位置仍按轨迹步长采样，避免直线段上堆点。
                gap = TRAIL_STEP_CM if index == len(samples) - 1 else TRAIL_TURN_MIN_CM
                if trail and math.hypot(sx - trail[-1].x_cm, sy - trail[-1].y_cm) < gap:
                    continue
                appended.append(TrailPoint(x_cm=round(sx, 1), y_cm=round(sy, 1), heading_deg=sample_heading, at=utc_now()))
                trail = [*trail, appended[-1]]
            trail = trail[-TRAIL_LIMIT:]
        return state.model_copy(update={
            "x_cm": x, "y_cm": y, "heading_deg": heading, "path": path, "marks": marks,
            "covered_cells": covered,
            "coverage_percent": round(covered / state.total_cells * 100, 1) if state.total_cells else 0,
            "battery_percent": max(0.0, state.battery_percent - traveled * BATTERY_PER_CM * effect["battery"]),
            "trail": trail,
        }), appended

    @staticmethod
    def _dock_blocked_message(closed: list[str], *, prefix: str = "") -> str:
        """回充路线不通时的提示：有门关着就点名门。"""
        hint = f"{'、'.join(closed)}未开，" if closed else ""
        return f"{prefix}{hint}充电座不可达，请先开门或清理通路"

    def _low_battery(self, state: RobotState) -> RobotState:
        """清扫中电量不足：保存剩余任务后回充，充满再从断点续扫。"""
        try:
            floor = self._floor_dict(state.floor_id)
            grid = self._grid(state, floor)
        except RobotError:
            grid = None
            floor = {}
        route = policy.plan_dock(grid, (state.x_cm, state.y_cm)) if grid is not None else []
        if route:
            return state.model_copy(update={
                "status": "returning", "path": [grid.point(cell) for cell in route], "marks": [False] * len(route),
                "resume_path": state.path, "resume_marks": state.marks,
                "message": f"电量低于 {LOW_BATTERY:.0f}%，自动返回充电座，充满后将继续清扫",
            })
        closed = list(self._closed_doors(floor).values())
        self._record_run(
            state, "partial",
            message=self._dock_blocked_message(closed, prefix=f"电量低于 {LOW_BATTERY:.0f}%，"),
        )
        return self._drop_leg(
            state, status="unreachable", resume_path=[], resume_marks=[], closed_doors=closed,
            message=self._dock_blocked_message(closed, prefix=f"电量低于 {LOW_BATTERY:.0f}%，"),
        )

    def _charge_tick(self, state: RobotState) -> RobotState:
        battery = min(100.0, state.battery_percent + CHARGE_PER_TICK)
        pending = "，充满后将继续清扫" if state.resume_path else ""
        if battery < 100.0:
            # 与抵座时的「已回充，正在充电」保持同一说法：回充指路上，充电指在座。
            return state.model_copy(update={"battery_percent": battery, "message": "正在充电" + pending})
        if not state.resume_path:
            # 扫完回座：充满后落到收尾状态与收尾消息，而不是泛泛的「充电完成」。
            if state.pending_status:
                return state.model_copy(update={
                    "battery_percent": battery, "status": state.pending_status, "message": state.pending_result,
                    "pending_status": "", "pending_result": "",
                })
            return state.model_copy(update={"battery_percent": battery, "status": "idle", "message": "充电完成，可开始清扫"})
        # 充满：先回到断点，再沿保存的剩余路径续扫。
        try:
            floor = self._floor_dict(state.floor_id)
            grid = self._grid(state, floor)
        except RobotError:
            return self._drop_leg(state, status="unreachable", resume_path=[], resume_marks=[],
                                  message="所在楼层不存在，续扫已取消，请重新开始清扫")
        dock_cell = grid.nearest_free(state.x_cm, state.y_cm)
        breakpoint = state.resume_path[0]
        goal = grid.nearest_free(breakpoint.x_cm, breakpoint.y_cm)
        transit = policy.a_star(grid, dock_cell, goal, policy.reachable_cells(grid, dock_cell)) if dock_cell and goal else []
        if not transit:
            closed = list(self._closed_doors(floor).values())
            hint = f"{'、'.join(closed)}未开，" if closed else ""
            return self._drop_leg(state, status="unreachable", resume_path=[], resume_marks=[], closed_doors=closed,
                                  message=f"已充满，但{hint}断点位置不可达，续扫已取消，请重新开始清扫")
        return state.model_copy(update={
            "status": "cleaning", "battery_percent": battery,
            "path": [grid.point(cell) for cell in transit[1:]] + state.resume_path,
            "marks": [False] * (len(transit) - 1) + state.resume_marks,
            "resume_path": [], "resume_marks": [], "message": "已回充，从断点继续清扫",
        })

    def _finish_leg(self, state: RobotState, reason: str = "") -> bool:
        """路径走完：回充段转入充电；清扫段扫完先回充电座，充满后才算结束。返回 True 表示任务结束。

        reason 是提前收尾的原因（如布局变化后剩余目标格没了），会写进收尾消息与清扫记录。
        """
        if state.status == "returning":
            pending = "，充满后将继续清扫" if state.resume_path else ""
            state = self._drop_leg(
                state, status="charging",
                x_cm=state.dock_x_cm if state.dock_x_cm is not None else state.x_cm,
                y_cm=state.dock_y_cm if state.dock_y_cm is not None else state.y_cm,
                message=("已返回充电座" if state.pending_status else "已回充") + "，正在充电" + pending,
            )
            self._publish(state, persist=True, sync_device=True)
            return False
        # 收尾消息按实际计数生成：续扫、继续、重规划都会改写 message，不能用它的当前值当结果。
        blocked = state.unreachable_cells > 0
        summary = policy.coverage_summary(state.covered_cells, state.unreachable_cells, state.closed_doors)
        outcome = {
            "pending_status": "unreachable" if blocked else "idle",
            "pending_result": summary if blocked else "清扫完成：" + summary,
        }
        if reason:
            outcome["pending_result"] = reason + "；" + outcome["pending_result"]
        # 任务结果此刻已定：无论回座充电后收尾还是就地收尾，都按这份结果记一条历史。
        self._record_run(state, "partial" if blocked else "completed", message=outcome["pending_result"])
        # 扫完回座：能回到充电座就先回去再充电，充满后以收尾消息结束（下一次任务从充电座出发）；
        # 回不去（门关着等）就地收尾，消息里保留清扫结果并说明为什么没回去。
        try:
            floor = self._floor_dict(state.floor_id)
            grid = self._grid(state, floor)
        except RobotError:
            grid, floor = None, {}
        route = policy.plan_dock(grid, (state.x_cm, state.y_cm)) if grid is not None else []
        if route:
            docked = len(route) <= 1
            state = self._drop_leg(
                state, status="charging" if docked else "returning",
                path=[] if docked else [grid.point(cell) for cell in route],
                marks=[] if docked else [False] * len(route),
                x_cm=state.dock_x_cm if docked and state.dock_x_cm is not None else state.x_cm,
                y_cm=state.dock_y_cm if docked and state.dock_y_cm is not None else state.y_cm,
                resume_path=[], resume_marks=[], paused_from="",
                message="已返回充电座，正在充电" if docked else ("已绕行覆盖可达区域" if blocked else "清扫完成") + "，正在返回充电座",
                **outcome,
            )
            self._publish(state, persist=True, sync_device=True)
            return False
        closed = list(self._closed_doors(floor).values())
        state = self._drop_leg(
            state, status=outcome["pending_status"],
            message=outcome["pending_result"] + "；" + self._dock_blocked_message(closed),
            closed_doors=closed or state.closed_doors,
        )
        self._publish(state, persist=True, sync_device=True)
        return True

    def _return_blocked_message(self, state: RobotState, closed: list[str]) -> str:
        """回充路上路线断了：扫完回座的段要连同清扫结果一起说，用户才知道地已经扫完、只是没回去。"""
        blocked = self._dock_blocked_message(closed)
        return f"{state.pending_result}；{blocked}" if state.pending_result else blocked

    async def _run(self, device_id: str, generation: int) -> None:
        ticks = 0
        try:
            while not self._closed and self._generation.get(device_id, 0) == generation:
                state = self._cache.get(device_id) or self._require(device_id)
                if state.status not in ACTIVE:
                    return
                if state.status == "charging":
                    state = self._charge_tick(state)
                    finished = state.status not in ACTIVE
                    ticks += 1
                    # 充电和清扫一样节流落库：每 8 个 tick 同步一次，充满时立即落库。
                    sync = finished or ticks % PERSIST_EVERY == 0
                    self._publish(state, persist=sync, sync_device=sync, full=sync)
                    if finished:
                        return
                    await asyncio.sleep(self._tick_seconds)
                    continue
                if not state.path:
                    if self._finish_leg(state):
                        return
                    continue
                state, appended = self._advance(state)
                full = False
                if state.status == "cleaning" and state.battery_percent < LOW_BATTERY:
                    state = self._low_battery(state)
                    full = True
                ticks += 1
                self._publish(
                    state, persist=full, sync_device=full or ticks % PERSIST_EVERY == 0,
                    trail_append=appended, full=full,
                )
                if state.status == "unreachable":
                    return
                await asyncio.sleep(self._tick_seconds)
        except asyncio.CancelledError:
            return
        except Exception as error:  # 仿真异常不应影响其他账号或设备
            state = self._cache.get(device_id)
            if state and self._generation.get(device_id, 0) == generation:
                try:
                    self._record_run(state, "interrupted", message=f"清扫中断：{error}")
                    self._publish(self._drop_leg(state, status="idle", message=f"清扫中断：{error}"),
                                  persist=True, sync_device=True)
                except Exception:
                    pass

    async def shutdown(self) -> None:
        self._closed = True
        if self._door_listener is not None:
            self._door_listener.cancel()
            await asyncio.gather(self._door_listener, return_exceptions=True)
            self._door_listener = None
        if self._door_events is not None:
            self._events.unsubscribe(self._door_events)
            self._door_events = None
        for task in list(self._tasks.values()):
            task.cancel()
        await asyncio.gather(*self._tasks.values(), return_exceptions=True)
        self._tasks.clear()
        # tick 之间的位姿只在缓存里，退出前把进行中的任务补写一次，重启后从最新位置续跑。
        for state in self._cache.values():
            if state.status in ACTIVE:
                try:
                    self._robots.save(state)
                except Exception:
                    pass
        self._cache.clear()
        self._generation.clear()
        self._ticks.clear()
