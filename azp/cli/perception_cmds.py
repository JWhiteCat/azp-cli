"""Vision, OCR, template matching, anomaly recovery, and YOLO CLI subcommands."""
from __future__ import annotations

import argparse
import os
from typing import TYPE_CHECKING

from .common import (
    DEFAULT_DATASET_DIR,
    DEFAULT_MODEL_PATH,
    DEFAULT_SNAPS_DIR,
    DEFAULT_YOLO_CLASSES,
    _load_frame_or_capture,
    _out,
)

if TYPE_CHECKING:
    from PIL import Image


def _match_ocr_text(img: Image.Image, query: str, roi=None, min_score: float = 0.48, exact: bool = False):
    from azp import ocr_tpl

    res = ocr_tpl.ocr_roi(img, roi=roi, min_score=min_score)
    q = query.strip().lower()
    matches = []
    for item in res["items"]:
        txt = str(item["text"]).strip()
        low = txt.lower()
        if (low == q) if exact else (q in low):
            matches.append(item)
    return res, matches


def cmd_find(args: argparse.Namespace) -> None:
    img = _load_frame_or_capture(args)
    roi = tuple(args.roi) if args.roi else None
    res, matches = _match_ocr_text(img, args.text, roi=roi, min_score=args.min_score, exact=args.exact)
    _out(
        {
            "ok": len(matches) > 0,
            "query": args.text,
            "count": len(matches),
            "matches": matches,
            "elapsed_ms": res["elapsed_ms"],
        }
    )


def cmd_click_text(args: argparse.Namespace) -> None:
    img = _load_frame_or_capture(args)
    roi = tuple(args.roi) if args.roi else None
    res, matches = _match_ocr_text(img, args.text, roi=roi, min_score=args.min_score, exact=args.exact)
    if not matches or args.index >= len(matches):
        _out(
            {
                "ok": False,
                "query": args.text,
                "count": len(matches),
                "matches": matches,
                "elapsed_ms": res["elapsed_ms"],
            }
        )
        return
    from azp import input_ctl as ctl
    from azp.win import focus_game

    target = matches[args.index]
    cx, cy = float(target["center"][0]), float(target["center"][1])
    gw = focus_game()
    ctl.mouse_click_client(cx, cy, button=args.button, clicks=args.clicks, hold=args.hold, gw=gw)
    _out({"ok": True, "backend": args.backend, "matched": target, "clicked": [cx, cy]})


def cmd_mask_uid(args: argparse.Namespace) -> None:
    from azp import vision

    color = tuple(args.color)
    if args.out and len(args.paths) != 1:
        raise SystemExit("--out can only be used with a single input path")
    results = [vision.mask_uid_image(p, out_path=args.out, color=color) for p in args.paths]
    _out({"ok": True, "count": len(results), "results": results})


def cmd_ocr(args: argparse.Namespace) -> None:
    from azp import ocr_tpl

    img = _load_frame_or_capture(args)
    roi = tuple(args.roi) if args.roi else None
    res = ocr_tpl.ocr_roi(img, roi=roi, min_score=args.min_score)
    _out(res)


def cmd_read_f(args: argparse.Namespace) -> None:
    from azp import ocr_tpl

    img = _load_frame_or_capture(args)
    res = ocr_tpl.read_interact_prompt(img)
    _out(res)


def cmd_hud_markers(args: argparse.Namespace) -> None:
    from azp import ocr_tpl

    img = _load_frame_or_capture(args)
    kinds = args.kinds if args.kinds else ("chest", "challenge", "wumi", "egg")
    res = ocr_tpl.detect_floating_markers(img, kinds=kinds, use_ocr=not args.no_ocr, threshold=args.threshold)
    _out({"ok": True, "count": len(res), "markers": res})


def cmd_map_pois(args: argparse.Namespace) -> None:
    from azp import ocr_tpl

    img = _load_frame_or_capture(args)
    res = ocr_tpl.detect_world_map_pois(img, use_ocr=args.ocr)
    _out(res)


