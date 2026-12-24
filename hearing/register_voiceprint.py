"""Register one speaker voiceprint in BVR's SQLite gallery from audio files."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path


ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from common.bvr_hearing import build_voiceprint_engine


def _config_defaults():
    from config import (
        BVR_AUTO_DOWNLOAD,
        BVR_ENABLE_DENOISER,
        BVR_ENABLE_SEMANTIC_FILTER,
        BVR_GALLERY_PATH,
        BVR_MODELS_DIR,
        BVR_NUM_THREADS,
    )

    return {
        "models_dir": BVR_MODELS_DIR or None,
        "gallery_path": BVR_GALLERY_PATH,
        "auto_download": BVR_AUTO_DOWNLOAD,
        "num_threads": BVR_NUM_THREADS,
        "enable_denoiser": BVR_ENABLE_DENOISER,
        "enable_semantic_filter": BVR_ENABLE_SEMANTIC_FILTER,
    }


def build_parser(defaults=None):
    defaults = defaults or _config_defaults()
    parser = argparse.ArgumentParser(
        description="用一段或多段清晰录音注册 BVR 声纹档案",
    )
    parser.add_argument(
        "speaker_id",
        help="声纹档案 ID（1–64 位字母、数字、点、下划线或连字符）",
    )
    parser.add_argument(
        "audio",
        nargs="+",
        type=Path,
        help="一个或多个音频文件；多给几段清晰样本效果更好",
    )
    parser.add_argument(
        "-n",
        "--name",
        "--display-name",
        dest="display_name",
        help="可选的显示名称",
    )
    parser.add_argument(
        "--replace",
        action="store_true",
        help="覆盖已有声纹档案",
    )
    parser.add_argument(
        "--models-dir",
        type=Path,
        default=defaults["models_dir"],
        help="BVR 模型目录；默认读取 BVR_MODELS_DIR",
    )
    parser.add_argument(
        "--gallery",
        type=Path,
        default=defaults["gallery_path"],
        help="BVR SQLite 声纹库路径；默认为 BVR_GALLERY_PATH",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="禁止补下载缺失模型（等价于临时设置 BVR_AUTO_DOWNLOAD=false）",
    )
    return parser


def run_cli(argv=None, *, engine_factory=None):
    defaults = _config_defaults()
    parser = build_parser(defaults)
    args = parser.parse_args(argv)
    auto_download = False if args.offline else bool(defaults["auto_download"])

    try:
        if engine_factory is not None:
            engine = engine_factory()
        else:
            engine = build_voiceprint_engine(
                models_dir=args.models_dir,
                gallery_path=args.gallery,
                auto_download=auto_download,
                num_threads=defaults["num_threads"],
                enable_denoiser=defaults["enable_denoiser"],
                enable_semantic_filter=defaults["enable_semantic_filter"],
            )
        result = engine.enroll(
            args.speaker_id,
            args.audio,
            replace=args.replace,
            display_name=args.display_name,
        )
    except Exception as exc:
        print(f"[Hearing] 声纹注册失败: {exc}", file=sys.stderr, flush=True)
        return 1

    profile_id = getattr(result, "profile_id", args.speaker_id)
    display_name = getattr(result, "display_name", args.display_name)
    accepted_seconds = getattr(result, "accepted_seconds", None)
    sample_count = getattr(result, "sample_count", None)
    quality_score = getattr(result, "quality_score", None)
    consistency = getattr(result, "consistency", None)
    replaced = getattr(result, "replaced", False)
    warnings = getattr(result, "warnings", ()) or ()
    gallery_path = getattr(engine, "gallery_path", args.gallery)

    print("声纹注册成功", flush=True)
    print(f"  说话人 ID: {profile_id}")
    if display_name:
        print(f"  显示名称: {display_name}")
    if accepted_seconds is not None:
        print(f"  有效人声: {float(accepted_seconds):.2f} 秒")
    if sample_count is not None:
        print(f"  样本数量: {sample_count}")
    if quality_score is not None:
        print(f"  质量分: {float(quality_score):.3f}")
    if consistency is not None:
        print(f"  一致性: {float(consistency):.3f}")
    print(f"  是否替换已有档案: {'是' if replaced else '否'}")
    print(f"  声纹库: {gallery_path}")
    for warning in warnings:
        print(f"  提示: {warning}")
    return 0


def main(argv=None, *, engine_factory=None):
    return run_cli(argv, engine_factory=engine_factory)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("\n已取消", file=sys.stderr, flush=True)
        raise SystemExit(130)
