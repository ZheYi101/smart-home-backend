"""业务服务和实时事件均由服务端已认证的账号绑定。"""
from contextlib import closing
from typing import Annotated

from fastapi import Depends, Request

from app.api.auth import require_user
from app.domain.accounts import Principal
from app.application.adaptive import AdaptiveScene
from app.application.devices import ManageDevices
from app.application.environment import ManageEnvironment
from app.application.layout import ManageLayout
from app.application.robot import ManageRobots
from app.application.scenes import ManageScenes
from app.application.temperature import TemperatureService
from app.control.events import EventBus
from app.control.service import DeviceControlService
from app.devices.simulator import SimulatedDeviceAdapter
from app.persistence.devices import SQLiteDeviceRepository
from app.persistence.environment import SQLiteEnvironmentRepository
from app.persistence.layout import SQLiteLayoutRepository
from app.persistence.robot import SQLiteRobotRepository
from app.persistence.robot_runs import SQLiteRobotRunRepository
from app.persistence.scenes import SQLiteSceneRepository
from app.persistence.sqlite import SQLiteDatabase


class Workspace:
    def __init__(self, database: SQLiteDatabase):
        layouts = SQLiteLayoutRepository(database)
        self.layout = ManageLayout(layouts)
        self.device_repository = devices = SQLiteDeviceRepository(database, layouts.item_locations)
        scenes = SQLiteSceneRepository(database, layouts.item_locations)
        environment = SQLiteEnvironmentRepository(database)
        self.events = events = EventBus()
        adapter = SimulatedDeviceAdapter()
        self.control = control = DeviceControlService(devices, adapter, events)
        self.temperature = temperature = TemperatureService(environment, devices, control, events)
        self.devices = ManageDevices(devices, control, adapter, events, temperature.end_for_manual)
        # 机器人服务先于场景创建：场景的机器人指令动作复用它的同步命令入口。
        self.robots = ManageRobots(
            SQLiteRobotRepository(database), devices, layouts, events,
            runs=SQLiteRobotRunRepository(database),
        )
        self.scenes = ManageScenes(scenes, devices, control, temperature, events, robots=self.robots)
        adaptive = AdaptiveScene(environment, devices, control)
        self.environment = ManageEnvironment(environment, temperature, events, adaptive, devices)
        self.control.on_manual_success = self.environment.manual_confirmed


class Workspaces:
    def __init__(self, database: SQLiteDatabase):
        self.database = database
        self._active: dict[str, Workspace] = {}

    def for_user(self, user: Principal) -> Workspace:
        # 只在事件循环中创建。模拟设备、控制队列和订阅者都不能跨账号共享。
        if user.id not in self._active:
            self._active[user.id] = Workspace(self.database.for_owner(user.id))
            self._active[user.id].environment.restore_timers()
            self._active[user.id].robots.restore_tasks()
        return self._active[user.id]

    def recover(self) -> None:
        with closing(self.database.connect()) as db:
            owners = db.execute("""
                SELECT owner_id FROM device_commands WHERE status IN ('pending', 'running')
                UNION SELECT owner_id FROM scene_runs WHERE status IN ('pending', 'running')
            """).fetchall()
        for row in owners:
            scoped = self.database.for_owner(row[0])
            SQLiteDeviceRepository(scoped).recover_interrupted_commands()
            SQLiteSceneRepository(scoped).recover_interrupted_runs()

    async def shutdown(self) -> None:
        for workspace in self._active.values():
            await workspace.environment.shutdown()
            await workspace.scenes.shutdown()
            await workspace.temperature.shutdown()
            await workspace.robots.shutdown()
            await workspace.control.shutdown()
        self._active.clear()


async def current_workspace(request: Request, user: Principal = Depends(require_user)) -> Workspace:
    workspace = request.app.state.workspaces.for_user(user)
    request.state.workspace = workspace
    return workspace


CurrentWorkspace = Annotated[Workspace, Depends(current_workspace)]
