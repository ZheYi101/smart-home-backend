"""E2 纯路径规划：从布局构建栅格地图，用牛耕式扫描 + A* 连接生成覆盖路径。

不依赖数据库、协程或时钟，便于用固定户型复测绕行与不可达反馈。
"""
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
import heapq
import math

from app.domain.robot import DEFAULT_CELL_CM, CoveragePlan, GridPoint

DEFAULT_ROBOT_RADIUS_CM = 14
# 斜行一格的代价（相对直行一格为 1）。
_DIAGONAL = math.sqrt(2)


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
    # 每个可通行格所在的房间 id；门洞里的格不在任何房间多边形内，没有房间数据时全为空串。
    room_of: dict[tuple[int, int], str] = field(default_factory=dict)

    def center(self, cell: tuple[int, int]) -> tuple[float, float]:
        return (
            self.origin_x_cm + (cell[0] + 0.5) * self.cell_cm,
            self.origin_y_cm + (cell[1] + 0.5) * self.cell_cm,
        )

    def point(self, cell: tuple[int, int]) -> GridPoint:
        x, y = self.center(cell)
        return GridPoint(x_cm=round(x, 2), y_cm=round(y, 2))

    def cell_of(self, point: tuple[float, float] | GridPoint) -> tuple[int, int]:
        """坐标所在栅格；越界时夹到网格范围内，调用方再用 free 判断。"""
        x, y = (point.x_cm, point.y_cm) if isinstance(point, GridPoint) else point
        col = int((x - self.origin_x_cm) // self.cell_cm)
        row = int((y - self.origin_y_cm) // self.cell_cm)
        return min(max(col, 0), self.columns - 1), min(max(row, 0), self.rows - 1)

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


def _pick(mapping: dict, snake: str, camel: str, default=None):
    """布局可能是用例层 dump 的 snake_case，也可能是前端原样的 camelCase。"""
    if snake in mapping:
        return mapping[snake]
    return mapping.get(camel, default)


def _polygon(vertices: list[dict]) -> list[tuple[float, float]]:
    return [(float(_pick(v, "x_cm", "xCm")), float(_pick(v, "y_cm", "yCm"))) for v in vertices]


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


def _wall_line(wall: dict) -> tuple[float, float, float, float] | None:
    start_pt, end_pt = wall.get("start") or {}, wall.get("end") or {}
    if not start_pt or not end_pt:
        return None
    return (
        float(_pick(start_pt, "x_cm", "xCm")), float(_pick(start_pt, "y_cm", "yCm")),
        float(_pick(end_pt, "x_cm", "xCm")), float(_pick(end_pt, "y_cm", "yCm")),
    )


def _floor_openings(layout: dict, closed_opening_ids: set[str] | None = None) -> list[dict]:
    """只有落地门洞可供机器人通行；窗台下的窗户仍视为障碍。

    closed_opening_ids 是关着的门：门板挡住门洞，按墙体处理，门后的房间随之不可达。
    """
    return [
        opening for opening in layout.get("doorways", [])
        if float(_pick(opening, "bottom_cm", "bottomCm", 0) or 0) <= 1
        and opening.get("id") not in (closed_opening_ids or set())
    ]


def _doorway_segments(layout: dict, closed_opening_ids: set[str] | None = None) -> list[tuple[float, float, float, float]]:
    """把落地门洞换算成墙上的实际线段，供房间边界内缩检查放行。"""
    walls = {wall["id"]: wall for wall in layout.get("walls", []) if wall.get("id")}
    segments = []
    for opening in _floor_openings(layout, closed_opening_ids):
        wall = walls.get(_pick(opening, "wall_id", "wallId"))
        line = _wall_line(wall) if wall else None
        if line is None:
            continue
        x1, y1, x2, y2 = line
        length = math.hypot(x2 - x1, y2 - y1)
        if length <= 1e-9:
            continue
        offset = float(_pick(opening, "offset_cm", "offsetCm", 0))
        width = float(_pick(opening, "width_cm", "widthCm", 0))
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


def _openings_by_wall(layout: dict, closed_opening_ids: set[str] | None = None) -> dict[str, list[tuple[float, float]]]:
    result: dict[str, list[tuple[float, float]]] = {}
    for opening in _floor_openings(layout, closed_opening_ids):
        wall_id = _pick(opening, "wall_id", "wallId")
        if not wall_id:
            continue
        offset = float(_pick(opening, "offset_cm", "offsetCm", 0))
        width = float(_pick(opening, "width_cm", "widthCm", 0))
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
    closed_opening_ids: set[str] | None = None,
) -> GridMap:
    """按房间多边形、墙体、门洞与地面家具构建可通行栅格。

    ignore_item_ids 用于排除机器人自身等会移动的占位物品，避免其初始位置被当成永久障碍。
    closed_opening_ids 是关着的门的门洞 id：门板挡住门洞，按墙体处理。
    """
    boundary = _polygon(layout.get("boundary") or [])
    room_polys = [
        (str(_pick(room, "id", "id", "") or ""), _polygon(room["vertices"]))
        for room in layout.get("rooms", []) if room.get("vertices")
    ]
    rooms = [polygon for _, polygon in room_polys]
    allowed = rooms or ([boundary] if boundary else [])
    if not allowed:
        return GridMap(floor_id, cell_cm, 0, 0, 0, 0)

    all_points = [point for polygon in allowed for point in polygon]
    xs = [p[0] for p in all_points]
    ys = [p[1] for p in all_points]
    origin_x, origin_y = min(xs), min(ys)
    columns = max(1, math.ceil((max(xs) - origin_x) / cell_cm))
    rows = max(1, math.ceil((max(ys) - origin_y) / cell_cm))

    openings = _openings_by_wall(layout, closed_opening_ids)
    doorway_segments = _doorway_segments(layout, closed_opening_ids)
    walls = []
    for wall in layout.get("walls", []):
        line = _wall_line(wall)
        if line is None:
            continue
        x1, y1, x2, y2 = line
        length = math.hypot(x2 - x1, y2 - y1)
        thickness = float(_pick(wall, "thickness_cm", "thicknessCm", 12))
        wall_id = wall.get("id", "")
        walls.append((x1, y1, x2, y2, length, thickness / 2 + robot_radius_cm, openings.get(wall_id, [])))

    ignored = ignore_item_ids or set()
    obstacles = []
    for item in layout.get("items", []):
        if item.get("id") in ignored:
            continue
        if _pick(item, "anchor_type", "anchorType", "floor") != "floor":
            continue
        anchor = item.get("position") or {}
        if "x_cm" not in anchor and "xCm" not in anchor:
            continue
        cx = float(_pick(anchor, "x_cm", "xCm", 0))
        cy = float(_pick(anchor, "y_cm", "yCm", 0))
        dimensions = item.get("dimensions") or {}
        width = float(_pick(dimensions, "width_cm", "widthCm", 0))
        depth = float(_pick(dimensions, "depth_cm", "depthCm", 0))
        rotation = float(_pick(item, "rotation_deg", "rotationDeg", 0))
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
                if not edge_clear:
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
    for cell in free:
        x, y = grid.center(cell)
        grid.room_of[cell] = next((room_id for room_id, polygon in room_polys if _point_in_polygon(x, y, polygon)), "")
    if start is not None:
        grid.dock = grid.nearest_free(start[0], start[1]) or (next(iter(free)) if free else (0, 0))
    elif free:
        grid.dock = min(free, key=lambda cell: (cell[0] + cell[1], cell[0]))
    return grid


def _neighbors(cell: tuple[int, int]) -> list[tuple[int, int]]:
    """四邻域，只用于连通性：不切角的八邻域移动与四邻域的连通关系相同。"""
    col, row = cell
    return [(col + 1, row), (col - 1, row), (col, row + 1), (col, row - 1)]


def _moves(cell: tuple[int, int], domain: set[tuple[int, int]]) -> list[tuple[tuple[int, int], float]]:
    """八邻域移动及代价：直行 1，斜行 √2。斜行不切角——两侧的直行格都必须可通行。"""
    col, row = cell
    moves: list[tuple[tuple[int, int], float]] = []
    for dc, dr in ((1, 0), (-1, 0), (0, 1), (0, -1)):
        neighbor = (col + dc, row + dr)
        if neighbor in domain:
            moves.append((neighbor, 1.0))
    for dc, dr in ((1, 1), (1, -1), (-1, 1), (-1, -1)):
        neighbor = (col + dc, row + dr)
        if neighbor in domain and (col + dc, row) in domain and (col, row + dr) in domain:
            moves.append((neighbor, _DIAGONAL))
    return moves


def _octile(a: tuple[int, int], b: tuple[int, int]) -> float:
    """八邻域移动（直行 1、斜行 √2）下的最短距离估计，作 A* 启发式。"""
    dx, dy = abs(a[0] - b[0]), abs(a[1] - b[1])
    return max(dx, dy) + (_DIAGONAL - 2) * min(dx, dy)


def path_length_cm(start_x: float, start_y: float, path: list[GridPoint]) -> float:
    """从当前位置沿剩余路径走到底的真实长度（厘米），用来估算剩余时间。"""
    length = 0.0
    x, y = start_x, start_y
    for point in path:
        length += math.hypot(point.x_cm - x, point.y_cm - y)
        x, y = point.x_cm, point.y_cm
    return length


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
    """八邻域 A*（斜行不切角）。allowed 用于限定当前连通区域，返回含起终点的格序列。"""
    domain = allowed if allowed is not None else grid.free
    if start not in domain or goal not in domain:
        return []
    if start == goal:
        return [start]
    heap = [(_octile(start, goal), 0.0, start)]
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
        for neighbor, step in _moves(current, domain):
            next_cost = base + step
            if next_cost < cost.get(neighbor, math.inf):
                cost[neighbor] = next_cost
                came_from[neighbor] = current
                heapq.heappush(heap, (next_cost + _octile(neighbor, goal), next_cost, neighbor))
    return []


def _runs_by_row(
    cells: set[tuple[int, int]], rows: int, room_of: dict[tuple[int, int], str] | None = None,
) -> list[tuple[list[tuple[int, int]], str]]:
    """逐行的连续段及其所在房间。同一行里跨房间的段在房间边界处断开，一个房间扫完再去下一个。

    门洞里的格不属于任何房间：并入同一行里左边最近的房间，行首则并入右边的。
    """
    rooms_of = room_of or {}
    runs: list[tuple[list[tuple[int, int]], str]] = []
    by_row: dict[int, list[int]] = {}
    for col, row in cells:
        by_row.setdefault(row, []).append(col)
    for row in range(rows):
        cols = sorted(by_row.get(row, []))
        owners = [rooms_of.get((col, row), "") for col in cols]
        for index in range(1, len(owners)):
            owners[index] = owners[index] or owners[index - 1]
        for index in range(len(owners) - 2, -1, -1):
            owners[index] = owners[index] or owners[index + 1]
        current: list[tuple[int, int]] = []
        owner = ""
        for col, room in zip(cols, owners):
            if current and (col != current[-1][0] + 1 or room != owner):
                runs.append((current, owner))
                current = []
            current.append((col, row))
            owner = room
        if current:
            runs.append((current, owner))
    return runs


def _flood(
    grid: GridMap,
    start: tuple[int, int],
    moves: dict[tuple[int, int], list[tuple[tuple[int, int], float]]],
    until: Callable[[set[tuple[int, int]]], bool] | None = None,
) -> tuple[dict, dict]:
    """从起点到各格的最短路（八邻域，斜行 √2）：距离表与前驱表，用来按可走距离挑下一段。

    moves 是按可通行域预先算好的邻接表（每次规划只算一遍）。until 接收「已确定最短距离的格」集合，
    返回 True 时提前结束：挑最近段只需要若干端点的距离，端点都定下来后不必淹没整张图。
    已经确定的端点距离不会再变，没确定的端点距离只会更大，所以提前停不影响挑出来的结果。
    """
    dist = {start: 0.0}
    came: dict[tuple[int, int], tuple[int, int]] = {}
    settled: set[tuple[int, int]] = set()
    heap = [(0.0, start)]
    while heap:
        base, current = heapq.heappop(heap)
        if base > dist.get(current, math.inf):
            continue
        settled.add(current)
        if until is not None and until(settled):
            break
        for neighbor, step in moves[current]:
            cost = base + step
            if cost < dist.get(neighbor, math.inf):
                dist[neighbor] = cost
                came[neighbor] = current
                heapq.heappush(heap, (cost, neighbor))
    return dist, came


def _zone_bounds(zone) -> tuple[float, float, float, float]:
    """接受 RobotZone 或 snake_case / camelCase 字典，返回 (x0, y0, x1, y1)。"""
    if isinstance(zone, dict):
        x = float(_pick(zone, "x_cm", "xCm"))
        y = float(_pick(zone, "y_cm", "yCm"))
        width = float(_pick(zone, "width_cm", "widthCm"))
        depth = float(_pick(zone, "depth_cm", "depthCm"))
    else:
        x, y, width, depth = zone.x_cm, zone.y_cm, zone.width_cm, zone.depth_cm
    return x, y, x + width, y + depth


def cells_in_rooms(grid: GridMap, rooms: list[dict], room_ids: list[str]) -> set[tuple[int, int]]:
    """指定房间内的可通行格；房间不存在或没有名字时返回空集。"""
    wanted = set(room_ids)
    polygons = [_polygon(room["vertices"]) for room in rooms if room.get("id") in wanted and room.get("vertices")]
    if not polygons:
        return set()
    return {cell for cell in grid.free if any(_point_in_polygon(*grid.center(cell), polygon) for polygon in polygons)}


def cells_in_zone(grid: GridMap, zone) -> set[tuple[int, int]]:
    """框选矩形覆盖到的可通行格（按格心判断）。"""
    x0, y0, x1, y1 = _zone_bounds(zone)
    return {
        cell for cell in grid.free
        if x0 <= (center := grid.center(cell))[0] <= x1 and y0 <= center[1] <= y1
    }


def cells_in_zones(grid: GridMap, zones) -> set[tuple[int, int]]:
    """多个框选矩形覆盖到的可通行格（并集）。"""
    return set().union(*(cells_in_zone(grid, zone) for zone in zones)) if zones else set()


def plan_coverage(
    grid: GridMap,
    start: tuple[int, int] | None = None,
    targets: set[tuple[int, int]] | None = None,
) -> CoveragePlan:
    """牛耕式逐行扫描，段间用最短路绕行连接。

    访问顺序：先把离当前位置最近的房间扫完，再换下一个房间；房间内每次挑两端离当前位置
    最近的段，从近端进入（牛耕式单元分解的邻接图思想）。“最近”按可走距离算而不是直线距离：
    门在墙另一侧的房间直线距离很近，实际要绕过门洞，按直线挑会先把近处的房间落下去别处，
    最后再折回来补床边、桌边的窄条，一来一回全是重复经过。targets 限定要覆盖的格子，
    用于按房间、划区以及回充后续扫；途经格也会计入覆盖。
    """
    origin = grid.nearest_free(start[0], start[1]) if start is not None else grid.dock
    reachable = reachable_cells(grid, origin) if origin is not None else set()
    unreachable = grid.free - reachable
    todo = (set(targets) & reachable) if targets is not None else reachable
    # 目标格里从起点走不到的部分；整层清扫时即所有不可达格。
    blocked = (set(targets) - reachable) if targets is not None else unreachable
    if origin is None:
        return CoveragePlan(
            floor_id=grid.floor_id, cell_cm=grid.cell_cm, columns=grid.columns, rows=grid.rows,
            free_cells=0, reachable_cells=0, unreachable_cells=0, target_cells=0, path=[], coverage_percent=0,
            reachable=False, message="当前户型没有可通行的地面空间，请先保存房间与家具布局",
        )

    path_cells: list[tuple[int, int]] = [origin]
    marks: list[bool] = [origin in todo]
    covered = {origin} & todo

    def record(cell: tuple[int, int]) -> None:
        first = cell in todo and cell not in covered
        if first:
            covered.add(cell)
        path_cells.append(cell)
        marks.append(first)

    def reach(dist: dict, run: list[tuple[int, int]]) -> float:
        return min(dist.get(run[0], math.inf), dist.get(run[-1], math.inf))

    current = origin
    rooms: dict[str, list[list[tuple[int, int]]]] = {}
    for run, room in _runs_by_row(todo, grid.rows, grid.room_of):
        rooms.setdefault(room, []).append(run)
    # 邻接表只算一遍；房间内挑段时只要剩下各段的两端距离都确定下来就停，不淹没整张图。
    moves = {cell: _moves(cell, reachable) for cell in reachable}
    while rooms:
        dist, came = _flood(grid, current, moves)
        # 先去离当前位置（按可走距离）最近的房间，扫完再换房间，不在几个房间之间来回穿插。
        room = min(rooms, key=lambda name: min(reach(dist, run) for run in rooms[name]))
        while rooms[room]:
            index = min(range(len(rooms[room])), key=lambda i: reach(dist, rooms[room][i]))
            run = rooms[room].pop(index)
            if dist.get(run[-1], math.inf) < dist.get(run[0], math.inf):
                run = run[::-1]
            link = [run[0]]
            while link[-1] != current:
                link.append(came[link[-1]])
            link.reverse()
            for cell in link[1:]:
                record(cell)
            for cell in run:
                if cell in covered:
                    continue
                step = a_star(grid, path_cells[-1], cell, reachable)
                if not step:
                    continue
                for linked in step[1:]:
                    record(linked)
            current = path_cells[-1]
            if rooms[room]:
                pending = rooms[room]
                dist, came = _flood(
                    grid, current, moves,
                    until=lambda settled: all(run[0] in settled and run[-1] in settled for run in pending),
                )
        del rooms[room]

    total = len(grid.free)
    covered_percent = round(len(covered) / len(todo) * 100, 1) if todo else 0
    if not todo:
        message = "所选范围内没有可到达的地面，请调整范围或先清理通路"
    else:
        message = coverage_summary(len(todo), len(blocked))
    return CoveragePlan(
        floor_id=grid.floor_id, cell_cm=grid.cell_cm, columns=grid.columns, rows=grid.rows,
        free_cells=total, reachable_cells=len(reachable), unreachable_cells=len(blocked),
        target_cells=len(todo), path=[grid.point(cell) for cell in path_cells], marks=marks,
        coverage_percent=covered_percent, reachable=not blocked and bool(todo), message=message,
    )


def coverage_summary(covered: int, blocked: int, closed_doors: list[str] | None = None) -> str:
    """覆盖结果的一句话摘要：规划预览与清扫收尾共用同一口径，按实际格数措辞。

    有门关着且存在不可达格时，把原因说成门而不是泛泛的「家具或墙体」，用户才知道该去开门。
    """
    if blocked:
        if closed_doors:
            label = "、".join(closed_doors)
            return f"{label}未开，{blocked} 个栅格不可达；已绕行覆盖其余 {covered} 个栅格"
        return f"家具或墙体封堵通路，{blocked} 个栅格不可达；已绕行覆盖其余 {covered} 个栅格"
    return f"已按栅格牛耕式与 A* 规划覆盖 {covered} 个可通行栅格"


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
