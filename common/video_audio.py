"""Optional BVR audio decomposition and transcription for local videos.

The BVR package is imported only when analysis is requested. All generated
audio, track files and timelines stay inside a temporary workspace and are
removed before this module returns or raises.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, is_dataclass
from enum import Enum
import importlib.util
import math
from pathlib import Path
import tempfile
from types import SimpleNamespace
from typing import Any


class AudioAnalysisError(RuntimeError):
    """Raised when BVR is installed but audio analysis cannot complete."""


class AudioAnalysisUnavailable(AudioAnalysisError):
    """Raised when the optional BVR Python package cannot be imported."""


def bvr_available() -> bool:
    """Return whether BVR can be discovered without importing its runtime."""
    try:
        return importlib.util.find_spec("bvr") is not None
    except (ImportError, ValueError):
        return False


def _load_bvr():
    try:
        from bvr import Decomposer, DecompositionConfig
        from bvr.asr import Transcriber
    except Exception as exc:
        raise AudioAnalysisUnavailable(
            "未安装或无法加载 bvr Python 包；请先安装完整 visual/hearing 依赖"
        ) from exc
    return SimpleNamespace(
        Decomposer=Decomposer,
        DecompositionConfig=DecompositionConfig,
        Transcriber=Transcriber,
    )


def _bvr_settings():
    from config import BVR_GALLERY_PATH, BVR_MODELS_DIR, BVR_NUM_THREADS

    models_dir = str(BVR_MODELS_DIR).strip() if BVR_MODELS_DIR else None
    gallery_path = (
        Path(BVR_GALLERY_PATH).expanduser() if BVR_GALLERY_PATH else None
    )
    try:
        num_threads = int(BVR_NUM_THREADS)
    except (TypeError, ValueError) as exc:
        raise AudioAnalysisError("BVR_NUM_THREADS 必须是正整数") from exc
    if isinstance(BVR_NUM_THREADS, bool) or num_threads < 1:
        raise AudioAnalysisError("BVR_NUM_THREADS 必须是正整数")
    return models_dir, gallery_path, num_threads


def _probe_audio_stream(path: Path) -> bool | None:
    """Return False only when the local container opens and has no audio stream."""
    try:
        import av

        from common.video_file import container_format

        with path.open("rb") as source:
            format_name = container_format(source.read(512))
        with av.open(
            str(path),
            format=format_name,
            options={
                "protocol_whitelist": "file",
                "enable_drefs": "0",
                "use_absolute_path": "0",
            },
        ) as container:
            return bool(list(container.streams.audio))
    except Exception:
        return None


def _is_missing_audio_error(exc: Exception) -> bool:
    if type(exc).__name__ != "AudioLoadError":
        return False
    message = str(exc)
    return any(
        phrase in message
        for phrase in ("媒体不包含音频流", "媒体音轨为空", "不包含音频流")
    )


def skipped_audio_result(status: str, message: str) -> dict[str, Any]:
    """Build the explicit result used when audio was not decoded or analyzed."""
    return {
        "audio_observed": False,
        "status": status,
        "duration_ms": 0,
        "tracks": [],
        "utterances": [],
        "warnings": [message],
        "metadata": {},
    }


def _jsonable(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    if is_dataclass(value) and not isinstance(value, type):
        return _jsonable(asdict(value))
    if hasattr(value, "to_dict") and callable(value.to_dict):
        return _jsonable(value.to_dict())
    return value


def _finite_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _milliseconds(value: Any, *, default: int = 0) -> int:
    if isinstance(value, bool) or value is None:
        return default
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(number) or number < 0:
        return default
    return round(number)


def _scrub_text(value: Any, roots: tuple[str, ...]) -> str:
    text = str(value)
    for root in roots:
        if root:
            text = text.replace(root, "<temporary>")
    return text


_PATH_KEYS = {
    "file",
    "files",
    "master_file",
    "output_dir",
    "project_dir",
    "project_path",
    "source_path",
    "tracks_dir",
}


def _path_key(key: str) -> bool:
    lowered = key.lower()
    return lowered in _PATH_KEYS or lowered.endswith(("_dir", "_path"))


def _sanitize_value(value: Any, roots: tuple[str, ...]) -> Any:
    value = _jsonable(value)
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, str):
        return _scrub_text(value, roots)
    if isinstance(value, Mapping):
        return {
            _scrub_text(key, roots): _sanitize_value(item, roots)
            for key, item in value.items()
            if not _path_key(str(key))
        }
    if isinstance(value, (list, tuple, set)):
        return [_sanitize_value(item, roots) for item in value]
    return _scrub_text(value, roots)


def _normalize_tokens(value: Any, roots: tuple[str, ...]) -> list[dict[str, Any]]:
    if not isinstance(value, (list, tuple)):
        return []
    tokens = []
    for item in value:
        if not isinstance(item, Mapping):
            continue
        tokens.append(
            {
                "text": _scrub_text(item.get("text", ""), roots),
                "time_ms": _milliseconds(item.get("time_ms")),
            }
        )
    return tokens


def _normalize_clips(value: Any, roots: tuple[str, ...]) -> list[dict[str, Any]]:
    if not isinstance(value, (list, tuple)):
        return []
    clips = []
    for item in value:
        if not isinstance(item, Mapping):
            continue
        start = _milliseconds(item.get("start_ms"))
        end = _milliseconds(item.get("end_ms"))
        labels = item.get("labels", [])
        if not isinstance(labels, (list, tuple)):
            labels = [labels] if labels else []
        clip = {
            "start_ms": start,
            "end_ms": end,
            "labels": [_scrub_text(label, roots) for label in labels],
            "confidence": _finite_float(item.get("confidence")),
        }
        if item.get("note"):
            clip["note"] = _scrub_text(item["note"], roots)
        clips.append(clip)
    return clips


def _normalize_utterance(
    item: Any,
    *,
    default_track_id: str,
    default_speaker_id: Any,
    roots: tuple[str, ...],
) -> dict[str, Any]:
    if not isinstance(item, Mapping):
        raise AudioAnalysisError("BVR 返回了无效的转写语句")
    tokens = _normalize_tokens(item.get("tokens"), roots)
    language = item.get("language")
    return {
        "track_id": _scrub_text(item.get("track_id") or default_track_id, roots),
        "speaker_id": (
            _scrub_text(item["speaker_id"], roots)
            if item.get("speaker_id") is not None
            else default_speaker_id
        ),
        "start_ms": _milliseconds(item.get("start_ms")),
        "end_ms": _milliseconds(item.get("end_ms")),
        "text": _scrub_text(item.get("text", ""), roots),
        "language": None if language is None else _scrub_text(language, roots),
        "tokens": tokens,
    }


def _utterance_key(item: Mapping[str, Any]):
    return (
        item["start_ms"],
        item["end_ms"],
        item["track_id"],
        item["text"],
    )


def _project_mapping(payload: Any) -> Mapping[str, Any]:
    payload = _jsonable(payload)
    if not isinstance(payload, Mapping):
        raise AudioAnalysisError("BVR 转写结果不是 JSON 对象")
    return payload


def _summarize_timeline(
    payload: Any,
    *,
    temporary_roots: tuple[str, ...],
) -> dict[str, Any]:
    project = _project_mapping(payload)
    raw_tracks = project.get("tracks", [])
    if not isinstance(raw_tracks, (list, tuple)):
        raise AudioAnalysisError("BVR 转写结果缺少 tracks 列表")

    tracks = []
    utterances = []
    inferred_duration = 0
    for raw_track in raw_tracks:
        if not isinstance(raw_track, Mapping):
            raise AudioAnalysisError("BVR 返回了无效的轨道记录")
        track_id = _scrub_text(
            raw_track.get("track_id") or f"track-{len(tracks) + 1}",
            temporary_roots,
        )
        speaker_id = raw_track.get("speaker_id")
        speaker_id = (
            _scrub_text(speaker_id, temporary_roots)
            if speaker_id is not None
            else None
        )
        display_name = raw_track.get("display_name")
        display_name = (
            _scrub_text(display_name, temporary_roots)
            if display_name is not None
            else None
        )
        track_utterances = [
            _normalize_utterance(
                item,
                default_track_id=track_id,
                default_speaker_id=speaker_id,
                roots=temporary_roots,
            )
            for item in (raw_track.get("utterances") or [])
        ]
        track_utterances.sort(key=_utterance_key)
        clips = _normalize_clips(raw_track.get("clips"), temporary_roots)
        track_duration = _milliseconds(raw_track.get("duration_ms"))
        inferred_duration = max(
            inferred_duration,
            track_duration,
            *(clip["end_ms"] for clip in clips),
            *(item["end_ms"] for item in track_utterances),
        )
        kind = _jsonable(raw_track.get("kind", "unknown"))
        label = raw_track.get("label")
        tracks.append(
            {
                "track_id": track_id,
                "kind": _scrub_text(kind, temporary_roots),
                "label": (
                    _scrub_text(label, temporary_roots)
                    if label is not None
                    else track_id
                ),
                "speaker_id": speaker_id,
                "display_name": display_name,
                "confidence": _finite_float(raw_track.get("confidence")),
                "identity_score": _finite_float(raw_track.get("identity_score")),
                "sample_rate": _milliseconds(raw_track.get("sample_rate")),
                "channels": _milliseconds(raw_track.get("channels"), default=1),
                "duration_ms": track_duration,
                "rms_dbfs": _finite_float(raw_track.get("rms_dbfs")),
                "peak_dbfs": _finite_float(raw_track.get("peak_dbfs")),
                "render_mode": _scrub_text(raw_track.get("render_mode", ""), temporary_roots),
                "clips": clips,
                "utterances": track_utterances,
                "utterance_count": len(track_utterances),
                "models": _sanitize_value(raw_track.get("models", []), temporary_roots),
                "notes": _sanitize_value(raw_track.get("notes", []), temporary_roots),
            }
        )
        utterances.extend(track_utterances)

    utterances.sort(key=_utterance_key)
    duration_ms = _milliseconds(project.get("duration_ms"))
    if duration_ms == 0:
        duration_ms = inferred_duration
    warnings = _sanitize_value(project.get("warnings", []), temporary_roots)
    if not isinstance(warnings, list):
        warnings = [warnings] if warnings else []
    warnings = [str(item) for item in warnings]
    if not utterances:
        no_speech = "音频已分析，但未检测到可识别的语音内容"
        if no_speech not in warnings:
            warnings.append(no_speech)

    raw_metadata = project.get("metadata")
    metadata = (
        _sanitize_value(raw_metadata, temporary_roots)
        if isinstance(raw_metadata, Mapping)
        else {}
    )
    for key, value in {
        "schema_version": project.get("schema_version"),
        "sample_rate": project.get("sample_rate"),
        "channels": project.get("channels"),
        "models": project.get("models", []),
        "processing_seconds": project.get("processing_seconds"),
    }.items():
        if value is not None and key not in metadata:
            metadata[key] = _sanitize_value(value, temporary_roots)

    return {
        "audio_observed": True,
        "status": "analyzed" if utterances else "no_speech",
        "duration_ms": duration_ms,
        "tracks": tracks,
        "utterances": utterances,
        "warnings": warnings,
        "metadata": metadata,
    }


def analyze_video_audio(video_path: str | Path) -> dict[str, Any]:
    """Analyze the audio embedded in one local video with BVR and discard artifacts."""
    path = Path(video_path).expanduser().resolve()
    if not path.is_file():
        raise AudioAnalysisError(f"待分析视频不存在：{path.name}")
    if _probe_audio_stream(path) is False:
        return skipped_audio_result("no_audio", "视频不包含可分析音轨")

    bvr = _load_bvr()
    models_dir, gallery_path, num_threads = _bvr_settings()
    try:
        with tempfile.TemporaryDirectory(prefix="bines-video-audio-") as temp:
            workspace = Path(temp)
            roots = tuple(dict.fromkeys((str(workspace), str(workspace.resolve()))))
            config = bvr.DecompositionConfig(
                num_threads=num_threads,
                auto_download=False,
                enable_blind_speaker_separation=False,
                enable_music_separation=False,
                enable_event_tracks=False,
                overwrite=True,
            )
            decomposer = bvr.Decomposer(
                config,
                models_dir=models_dir,
                gallery_path=gallery_path,
            )
            decomposer.decompose(str(path), workspace)
            transcriber = bvr.Transcriber(
                models_dir=models_dir,
                auto_download=False,
                num_threads=num_threads,
            )
            payload = transcriber.transcribe_project(workspace)
            return _summarize_timeline(payload, temporary_roots=roots)
    except AudioAnalysisError:
        raise
    except Exception as exc:
        if _is_missing_audio_error(exc):
            return skipped_audio_result("no_audio", "视频不包含可分析音轨")
        raise AudioAnalysisError(f"BVR 音频分析失败：{exc}") from exc
