"""In-process BVR streaming ASR and voiceprint gating for the Hearing service.

This module deliberately owns no microphone or ZMQ resources. Capture timing,
control events and publication stay in ``hearing/1.py`` so the state machine can
be exercised with fake streams and voices.
"""
from __future__ import annotations

from collections import deque
from contextlib import closing
from dataclasses import dataclass
import logging
import os
from pathlib import Path
import sqlite3
import threading

log = logging.getLogger("bines.hearing.bvr")

SAMPLE_RATE = 16000
PAYLOAD_TOPIC = b"asr"
DEFAULT_RING_CHUNKS = 320


class VoiceprintGateError(RuntimeError):
    """Raised when an existing gallery cannot be inspected safely."""


@dataclass(frozen=True)
class VoiceprintDecision:
    """One gate result, including the recognized speaker when available."""

    allowed: bool
    speaker_id: str | None = None
    reason: str = ""


def _optional_path(value: str | os.PathLike | None) -> Path | None:
    if value is None:
        return None
    text = os.fspath(value)
    if isinstance(text, bytes):
        text = os.fsdecode(text)
    text = text.strip()
    return Path(text).expanduser() if text else None


def gallery_has_profiles(gallery_path: str | os.PathLike | None) -> bool:
    """Return whether a BVR SQLite gallery already contains a profile.

    Missing, zero-byte and schema-less files are treated as an unused gallery.
    A non-empty file that cannot be read is an error rather than a silent
    downgrade, so an existing voiceprint policy never fails open.
    """
    path = _optional_path(gallery_path)
    if path is None or not path.exists():
        return False
    if not path.is_file():
        raise VoiceprintGateError(f"声纹库路径不是文件: {path}")
    if path.stat().st_size == 0:
        return False

    try:
        uri = path.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=1.0)) as connection:
            try:
                row = connection.execute(
                    "SELECT 1 FROM profiles LIMIT 1"
                ).fetchone()
            except sqlite3.OperationalError as exc:
                if "no such table" in str(exc).lower():
                    return False
                raise
    except sqlite3.Error as exc:
        raise VoiceprintGateError(f"无法读取声纹库 {path}: {exc}") from exc
    return row is not None


def build_voiceprint_engine(
    *,
    models_dir: str | os.PathLike | None = None,
    gallery_path: str | os.PathLike | None = None,
    auto_download: bool = False,
    num_threads: int = 2,
    enable_denoiser: bool = True,
    enable_semantic_filter: bool = True,
):
    """Construct BVR's voiceprint engine with the shared Hearing settings."""
    try:
        from bvr import EngineConfig, VoiceprintEngine
    except ImportError as exc:
        raise RuntimeError(
            "BVR Python 包未安装，无法使用流式转写或声纹功能"
        ) from exc

    config = EngineConfig(
        auto_download=auto_download,
        num_threads=num_threads,
        enable_denoiser=enable_denoiser,
        enable_semantic_filter=enable_semantic_filter,
    )
    return VoiceprintEngine(
        config,
        models_dir=_optional_path(models_dir),
        gallery_path=_optional_path(gallery_path),
    )


def _join_pcm(chunks: list):
    if not chunks:
        return b""
    if all(isinstance(chunk, (bytes, bytearray, memoryview)) for chunk in chunks):
        return b"".join(bytes(chunk) for chunk in chunks)
    if len(chunks) == 1:
        return chunks[0]

    try:
        import numpy as np
    except ModuleNotFoundError:
        np = None
    if np is not None and all(isinstance(chunk, np.ndarray) for chunk in chunks):
        return np.concatenate(chunks)
    if all(isinstance(chunk, (list, tuple)) for chunk in chunks):
        return [sample for chunk in chunks for sample in chunk]
    raise TypeError("PCM ring chunks must be bytes, arrays, or numeric sequences")


class PcmRing:
    """A bounded, thread-safe FIFO of microphone PCM chunks."""

    def __init__(self, max_chunks: int = DEFAULT_RING_CHUNKS):
        if isinstance(max_chunks, bool) or not isinstance(max_chunks, int) or max_chunks <= 0:
            raise ValueError("max_chunks 必须为正整数")
        self.max_chunks = max_chunks
        self._chunks = deque(maxlen=max_chunks)
        self._lock = threading.Lock()

    def append(self, chunk) -> None:
        with self._lock:
            self._chunks.append(chunk)

    def drain(self):
        with self._lock:
            chunks = list(self._chunks)
            self._chunks.clear()
        return _join_pcm(chunks)

    def clear(self) -> None:
        with self._lock:
            self._chunks.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._chunks)


