"""E2 纯路径规划：从布局构建栅格地图，用牛耕式扫描 + A* 连接生成覆盖路径。

不依赖数据库、协程或时钟，便于用固定户型复测绕行与不可达反馈。
"""
from collections import deque
from dataclasses import dataclass, field
import heapq
import math

from app.domain.robot import CoveragePlan, GridPoint

DEFAULT_CELL_CM = 25
DEFAULT_ROBOT_RADIUS_CM = 14


@dataclass
class GridMap:
    floor_id: str
    cell_cm: int
    origin_x_cm: float
    origin_y_cm: float
    columns: int
    rows: int
    free: set[tuple[int, int]] = field(default_factory=set)
    dock: tuple[int, int] = (0, 0)

    def center(self, cell: tuple[int, int]) -> tuple[float, float]:
        return (
            self.origin_x_cm + (cell[0] + 0.5) * self.cell_cm,
            self.origin_y_cm + (cell[1] + 0.5) * self.cell_cm,
        )

    def point(self, cell: tuple[int, int]) -> GridPoint:
        x, y = self.center(cell)
        return GridPoint(x_cm=round(x, 2), y_cm=round(y, 2))

    def nearest_free(self, x_cm: float, y_cm: float) -> tuple[int, int] | None:
        if not self.free:
            return None
        col = int((x_cm - self.origin_x_cm) // self.cell_cm)
        row = int((y_cm - self.origin_y_cm) // self.cell_cm)
        if (col, row) in self.free:
            return col, row
        best = min(
            self.free,
            key=lambda cell: (self.center(cell)[0] - x_cm) ** 2 + (self.center(cell)[1] - y_cm) ** 2,
        )
        return best


def _polygon(vertices: list[dict]) -> list[tuple[float, float]]:
    return [(float(v["x_cm"]), float(v["y_cm"])) for v in vertices]


def _point_in_polygon(x: float, y: float, polygon: list[tuple[float, float]]) -> bool:
    inside = False
    count = len(polygon)
    for index in range(count):
        x1, y1 = polygon[index]
        x2, y2 = polygon[(index + 1) % count]
        if (y1 > y) != (y2 > y):
            crossing = x1 + (y - y1) * (x2 - x1) / (y2 - y1)
            if x < crossing:
                inside = not inside
    return inside


def _segment_distance(x: float, y: float, x1: float, y1: float, x2: float, y2: float) -> tuple[float, float]:
    dx, dy = x2 - x1, y2 - y1
    length_sq = dx * dx + dy * dy
    if length_sq <= 1e-9:
        return math.hypot(x - x1, y - y1), 0.0
    t = max(0.0, min(1.0, ((x - x1) * dx + (y - y1) * dy) / length_sq))
    return math.hypot(x - (x1 + t * dx), y - (y1 + t * dy)), t


def _in_rotated_rect(
    x: float, y: float, cx: float, cy: float, width: float, depth: float, rotation_deg: float, margin: float,
) -> bool:
    angle = math.radians(rotation_deg)
    dx, dy = x - cx, y - cy
    local_x = dx * math.cos(angle) + dy * math.sin(angle)
    local_y = -dx * math.sin(angle) + dy * math.cos(angle)
    return abs(local_x) <= width / 2 + margin and abs(local_y) <= depth / 2 + margin


def _doorway_segments(layout: dict) -> list[tuple[float, float, float, float]]:
    """把落地门洞换算成墙上的实际线段，供房间边界内缩检查放行。"""
    walls = {wall["id"]: wall for wall in layout.get("walls", []) if wall.get("id")}
    segments = []
    for opening in layout.get("doorways", []):
        if float(opening.get("bottom_cm", opening.get("bottomCm", 0))) > 1:
            continue
        wall = walls.get(opening.get("wall_id") or opening.get("wallId"))
        if not wall:
            continue
        start_pt, end_pt = wall.get("start") or {}, wall.get("end") or {}
        if not start_pt or not end_pt:
            continue
        x1, y1 = float(start_pt["x_cm"]), float(start_pt["y_cm"])
        x2, y2 = float(end_pt["x_cm"]), float(end_pt["y_cm"])
        length = math.hypot(x2 - x1, y2 - y1)
        if length <= 1e-9:
            continue
        offset = float(opening.get("offset_cm", opening.get("offsetCm", 0)))
        width = float(opening.get("width_cm", opening.get("widthCm", 0)))
        low, high = (offset - width / 2) / length, (offset + width / 2) / length
        segments.append((
            x1 + (x2 - x1) * low, y1 + (y2 - y1) * low,
            x1 + (x2 - x1) * high, y1 + (y2 - y1) * high,
        ))
    return segments


def _in_doorway(x: float, y: float, segments: list[tuple[float, float, float, float]], radius: float) -> bool:
    for x1, y1, x2, y2 in segments:
        dx, dy = x2 - x1, y2 - y1
        length_sq = dx * dx + dy * dy
        if length_sq <= 1e-9:
            continue
        # 用未截断的投影参数判断是否真正落在门洞开口内，避免墙端附近被误放行。
        t = ((x - x1) * dx + (y - y1) * dy) / length_sq
        if t < -1e-6 or t > 1 + 1e-6:
            continue
        if math.hypot(x - (x1 + t * dx), y - (y1 + t * dy)) <= radius + 2:
            return True
    return False


def _openings_by_wall(layout: dict) -> dict[str, list[tuple[float, float]]]:
    """只有落地门洞可供机器人通行；窗台下的窗户仍视为障碍。"""
    result: dict[str, list[tuple[float, float]]] = {}
    for opening in layout.get("doorways", []):
        wall_id = opening.get("wall_id") or opening.get("wallId")
        if not wall_id or float(opening.get("bottom_cm", opening.get("bottomCm", 0))) > 1:
            continue
        offset = float(opening.get("offset_cm", opening.get("offsetCm", 0)))
        width = float(opening.get("width_cm", opening.get("widthCm", 0)))
        result.setdefault(wall_id, []).append((offset - width / 2, offset + width / 2))
    return result


def build_grid(
    layout: dict,
    *,
    floor_id: str = "",
    cell_cm: int = DEFAULT_CELL_CM,
    robot_radius_cm: float = DEFAULT_ROBOT_RADIUS_CM,
    start: tuple[float, float] | None = None,
    ignore_item_ids: set[str] | None = None,
) -> GridMap:
    """按房间多边形、墙体、门洞与地面家具构建可通行栅格。

    ignore_item_ids 用于排除机器人自身等会移动的占位物品，避免其初始位置被当成永久障碍。
    """
    boundary = _polygon(layout.get("boundary") or [])
    rooms = [_polygon(room["vertices"]) for room in layout.get("rooms", []) if room.get("vertices")]
    allowed = rooms or ([boundary] if boundary else [])
    if not allowed:
        return GridMap(floor_id, cell_cm, 0, 0, 0, 0)

    all_points = [point for polygon in allowed for point in polygon]
    xs = [p[0] for p in all_points]
    ys = [p[1] for p in all_points]
    origin_x, origin_y = min(xs), min(ys)
    columns = max(1, math.ceil((max(xs) - origin_x) / cell_cm))
    rows = max(1, math.ceil((max(ys) - origin_y) / cell_cm))

    openings = _openings_by_wall(layout)
    doorway_segments = _doorway_segments(layout)
    walls = []
    for wall in layout.get("walls", []):
        start_point = wall.get("start") or {}
        end_point = wall.get("end") or {}
        if not start_point or not end_point:
            continue
        x1, y1 = float(start_point["x_cm"]), float(start_point["y_cm"])
        x2, y2 = float(end_point["x_cm"]), float(end_point["y_cm"])
        length = math.hypot(x2 - x1, y2 - y1)
        thickness = float(wall.get("thickness_cm", 12))
        wall_id = wall.get("id", "")
        walls.append((x1, y1, x2, y2, length, thickness / 2 + robot_radius_cm, openings.get(wall_id, [])))

    ignored = ignore_item_ids or set()
    obstacles = []
    for item in layout.get("items", []):
        if item.get("id") in ignored:
            continue
        if item.get("anchor_type", item.get("anchorType", "floor")) != "floor":
            continue
        anchor = item.get("position") or {}
        if "x_cm" not in anchor and "xCm" not in anchor:
            continue
        cx = float(anchor.get("x_cm", anchor.get("xCm", 0)))
        cy = float(anchor.get("y_cm", anchor.get("yCm", 0)))
        dimensions = item.get("dimensions") or {}
        width = float(dimensions.get("width_cm", dimensions.get("widthCm", 0)))
        depth = float(dimensions.get("depth_cm", dimensions.get("depthCm", 0)))
        rotation = float(item.get("rotation_deg", item.get("rotationDeg", 0)))
        obstacles.append((cx, cy, width, depth, rotation, robot_radius_cm))

    free: set[tuple[int, int]] = set()
    for row in range(rows):
        for col in range(columns):
            x = origin_x + (col + 0.5) * cell_cm
            y = origin_y + (row + 0.5) * cell_cm
            if not any(_point_in_polygon(x, y, polygon) for polygon in allowed):
                continue
            # 离房间边缘不足一个机身半径时不能安全通过。
            edge_clear = True
            for polygon in allowed:
                for index in range(len(polygon)):
                    p1, p2 = polygon[index], polygon[(index + 1) % len(polygon)]
                    distance, _ = _segment_distance(x, y, p1[0], p1[1], p2[0], p2[1])
                    if distance < robot_radius_cm:
                        if _in_doorway(x, y, doorway_segments, robot_radius_cm):
                            continue
                        edge_clear = False
                        break
                if edge_clear:
                    break
            if not edge_clear:
                continue
            blocked = False
            for x1, y1, x2, y2, length, clearance, spans in walls:
                distance, t = _segment_distance(x, y, x1, y1, x2, y2)
                if distance >= clearance:
                    continue
                along = t * length
                if any(low <= along <= high for low, high in spans):
                    continue
                blocked = True
                break
            if blocked:
                continue
            for cx, cy, width, depth, rotation, margin in obstacles:
                if _in_rotated_rect(x, y, cx, cy, width, depth, rotation, margin):
                    blocked = True
                    break
            if not blocked:
                free.add((col, row))

    grid = GridMap(floor_id, cell_cm, origin_x, origin_y, columns, rows, free)
    if start is not None:
        grid.dock = grid.nearest_free(start[0], start[1]) or (next(iter(free)) if free else (0, 0))
    elif free:
        dock = min(free, key=lambda cell: (cell[0] + cell[1], cell[0]))
        grid.dock = dock
    return grid


def _neighbors(cell: tuple[int, int]) -> list[tuple[int, int]]:
    col, row = cell
    return [(col + 1, row), (col - 1, row), (col, row + 1), (col, row - 1)]


def reachable_cells(grid: GridMap, start: tuple[int, int]) -> set[tuple[int, int]]:
    if start not in grid.free:
        return set()
    seen = {start}
    queue = deque([start])
    while queue:
        current = queue.popleft()
        for neighbor in _neighbors(current):
            if neighbor in grid.free and neighbor not in seen:
                seen.add(neighbor)
                queue.append(neighbor)
    return seen


def a_star(
    grid: GridMap,
    start: tuple[int, int],
    goal: tuple[int, int],
    allowed: set[tuple[int, int]] | None = None,
) -> list[tuple[int, int]]:
    """四邻域 A*。allowed 用于限定当前连通区域，返回含起终点的格序列。"""
    domain = allowed if allowed is not None else grid.free
    if start not in domain or goal not in domain:
        return []
    if start == goal:
        return [start]
    heap = [(abs(goal[0] - start[0]) + abs(goal[1] - start[1]), 0, start)]
    came_from: dict[tuple[int, int], tuple[int, int]] = {}
    cost: dict[tuple[int, int], float] = {start: 0.0}
    while heap:
        _, _, current = heapq.heappop(heap)
        if current == goal:
            path = [goal]
            while path[-1] != start:
                path.append(came_from[path[-1]])
            return list(reversed(path))
        base = cost[current]
        for neighbor in _neighbors(current):
            if neighbor not in domain:
                continue
            next_cost = base + 1
            if next_cost < cost.get(neighbor, math.inf):
                cost[neighbor] = next_cost
                came_from[neighbor] = current
                priority = next_cost + abs(goal[0] - neighbor[0]) + abs(goal[1] - neighbor[1])
                heapq.heappush(heap, (priority, next_cost, neighbor))
    return []


def _runs_by_row(cells: set[tuple[int, int]], rows: int) -> list[list[tuple[int, int]]]:
    runs: list[list[tuple[int, int]]] = []
    for row in range(rows):
        cols = sorted(col for col, r in cells if r == row)
        current: list[tuple[int, int]] = []
        for col in cols:
            if current and col != current[-1][0] + 1:
                runs.append(current)
                current = []
            current.append((col, row))
        if current:
            runs.append(current)
    return runs


def plan_coverage(
    grid: GridMap,
    start: tuple[int, int] | None = None,
) -> CoveragePlan:
    """牛耕式逐行扫描，段间用 A* 绕行连接；不可达格单独统计并给出反馈。"""
    origin = grid.nearest_free(start[0], start[1]) if start is not None else grid.dock
    reachable = reachable_cells(grid, origin) if origin is not None else set()
    unreachable = grid.free - reachable
    path: list[tuple[int, int]] = [origin] if origin is not None else []
    if origin is None:
        return CoveragePlan(
            floor_id=grid.floor_id, cell_cm=grid.cell_cm, columns=grid.columns, rows=grid.rows,
            free_cells=0, reachable_cells=0, unreachable_cells=0, path=[], coverage_percent=0,
            reachable=False, message="当前户型没有可通行的地面空间，请先保存房间与家具布局",
        )

    covered = {origin}
    runs = _runs_by_row(reachable, grid.rows)
    for index, run in enumerate(runs):
        ordered = list(reversed(run)) if index % 2 else run
        # 从整段中挑离当前位置最近的一端作为进入点，尽量少走回头路。
        entry = min((ordered[0], ordered[-1]), key=lambda cell: abs(cell[0] - path[-1][0]) + abs(cell[1] - path[-1][1]))
        link = a_star(grid, path[-1], entry, reachable)
        path.extend(link[1:])
        sequence = list(reversed(ordered)) if entry == ordered[-1] else ordered
        for cell in sequence:
            if cell in covered:
                continue
            step = a_star(grid, path[-1], cell, reachable)
            path.extend(step[1:])
            covered.add(cell)
        covered.update(ordered)

    total = len(grid.free)
    covered_percent = round(len(covered) / total * 100, 1) if total else 0
    if unreachable:
        message = f"家具或墙体封堵通路，{len(unreachable)} 个栅格不可达；已绕行覆盖其余区域"
    else:
        message = f"已按栅格牛耕式与 A* 规划覆盖 {len(covered)} 个可通行栅格"
    return CoveragePlan(
        floor_id=grid.floor_id, cell_cm=grid.cell_cm, columns=grid.columns, rows=grid.rows,
        free_cells=total, reachable_cells=len(reachable), unreachable_cells=len(unreachable),
        path=[grid.point(cell) for cell in path], coverage_percent=covered_percent,
        reachable=not unreachable, message=message,
    )


def plan_dock(grid: GridMap, current: tuple[int, int] | None, dock: tuple[int, int] | None = None) -> list[tuple[int, int]]:
    goal = dock or grid.dock
    start = grid.nearest_free(current[0], current[1]) if current is not None else goal
    if start is None or goal is None:
        return []
    return a_star(grid, start, goal, reachable_cells(grid, start))


def heading_between(start: tuple[float, float], end: tuple[float, float]) -> float:
    """0° 朝右（+X），90° 朝下（+Y），与域坐标顺时针角度一致。"""
    dx, dy = end[0] - start[0], end[1] - start[1]
    if abs(dx) < 1e-9 and abs(dy) < 1e-9:
        return 0.0
    return round((math.degrees(math.atan2(dy, dx)) + 360) % 360, 1)