def cmd_check_anomaly(args: argparse.Namespace) -> None:
    from azp import ocr_tpl

    img = _load_frame_or_capture(args)
    res = ocr_tpl.detect_screen_anomaly(img, use_ocr=not args.no_ocr)
    _out(res)


def cmd_recover(args: argparse.Namespace) -> None:
    from azp import ocr_tpl

    res = ocr_tpl.recover_anomaly(
        auto_confirm_repair=args.auto_confirm,
        dry_run=args.dry_run,
        frame_path=args.frame,
    )
    _out(res)


def cmd_yolo_detect(args: argparse.Namespace) -> None:
    from azp import detector

    img = _load_frame_or_capture(args)
    det = detector.HybridDetector(model_path=args.model, conf_thres=args.conf)
    res = det.detect(img, classes=args.classes, use_ocr=args.ocr)
    _out(res)


def cmd_yolo_bench(args: argparse.Namespace) -> None:
    from azp import detector, ocr_tpl

    img = _load_frame_or_capture(args)
    if args.model and os.path.isfile(args.model):
        yd = detector.YoloOnnxDetector(model_path=args.model, conf_thres=args.conf)
        res = yd.benchmark(img, runs=args.runs)
    else:
        det = detector.HybridDetector(model_path=args.model, conf_thres=args.conf)
        rgb = ocr_tpl._to_rgb_1080(img)
        times = []
        last_cnt = 0
        for _ in range(max(1, args.runs)):
            dets, ms = det.detect_rgb(rgb)
            times.append(ms)
            last_cnt = len(dets)
        res = {
            "ok": True,
            "backend": det.backend_name,
            "model_found": False,
            "model_path": args.model,
            "ort_providers": detector.available_providers(),
            "runs": len(times),
            "avg_ms": round(sum(times) / len(times), 2),
            "est_fps": round(1000.0 / max(0.1, sum(times) / len(times)), 1),
            "last_count": last_cnt,
        }
    _out(res)


def cmd_yolo_init_dataset(args: argparse.Namespace) -> None:
    from azp import detector

    res = detector.init_yolo_dataset(
        out_dir=args.out,
        snaps_dir=args.snaps,
        val_ratio=args.val_ratio,
        max_images=args.max_images,
        mask_uid=not args.no_mask_uid,
    )
    _out(res)


def cmd_yolo_prelabel(args: argparse.Namespace) -> None:
    from azp import detector

    res = detector.prelabel_yolo_dataset(
        dataset_dir=args.dataset,
        min_score=args.min_score,
    )
    _out(res)