def _snapshot_pcm(pcm):
    if isinstance(pcm, (bytes, bytearray, memoryview)):
        return bytes(pcm)
    copier = getattr(pcm, "copy", None)
    if callable(copier):
        return copier()
    if isinstance(pcm, list):
        return list(pcm)
    return pcm


def coerce_stream_pcm(pcm):
    """Convert captured PyAudio bytes to the int16 PCM accepted by BVR."""
    try:
        import numpy as np
    except ModuleNotFoundError:
        return bytes(pcm) if isinstance(pcm, memoryview) else pcm

    if isinstance(pcm, (bytes, bytearray, memoryview)):
        raw = bytes(pcm)
        if len(raw) % 2:
            raise ValueError("int16 PCM 字节长度必须为偶数")
        return np.frombuffer(raw, dtype="<i2").copy()

    samples = np.asarray(pcm)
    if samples.ndim != 1:
        raise ValueError("流式 PCM 必须是单声道一维数组")
    if samples.dtype == np.int16:
        return samples
    if np.issubdtype(samples.dtype, np.floating):
        return np.asarray(samples, dtype=np.float32)
    raise ValueError("流式 PCM 必须是 int16 或浮点采样")


def prepare_voiceprint_audio(pcm):
    """Normalize int16 PCM to float32 [-1, 1] for BVR's audio loader."""
    try:
        import numpy as np
    except ModuleNotFoundError:
        return bytes(pcm) if isinstance(pcm, memoryview) else pcm

    if isinstance(pcm, (bytes, bytearray, memoryview)):
        raw = bytes(pcm)
        if not raw or len(raw) % 2:
            raise ValueError("声纹音频必须是非空 int16 PCM")
        samples = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    else:
        samples = np.asarray(pcm)
        if samples.ndim != 1 or samples.size == 0:
            raise ValueError("声纹音频必须是单声道非空一维数组")
        if samples.dtype == np.int16:
            samples = samples.astype(np.float32) / 32768.0
        elif np.issubdtype(samples.dtype, np.floating):
            samples = np.asarray(samples, dtype=np.float32)
        else:
            raise ValueError("声纹音频必须是 int16 或浮点采样")
    if not np.isfinite(samples).all():
        raise ValueError("声纹音频含有无效采样")
    return samples


def _is_identified(status) -> bool:
    if getattr(status, "value", status) == "identified":
        return True
    try:
        from bvr import RecognitionStatus
    except ImportError:
        return False
    return status is RecognitionStatus.IDENTIFIED


def _result_reason(result, *, verified: bool | None = None) -> str:
    reason = getattr(result, "reason", None)
    if reason:
        return str(reason)
    status = getattr(result, "status", None)
    value = getattr(status, "value", status)
    if value is not None:
        return str(value)
    if verified is not None:
        return "verified" if verified else "not_verified"
    return "rejected"


