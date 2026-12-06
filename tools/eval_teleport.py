"""实机游戏 M 大地图与世界地图截图离线标定/回归诊断工具。"""
from pathlib import Path
import sys

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from bsm.imageio import imread_any
from bsm.mapdata import MapData
from bsm.poi import POIIndex, is_teleport_point
from bsm.worldmap_vision import (
    detect_map_screen_state,
    find_worldmap_region_button,
    inspect_teleport_panel,
    is_clickable_zoom,
    match_worldmap_viewport,
)


def evaluate_paths(paths):
    maps = {reg: MapData(reg, preload_d2=False) for reg in ("xysg", "fls")}
    pois = {reg: POIIndex.load(reg) for reg in ("xysg", "fls")}
    for raw in paths:
        path = Path(raw)
        frame = imread_any(path)
        if frame is None:
            print(f"[ERROR] 无法读取图像: {path}")
            continue
        h, w = frame.shape[:2]
        state = detect_map_screen_state(frame)
        print(f"=== {path.name} ({w}x{h}) ===")
        print(f"  screen={state.kind} region={state.region} wm_btn={state.worldmap_btn} tl={state.raw_tl!r} tc={state.raw_tc!r}")
        if state.kind == "world_map":
            for reg in ("xysg", "fls", "xll"):
                xy = find_worldmap_region_button(frame, reg)
                if xy is not None:
                    print(f"  worldmap[{reg}] -> ({xy[0]:.1f}, {xy[1]:.1f}) = ({xy[0]/w:.3f}W, {xy[1]/h:.3f}H)")
                else:
                    print(f"  worldmap[{reg}] -> None")
        elif state.kind == "adventure_map":
            pose = match_worldmap_viewport(frame, maps, region_hint=state.region)
            if pose is None:
                print("  pose=None")
            else:
                print(
                    f"  pose: reg={pose.region} score={pose.score:.4f} center=({pose.center_x:.1f},{pose.center_y:.1f}) "
                    f"px/map={pose.px_per_map:.4f} scale_norm={pose.scale_norm:.6f} clickable={is_clickable_zoom(pose.scale_norm)}"
                )
                for p in pois.get(pose.region, POIIndex(())).points:
                    if is_teleport_point(p):
                        sx, sy = pose.map_to_client(p.x, p.y, w, h)
                        if 0 <= sx <= w and 0 <= sy <= h:
                            print(f"    TP {p.name}: ({sx:.1f}, {sy:.1f}) = ({sx/w:.3f}W, {sy/h:.3f}H)")
            panel = inspect_teleport_panel(frame, "")
            if panel.header_text or panel.confirm_xy:
                print(f"  panel: status={panel.status} header={panel.header_text!r} confirm={panel.confirm_xy}")


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if not args:
        print("用法: python tools/eval_teleport.py <截图路径1> [截图路径2 ...]")
        return 1
    evaluate_paths(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