def register_parsers(sub: argparse._SubParsersAction) -> None:
    s = sub.add_parser("find", help="Find text on screen via RapidOCR and return 1920x1080 boxes/centers")
    s.add_argument("text", help="Substring (or exact text with --exact) to search for")
    s.add_argument("--frame", default=None, help="Optional offline screenshot path")
    s.add_argument("--roi", nargs=4, type=int, default=None, metavar=("X1", "Y1", "X2", "Y2"))
    s.add_argument("--min-score", type=float, default=0.48)
    s.add_argument("--exact", action="store_true")
    s.set_defaults(func=cmd_find)

    s = sub.add_parser("click-text", help="Find text via RapidOCR and click its center")
    s.add_argument("text", help="Substring (or exact text with --exact) to click")
    s.add_argument("--frame", default=None, help="Optional offline screenshot path")
    s.add_argument("--roi", nargs=4, type=int, default=None, metavar=("X1", "Y1", "X2", "Y2"))
    s.add_argument("--min-score", type=float, default=0.48)
    s.add_argument("--exact", action="store_true")
    s.add_argument("--index", type=int, default=0, help="Match index to click (default 0)")
    s.add_argument("--button", default="left", choices=["left", "right", "middle"])
    s.add_argument("--clicks", type=int, default=1)
    s.add_argument("--hold", type=float, default=0.05)
    s.set_defaults(func=cmd_click_text)

    s = sub.add_parser("mask-uid", help="Mask bottom-left UID region on screenshots with opaque solid box before git commit")
    s.add_argument("paths", nargs="+", help="One or more PNG/JPG screenshot paths")
    s.add_argument("--out", default=None, help="Optional output path (only valid for single input)")
    s.add_argument("--color", nargs=3, type=int, default=[18, 22, 26], metavar=("R", "G", "B"))
    s.set_defaults(func=cmd_mask_uid)

    s = sub.add_parser("ocr", help="Run RapidOCR (ONNX) on live game window or offline screenshot ROI")
    s.add_argument("--frame", default=None, help="Optional offline screenshot path (captures live window if omitted)")
    s.add_argument("--roi", nargs=4, type=int, default=None, metavar=("X1", "Y1", "X2", "Y2"))
    s.add_argument("--min-score", type=float, default=0.48)
    s.set_defaults(func=cmd_ocr)

    s = sub.add_parser("read-f", help="Read active [F] interaction prompt text and classify category via RapidOCR")
    s.add_argument("--frame", default=None)
    s.set_defaults(func=cmd_read_f)

    s = sub.add_parser("hud-markers", help="Detect 3D floating distance icons (chest/challenge/wumi/egg) via templates + OCR")
    s.add_argument("--frame", default=None)
    s.add_argument("--kinds", nargs="+", choices=["chest", "challenge", "wumi", "egg"])
    s.add_argument("--threshold", type=float, default=0.74)
    s.add_argument("--no-ocr", action="store_true")
    s.set_defaults(func=cmd_hud_markers)

    s = sub.add_parser("map-pois", help="Extract world-map POIs (Star Veins, locked facilities, shops, bosses) for navmesh")
    s.add_argument("--frame", default=None)
    s.add_argument("--ocr", action="store_true", help="Also OCR World Boss labels below red markers")
    s.set_defaults(func=cmd_map_pois)

    s = sub.add_parser("check-anomaly", help="Detect screen anomalies (revive, tutorial, confirm modal + materials, build panel, tip)")
    s.add_argument("--frame", default=None)
    s.add_argument("--no-ocr", action="store_true")
    s.set_defaults(func=cmd_check_anomaly)

    s = sub.add_parser("recover", help="Automatically recover from revive/tutorial/modal/tip screens back to open-world HUD")
    s.add_argument("--auto-confirm", action="store_true", help="Confirm repair/build dialogs when materials are sufficient")
    s.add_argument("--dry-run", action="store_true")
    s.add_argument("--frame", default=None)
    s.set_defaults(func=cmd_recover)

    s = sub.add_parser("yolo-detect", help="Run optional ONNX YOLO 3D detector (or hybrid CV/template fallback)")
    s.add_argument("--frame", default=None)
    s.add_argument("--model", default=DEFAULT_MODEL_PATH)
    s.add_argument("--classes", nargs="+", choices=list(DEFAULT_YOLO_CLASSES))
    s.add_argument("--conf", type=float, default=0.35)
    s.add_argument("--ocr", action="store_true")
    s.set_defaults(func=cmd_yolo_detect)

    s = sub.add_parser("yolo-bench", help="Benchmark ONNX YOLO (or hybrid fallback) inference latency and FPS")
    s.add_argument("--frame", default=None)
    s.add_argument("--model", default=DEFAULT_MODEL_PATH)
    s.add_argument("--conf", type=float, default=0.35)
    s.add_argument("--runs", type=int, default=10)
    s.set_defaults(func=cmd_yolo_bench)

    s = sub.add_parser("yolo-init-dataset", help="Bootstrap UID-masked Ultralytics YOLO dataset from snaps/")
    s.add_argument("--out", default=DEFAULT_DATASET_DIR)
    s.add_argument("--snaps", default=DEFAULT_SNAPS_DIR)
    s.add_argument("--val-ratio", type=float, default=0.15)
    s.add_argument("--max-images", type=int, default=120)
    s.add_argument("--no-mask-uid", action="store_true")
    s.set_defaults(func=cmd_yolo_init_dataset)

    s = sub.add_parser("yolo-prelabel", help="Auto-generate initial YOLO .txt labels via templates + CV")
    s.add_argument("--dataset", default=DEFAULT_DATASET_DIR)
    s.add_argument("--min-score", type=float, default=0.76)
    s.set_defaults(func=cmd_yolo_prelabel)