class VoiceprintGate:
    """Lazily construct BVR voiceprints only for a populated gallery."""

    def __init__(
        self,
        gallery_path: str | os.PathLike | None = None,
        owner_id: str | None = None,
        *,
        models_dir: str | os.PathLike | None = None,
        auto_download: bool = False,
        num_threads: int = 2,
        enable_denoiser: bool = True,
        enable_semantic_filter: bool = True,
        engine_factory=None,
    ):
        self.gallery_path = _optional_path(gallery_path)
        self.owner_id = str(owner_id).strip() if owner_id is not None else None
        self.owner_id = self.owner_id or None
        self.models_dir = _optional_path(models_dir)
        self.auto_download = bool(auto_download)
        self.num_threads = int(num_threads)
        self.enable_denoiser = bool(enable_denoiser)
        self.enable_semantic_filter = bool(enable_semantic_filter)
        self._engine_factory = engine_factory
        self._engine = None
        self._initialized = False
        self._enabled = False
        self._error: str | None = None
        self.last_reason = ""
        self._lock = threading.RLock()

    @property
    def initialized(self) -> bool:
        with self._lock:
            return self._initialized

    @property
    def enabled(self) -> bool:
        with self._lock:
            return self._enabled

    @property
    def error(self) -> str | None:
        with self._lock:
            return self._error

    def _create_engine(self):
        if self._engine_factory is not None:
            return self._engine_factory()
        return build_voiceprint_engine(
            models_dir=self.models_dir,
            gallery_path=self.gallery_path,
            auto_download=self.auto_download,
            num_threads=self.num_threads,
            enable_denoiser=self.enable_denoiser,
            enable_semantic_filter=self.enable_semantic_filter,
        )

    def _initialize(self) -> None:
        with self._lock:
            if self._initialized:
                return
            try:
                if not gallery_has_profiles(self.gallery_path):
                    self._enabled = False
                    self._initialized = True
                    log.info("[Hearing] 未发现声纹档案，声纹门控保持关闭")
                    return
                engine = self._create_engine()
                profiles = engine.gallery.list_profiles()
                if not profiles:
                    self._enabled = False
                    self._engine = None
                    self._initialized = True
                    log.info("[Hearing] 声纹库为空，声纹门控保持关闭")
                    return
                self._engine = engine
                self._enabled = True
                self._initialized = True
                mode = f"verify:{self.owner_id}" if self.owner_id else "identify"
                log.info(
                    "[Hearing] BVR 声纹门控已启用 (%s, %d 个档案)",
                    mode,
                    len(profiles),
                )
            except Exception as exc:
                self._engine = None
                self._enabled = False
                self._initialized = True
                self._error = f"声纹门控初始化失败: {exc}"
                self.last_reason = self._error
                log.error("[Hearing] %s", self._error)

    def evaluate(self, pcm) -> VoiceprintDecision:
        self._initialize()
        with self._lock:
            error = self._error
            enabled = self._enabled
            engine = self._engine
        if error:
            self.last_reason = error
            return VoiceprintDecision(False, None, error)
        if not enabled or engine is None:
            return VoiceprintDecision(True, None, "disabled")

        try:
            samples = prepare_voiceprint_audio(pcm)
            source = (samples, SAMPLE_RATE)
            if self.owner_id:
                result = engine.verify(self.owner_id, source)
                allowed = bool(getattr(result, "verified", False))
                speaker_id = self.owner_id if allowed else None
                reason = _result_reason(result, verified=allowed)
            else:
                result = engine.identify(source)
                allowed = _is_identified(getattr(result, "status", None))
                speaker_id = getattr(result, "speaker_id", None) if allowed else None
                reason = _result_reason(result)
        except Exception as exc:
            message = f"声纹门控错误: {exc}"
            self.last_reason = message
            log.exception("[Hearing] 声纹门控错误，拒绝本次语音")
            return VoiceprintDecision(False, None, message)

        if not allowed:
            self.last_reason = reason
            log.warning("[Hearing] 声纹门控拒绝本次语音: %s", reason)
        else:
            self.last_reason = ""
        return VoiceprintDecision(allowed, speaker_id, reason)

    def allows(self, pcm) -> bool:
        return self.evaluate(pcm).allowed


def caption_payload(caption, *, speaker_id: str | None = None) -> dict | None:
    """Build the legacy ZMQ ``asr`` payload from one BVR Utterance."""
    def field(name, default=None):
        if isinstance(caption, dict):
            return caption.get(name, default)
        return getattr(caption, name, default)

    text = str(field("text", "") or "").strip()
    if not text:
        return None

    payload = {"user_input": text, "sender": "ASR"}
    chosen_speaker = speaker_id if speaker_id is not None else field("speaker_id")
    if chosen_speaker is not None and str(chosen_speaker).strip():
        payload["speaker_id"] = str(chosen_speaker)
    language = field("language")
    if language is not None and str(language).strip():
        payload["language"] = str(language)
    for name in ("start_ms", "end_ms"):
        value = field(name)
        if value is not None:
            payload[name] = int(value)
    return payload


