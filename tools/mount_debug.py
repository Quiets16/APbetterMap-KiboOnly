"""实时打印骑乘检测结果与各分项判据，用于在真实游戏画面上诊断 HUD 布局。

需要游戏处于窗口/无边框全屏且右下角 HUD 可见（与扫图页一致的截图条件）。

用法：
    python tools/mount_debug.py              # 每秒采样一次并打印
    python tools/mount_debug.py --save       # 同时把 ROI 图存到 data/mount_debug/
    python tools/mount_debug.py --hz 4       # 自定义采样频率
"""
import argparse
from pathlib import Path
import sys
from time import perf_counter, sleep

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bsm.capture import Capture  # noqa: E402
from bsm.imageio import imwrite_any  # noqa: E402
from bsm.kibo_catch import default_ocr, default_ocr_available  # noqa: E402
from bsm.mount import inspect_mount_state  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description="骑乘状态识别现场调试工具")
    parser.add_argument("--hz", type=float, default=1.0, help="采样频率（Hz），默认 1.0")
    parser.add_argument("--save", action="store_true", help="将每次采样的右下角 ROI 存为 PNG")
    parser.add_argument("--no-ocr", action="store_true", help="禁用右侧文字 OCR，仅测试纯视觉路径")
    args = parser.parse_args()

    out_dir = Path(__file__).resolve().parents[1] / "data" / "mount_debug"
    if args.save:
        out_dir.mkdir(parents=True, exist_ok=True)

    capture = Capture()
    preferred_band = None
    print("开始监测右下角骑乘 HUD（按 Ctrl+C 结束）…")
    try:
        while True:
            start = perf_counter()
            if capture.hwnd is None:
                capture.grab(start)
            frame, client_size = capture.grab_mount_roi()
            if frame is None:
                print("未找到游戏或右下角 HUD 被遮挡")
            else:
                use_ocr = (not args.no_ocr) and default_ocr_available()
                obs = inspect_mount_state(
                    frame,
                    client_size,
                    ocr_fn=default_ocr if use_ocr else None,
                    ocr_available_fn=default_ocr_available if use_ocr else None,
                    preferred_text_band=preferred_band,
                )
                if isinstance(obs.metrics, dict) and "ocr_band" in obs.metrics:
                    preferred_band = obs.metrics["ocr_band"]
                metrics_text = " ".join(f"{k}={v}" for k, v in obs.metrics.items())
                status = "骑乘" if obs.state.mounted else "未骑乘"
                dash = "冲刺就绪" if obs.state.dash_ready else "冷却中/无"
                print(
                    f"{status}（{dash}） kind={obs.kind} reason={obs.reason} "
                    f"layout={obs.layout} size={client_size} [{metrics_text}]"
                )
                if args.save:
                    path = out_dir / f"mount_{int(perf_counter() * 1000)}.png"
                    imwrite_any(path, frame)
                    print(f"  已保存 {path}")
            sleep(max(0.0, 1.0 / max(0.2, args.hz) - (perf_counter() - start)))
    except KeyboardInterrupt:
        pass
    finally:
        capture.close()


if __name__ == "__main__":
    main()
