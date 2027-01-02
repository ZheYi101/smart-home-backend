from __future__ import annotations

import asyncio
from collections.abc import Callable

from app.application.robot import ROBOT_TYPE, ManageRobots
from app.application.temperature import TemperatureFailure, TemperatureService, TemperatureSkip
from app.control.events import EventBus
from app.control.service import DeviceControlService
from app.domain.devices import CommandRequest, DeviceError, DeviceSnapshot
from app.domain.robot import RobotError, RobotScope
from app.domain.scenes import (
    CreateScene,
    RunScene,
    SaveScene,
    Scene,
    SceneAction,
    SceneActionInput,
    SceneError,
    SceneRun,
    SceneRunAccepted,
    SceneRunStep,
)
from app.persistence.devices import SQLiteDeviceRepository
from app.persistence.scenes import SQLiteSceneRepository
from app.policy import temperature as policy
from app.policy.presets import preset_actions

TERMINAL = {"succeeded", "failed", "timed_out"}
# 场景里的机器人指令动作：capability 复用为扫地机器人的指令名。
ROBOT_ACTIONS = ("start", "pause", "resume", "stop", "dock")


class ManageScenes:
    def __init__(
        self,
        scenes: SQLiteSceneRepository,
        devices: SQLiteDeviceRepository,
        control: DeviceControlService,
        temperature: TemperatureService,
        events: EventBus,
        robots: ManageRobots | None = None,
        command_timeout: float = 6.0,
    ) -> None:
        self._scenes = scenes
        self._devices = devices
        self._control = control
        self._temperature = temperature
        self._events = events
        self._robots = robots
        self._command_timeout = command_timeout
        self._tasks: set[asyncio.Task] = set()

    def list(self) -> list[Scene]:
        scenes = self._scenes.list_scenes()
        result: list[Scene] = []
        candidates = None
        for scene in scenes:
            if scene.actions or not scene.use_default_actions:
                result.append(scene)
                continue
            if candidates is None:
                candidates = self._devices.preset_candidates()
            actions = preset_actions(scene.kind, candidates)
            if not actions:
                result.append(scene)
                continue
            result.append(self._scenes.seed_preset_actions(scene.id, actions))
        return result

    def get(self, scene_id: str) -> Scene:
        scene = self._scenes.get_scene(scene_id)
        if scene is None:
            raise SceneError("SCENE_NOT_FOUND", "场景不存在", 404, sceneId=scene_id)
        return scene

    def create(self, request: CreateScene) -> Scene:
        actions = [self._validated_action(index, action) for index, action in enumerate(request.actions)]
        return self._scenes.create_scene(request.name, request.enabled, request.conditions, actions)

    def save(self, scene_id: str, request: SaveScene) -> Scene:
        self.get(scene_id)
        actions = [self._validated_action(index, action) for index, action in enumerate(request.actions)]
        try:
            return self._scenes.save_scene(
                scene_id, request.enabled, request.conditions, actions, name=request.name,
            )
        except KeyError:
            raise SceneError("SCENE_NOT_FOUND", "场景不存在", 404, sceneId=scene_id) from None

    def runs(self, scene_id: str, limit: int = 10) -> list[SceneRun]:
        self.get(scene_id)
        return self._scenes.list_runs(scene_id, limit)

    def get_run(self, run_id: str) -> SceneRun:
        run = self._scenes.get_run(run_id)
        if run is None:
            raise SceneError("SCENE_RUN_NOT_FOUND", "场景运行记录不存在", 404, runId=run_id)
        return run

    def run(
        self, scene_id: str, request: RunScene, *, actor_id: str = "system-demo",
    ) -> SceneRunAccepted:
        def replay(existing: SceneRun) -> SceneRunAccepted:
            if existing.actor_id != actor_id or existing.context != request.context:
                raise SceneError("REQUEST_ID_CONFLICT", "请求编号已由其他用户或不同参数使用", 409)
            return SceneRunAccepted(run_id=existing.id, scene_id=scene_id, status=existing.status)

        scene = self.get(scene_id)
        existing = self._scenes.run_for_request(scene_id, request.request_id)
        if existing is not None:
            return replay(existing)
        if not scene.enabled:
            raise SceneError("SCENE_DISABLED", "场景未启用，无法执行", 409, sceneId=scene_id)

        run, created = self._scenes.create_run(
            scene, request.request_id, request.context, scene.actions, actor_id=actor_id,
        )
        if not created:
            return replay(run)

        failure = self._condition_failure(scene, run)
        if failure is not None:
            for step in run.steps:
                run = self._scenes.finish_step(run.id, step.position, "skipped", failure) or run
            run = self._scenes.set_run_status(run.id, "skipped", failure, finished=True) or run
            self._publish(run)
            return SceneRunAccepted(run_id=run.id, scene_id=run.scene_id, status=run.status)

        # 条件未满足或同一请求重试不应打断原来的控制。
        intents = {key: self._control.begin_intent(key) for key in {a.device_id for a in scene.actions}}
        task = asyncio.create_task(self._execute(run.id, scene.actions, intents))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return SceneRunAccepted(run_id=run.id, scene_id=run.scene_id, status=run.status)

    def _condition_failure(self, scene: Scene, run: SceneRun) -> str | None:
        if not scene.actions:
            return "场景尚未配置动作，已跳过本次运行"
        if scene.conditions.require_confirmed_empty:
            confirmed = run.context.get("confirmedEmpty") is True
            if not confirmed:
                return "未确认家中无人，已跳过本次场景"
        if scene.conditions.require_any_device_online:
            devices = [self._devices.get(action.device_id) for action in scene.actions]
            if not any(device is not None and device.online for device in devices):
                return "场景内设备全部离线，已跳过本次运行"
        return None

    async def _execute(
        self, run_id: str, actions: list[SceneAction], intents: dict[str, Callable[[], bool]],
    ) -> None:
        run = self._scenes.set_run_status(run_id, "running")
        if run is not None:
            self._publish(run)
        for action in actions:
            run = self._scenes.start_step(run_id, action.position)
            if run is not None:
                self._publish(run)
            status, reason, details = await self._perform(run_id, action, intents[action.device_id])
            run = self._scenes.finish_step(run_id, action.position, status, reason, details)
            if run is not None:
                self._publish(run)

        final = self._scenes.get_run(run_id)
        if final is None:
            return
        status = self._final_status(final.steps)
        final = self._scenes.set_run_status(run_id, status, finished=True) or final
        self._publish(final)

    async def _perform(self, run_id: str, action: SceneAction, current: Callable[[], bool]):
        if action.delay_ms:
            deadline = asyncio.get_running_loop().time() + action.delay_ms / 1000
            while current() and (remaining := deadline - asyncio.get_running_loop().time()) > 0:
                await asyncio.sleep(min(.25, remaining))
        if not current():
            return "skipped", "该设备已由后续操作接管，跳过原场景动作", {}
        try:
            if action.action_type == "device_command":
                return await self._run_command(run_id, action, current)
            if action.action_type == "dynamic_temperature":
                return await self._run_temperature(run_id, action, current)
            if action.action_type == "stop_temperature":
                details = await self._temperature.stop(action.device_id, action.parameters, current)
                return "succeeded", None, details
            if action.action_type == "robot_command":
                return await self._run_robot(action, current)
            raise ValueError(f"未知动作类型 {action.action_type}")
        except TemperatureSkip as error:
            details = self._calculation_details(error)
            return "skipped", error.reason, details
        except (TemperatureFailure, DeviceError) as error:
            return "failed", str(error), {}
        except Exception as error:  # noqa: BLE001 - one failed action must not stop the run
            return "failed", f"执行失败：{error}", {}

    async def _run_command(self, run_id: str, action: SceneAction, current: Callable[[], bool]):
        if action.capability is None or action.value is None:
            return "failed", "设备命令动作缺少能力或参数", {}
        request_id = f"scene-{run_id[:8]}-{action.position}"
        try:
            result = await self._control.submit(
                action.device_id,
                CommandRequest(
                    request_id=request_id,
                    capability=action.capability,
                    value=action.value,
                ),
                source="scene", is_current=current,
            )
        except DeviceError as error:
            return "failed", str(error), {"requestId": request_id}
        record = await self._wait_command(action.device_id, result.command.request_id)
        details = {
            "requestId": result.command.request_id,
            "commandStatus": record.status if record is not None else "unknown",
        }
        if record is None:
            return "failed", "未找到命令执行记录", details
        if record.status == "succeeded":
            return "succeeded", None, details
        if not current():
            return "skipped", "设备已被后续操作接管", details
        if record.status == "timed_out":
            return "timed_out", record.reason or "设备确认超时", details
        return "failed", record.reason or "设备执行失败", details

    async def _run_temperature(self, run_id: str, action: SceneAction, current: Callable[[], bool]):
        device = self._devices.get(action.device_id)
        if device is None:
            return "failed", "温控设备不存在", {}
        if device.room_id is None:
            return "failed", "温控设备未归属房间", {}
        strategy = action.parameters.get("strategy")
        details = await self._temperature.start(
            device,
            device.room_id,
            run_id,
            strategy if isinstance(strategy, dict) else None, current,
        )
        return "succeeded", None, details

    async def _run_robot(self, action: SceneAction, current: Callable[[], bool]):
        """机器人指令同步下发给仿真服务，RobotError 的中文消息直接作为步骤失败原因。"""
        if self._robots is None:
            return "failed", "机器人服务不可用", {}
        scope = None
        if action.capability == "start":
            room_ids = action.parameters.get("roomIds")
            scope = RobotScope(room_ids=list(room_ids) if isinstance(room_ids, list) else [])
        try:
            if action.capability == "start" and self._robot_busy(action.device_id):
                # 幂等：机器人已经在清扫（含暂停、低电回充后续扫的路上）时不再从头重扫，
                # 连续执行两次场景不会把进度清零；步骤仍算成功，并说明没有重复开始。
                running = self._robots.get(action.device_id)
                return "succeeded", None, {
                    "robotStatus": running.status, "message": "机器人已在清扫中，未重复开始",
                    "note": "already-running",
                    "coveragePercent": running.coverage_percent, "totalCells": running.total_cells,
                }
            state = await self._robots.command(action.device_id, action.capability or "", scope)
        except RobotError as error:
            return "failed", str(error), {"code": error.code}
        return "succeeded", None, {
            "robotStatus": state.status,
            "message": state.message,
            "coveragePercent": state.coverage_percent,
            "totalCells": state.total_cells,
        }

    def _robot_busy(self, device_id: str) -> bool:
        """机器人是否正处在一个还没结束的清扫任务里：清扫中、暂停，或低电回充后还要续扫。"""
        state = self._robots.get(device_id)
        return state.status in ("cleaning", "paused") or bool(state.resume_path)

    async def _wait_command(self, device_id: str, request_id: str):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._command_timeout
        record = None
        while True:
            record = self._devices.command(device_id, request_id)
            if record is not None and record.status in TERMINAL:
                return record
            if loop.time() >= deadline:
                return record
            await asyncio.sleep(0.1)

    @staticmethod
    def _final_status(steps: list[SceneRunStep]) -> str:
        statuses = [step.status for step in steps]
        if statuses and all(status == "succeeded" for status in statuses):
            return "succeeded"
        if statuses and all(status == "skipped" for status in statuses):
            return "skipped"
        if "succeeded" in statuses:
            return "partial"
        return "failed"

    @staticmethod
    def _calculation_details(error: TemperatureSkip) -> dict[str, object]:
        details: dict[str, object] = {}
        if error.calculation is not None:
            details["calculation"] = error.calculation.model_dump(by_alias=True)
        return details

    def _validated_action(self, position: int, action: SceneActionInput) -> SceneAction:
        device = self._devices.get(action.device_id)
        if device is None:
            raise SceneError(
                "ACTION_DEVICE_NOT_FOUND", f"第 {position + 1} 个动作的设备不存在", 422,
                position=position, deviceId=action.device_id,
            )
        parameters = dict(action.parameters)
        if action.action_type == "robot_command":
            if device.type_id != ROBOT_TYPE:
                raise SceneError(
                    "ACTION_DEVICE_UNSUPPORTED", f"第 {position + 1} 个动作的设备不是扫地机器人", 422,
                    position=position, deviceId=device.device_id,
                )
            if action.capability not in ROBOT_ACTIONS:
                raise SceneError(
                    "INVALID_ROBOT_ACTION", f"第 {position + 1} 个动作的机器人指令无效", 422,
                    position=position,
                )
            rooms = parameters.get("roomIds")
            if action.capability == "start":
                # roomIds 缺省表示整层清扫；其它指令不携带范围。
                if rooms is None:
                    rooms = []
                if not isinstance(rooms, list) or not all(isinstance(item, str) and item for item in rooms):
                    raise SceneError(
                        "INVALID_ROBOT_SCOPE", f"第 {position + 1} 个动作的清扫范围无效", 422,
                        position=position,
                    )
                parameters = {"roomIds": list(rooms)}
            else:
                parameters.pop("roomIds", None)
        elif device.type_id == ROBOT_TYPE:
            # 扫地机器人没有可写能力，不能当作普通设备或温控设备编排。
            raise SceneError(
                "ACTION_DEVICE_UNSUPPORTED", f"第 {position + 1} 个动作的设备是扫地机器人，请改用机器人指令", 422,
                position=position, deviceId=device.device_id,
            )
        elif action.action_type == "device_command":
            if action.capability is None or action.value is None:
                raise SceneError(
                    "ACTION_VALUE_REQUIRED", f"第 {position + 1} 个动作缺少能力或参数", 422,
                    position=position,
                )
            self._control.validate(action.device_id, action.capability, action.value)
        elif action.action_type == "dynamic_temperature":
            self._require_capability(device, "targetTemperature", position)
            self._require_capability(device, "mode", position)
            raw = parameters.get("strategy")
            if raw is not None and not isinstance(raw, dict):
                raise SceneError(
                    "INVALID_TEMPERATURE_STRATEGY", "温控策略必须是对象", 422, position=position,
                )
            try:
                parameters["strategy"] = policy.normalize_strategy(raw)
            except ValueError as error:
                raise SceneError(
                    "INVALID_TEMPERATURE_STRATEGY", str(error), 422, position=position,
                ) from None
        else:
            self._require_capability(device, "targetTemperature", position)
            power_off = parameters.get("powerOff", True)
            if not isinstance(power_off, bool):
                raise SceneError(
                    "INVALID_STOP_TEMPERATURE", "powerOff 必须是布尔值", 422, position=position,
                )
            reason = parameters.get("reason")
            if reason is not None and not isinstance(reason, str):
                raise SceneError(
                    "INVALID_STOP_TEMPERATURE", "reason 必须是字符串", 422, position=position,
                )
            parameters = {"powerOff": power_off}
            if reason:
                parameters["reason"] = reason
        return SceneAction(
            position=position,
            action_type=action.action_type,
            device_id=device.device_id,
            device_name=device.name,
            room_id=device.room_id,
            capability=action.capability,
            # 机器人指令不携带设备值，统一归一化为 None。
            value=None if action.action_type == "robot_command" else action.value,
            delay_ms=action.delay_ms,
            parameters=parameters,
        )

    def _require_capability(self, device: DeviceSnapshot, capability: str, position: int) -> None:
        found = self._devices.capability(device.device_id, capability)
        if found is None or not found["writable"]:
            raise SceneError(
                "ACTION_DEVICE_UNSUPPORTED",
                f"第 {position + 1} 个动作的设备不支持 {capability} 能力",
                422,
                position=position,
                deviceId=device.device_id,
            )

    async def shutdown(self) -> None:
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    def _publish(self, run: SceneRun) -> None:
        self._events.publish("scene.run", run.model_dump(by_alias=True))