class BvrHearingSession:
    """Thread-safe stream lifecycle around one active BVR transcription stream."""

    def __init__(
        self,
        *,
        transcriber=None,
        stream_factory=None,
        voiceprint_gate=None,
        ring: PcmRing | None = None,
        track_id: str = "mic",
        start: bool = True,
    ):
        if (transcriber is None) == (stream_factory is None):
            raise ValueError("必须且只能提供 transcriber 或 stream_factory")
        self._transcriber = transcriber
        self._stream_factory = stream_factory
        self._gate = voiceprint_gate
        self._ring = ring if ring is not None else PcmRing()
        self.track_id = track_id
        self._lock = threading.RLock()
        self._stream = None
        self._paused = True
        self._generation = 0
        if start:
            self.resume()

    @property
    def generation(self) -> int:
        with self._lock:
            return self._generation

    @property
    def paused(self) -> bool:
        with self._lock:
            return self._paused

    @property
    def has_stream(self) -> bool:
        with self._lock:
            return self._stream is not None

    def _open_stream(self):
        if self._stream_factory is not None:
            return self._stream_factory()
        return self._transcriber.open_stream(track_id=self.track_id, offset_ms=0)

    def pause(self) -> bool:
        with self._lock:
            changed = not self._paused or self._stream is not None
            self._pause_locked()
            return changed

    def resume(self) -> bool:
        with self._lock:
            self._generation += 1
            self._paused = True
            self._stream = None
            self._ring.clear()
            try:
                stream = self._open_stream()
            except Exception:
                self._paused = True
                self._stream = None
                raise
            self._stream = stream
            self._paused = False
            return True

    def handle_control(self, message) -> bool:
        """Apply the existing ``{"cough": "start" | "end"}`` protocol."""
        cough = message.get("cough") if isinstance(message, dict) else None
        if cough == "start":
            return self.pause()
        if cough == "end":
            return self.resume()
        return False

    def _pause_locked(self) -> None:
        self._generation += 1
        self._paused = True
        self._stream = None
        self._ring.clear()

    def _is_current_locked(self, stream, generation: int) -> bool:
        return (
            not self._paused
            and self._stream is stream
            and self._generation == generation
        )

    def _gate_decision(self, audio) -> VoiceprintDecision:
        if self._gate is None:
            return VoiceprintDecision(True, None, "disabled")
        try:
            if hasattr(self._gate, "evaluate"):
                result = self._gate.evaluate(audio)
            else:
                result = self._gate.allows(audio)
        except Exception as exc:
            log.exception("[Hearing] 声纹门控异常，拒绝本次语音")
            return VoiceprintDecision(False, None, f"声纹门控异常: {exc}")

        if isinstance(result, VoiceprintDecision):
            return result
        if isinstance(result, dict):
            return VoiceprintDecision(
                bool(result.get("allowed")),
                result.get("speaker_id"),
                str(result.get("reason", "")),
            )
        return VoiceprintDecision(bool(result), None, "" if result else "rejected")

    def _process_captions(
        self,
        captions,
        stream,
        stream_generation: int,
        *,
        end_stream: bool = False,
    ) -> dict | None:
        captions = tuple(captions or ())
        if captions:
            with self._lock:
                if not self._is_current_locked(stream, stream_generation):
                    return None
                audio = self._ring.drain()

            for caption in captions:
                if caption_payload(caption) is None:
                    continue
                with self._lock:
                    if not self._is_current_locked(stream, stream_generation):
                        return None
                decision = self._gate_decision(audio)
                if not decision.allowed:
                    log.info(
                        "[Hearing] 声纹门控未通过，丢弃字幕: %s",
                        decision.reason or "rejected",
                    )
                    continue
                payload = caption_payload(caption, speaker_id=decision.speaker_id)
                if payload is None:
                    continue
                with self._lock:
                    if not self._is_current_locked(stream, stream_generation):
                        return None
                    self._pause_locked()
                return payload

        if end_stream:
            with self._lock:
                if self._is_current_locked(stream, stream_generation):
                    self._pause_locked()
        return None

    def accept_pcm(self, pcm, *, generation: int | None = None) -> dict | None:
        """Feed one PCM chunk and return at most one approved final caption."""
        with self._lock:
            if self._paused or self._stream is None:
                return None
            if generation is not None and generation != self._generation:
                return None

        stream_pcm = coerce_stream_pcm(pcm)
        stored_pcm = _snapshot_pcm(pcm)
        with self._lock:
            if self._paused or self._stream is None:
                return None
            if generation is not None and generation != self._generation:
                return None
            stream = self._stream
            current = self._generation
            self._ring.append(stored_pcm)

        try:
            captions = stream.accept(stream_pcm)
        except Exception:
            with self._lock:
                if not self._is_current_locked(stream, current):
                    return None
                log.exception("[Hearing] BVR 流式识别失败，重建转写流")
                self._pause_locked()
                try:
                    replacement = self._open_stream()
                except Exception:
                    log.exception("[Hearing] 重建 BVR 转写流失败，保持暂停")
                    return None
                self._stream = replacement
                self._paused = False
            return None
        return self._process_captions(captions, stream, current)

    def flush(self) -> dict | None:
        """Flush the active stream at end-of-recording and process its last caption."""
        with self._lock:
            if self._paused or self._stream is None:
                return None
            stream = self._stream
            current = self._generation
        try:
            captions = stream.flush()
        except Exception:
            with self._lock:
                current_stream = self._is_current_locked(stream, current)
                if current_stream:
                    self._pause_locked()
            if current_stream:
                log.exception("[Hearing] BVR 转写流冲刷失败")
            return None
        return self._process_captions(captions, stream, current, end_stream=True)

    def close(self) -> None:
        """Stop accepting audio and flush the active stream for resource cleanup."""
        with self._lock:
            stream = self._stream
            self._stream = None
            self._paused = True
            self._generation += 1
            self._ring.clear()
        if stream is not None:
            try:
                stream.flush()
            except Exception:
                log.exception("[Hearing] 关闭 BVR 转写流失败")
