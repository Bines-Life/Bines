"""Offline tests for Hearing's BVR session, voiceprint gate and enrollment CLI."""
from __future__ import annotations

import contextlib
import importlib.util
import io
from pathlib import Path
import sqlite3
import sys
import tempfile
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "thingking/src")]

from common.bvr_hearing import (  # noqa: E402
    BvrHearingSession,
    PcmRing,
    VoiceprintDecision,
    VoiceprintGate,
    build_voiceprint_engine,
    caption_payload,
    gallery_has_profiles,
)
from hearing import register_voiceprint as enrollment_cli  # noqa: E402


def utterance(text, *, speaker_id=None, language="zh", start_ms=100, end_ms=900):
    return SimpleNamespace(
        track_id="mic",
        speaker_id=speaker_id,
        start_ms=start_ms,
        end_ms=end_ms,
        text=text,
        language=language,
    )


class FakeStream:
    def __init__(self, outputs=(), flush_outputs=(), on_accept=None):
        self.outputs = list(outputs)
        self.flush_outputs = list(flush_outputs)
        self.on_accept = on_accept
        self.chunks = []
        self.flushes = 0

    def accept(self, chunk):
        self.chunks.append(chunk)
        if self.on_accept is not None:
            self.on_accept(chunk)
        return self.outputs.pop(0) if self.outputs else ()

    def flush(self):
        self.flushes += 1
        return self.flush_outputs.pop(0) if self.flush_outputs else ()


class FakeTranscriber:
    def __init__(self, *streams):
        self.streams = list(streams)
        self.calls = []

    def open_stream(self, **kwargs):
        self.calls.append(kwargs)
        return self.streams.pop(0)


class FakeStreamFactory:
    def __init__(self, *streams):
        self.streams = list(streams)
        self.created = []

    def __call__(self):
        stream = self.streams.pop(0) if self.streams else FakeStream()
        self.created.append(stream)
        return stream


class FakeGate:
    def __init__(self, outcomes=()):
        self.outcomes = list(outcomes)
        self.calls = []

    def evaluate(self, audio):
        self.calls.append(audio)
        outcome = self.outcomes.pop(0) if self.outcomes else True
        if isinstance(outcome, BaseException):
            raise outcome
        if isinstance(outcome, VoiceprintDecision):
            return outcome
        if isinstance(outcome, bool):
            return VoiceprintDecision(outcome)
        return outcome


class AllowsOnlyGate:
    def __init__(self, outcomes=()):
        self.outcomes = list(outcomes)
        self.calls = []

    def allows(self, audio):
        self.calls.append(audio)
        return self.outcomes.pop(0) if self.outcomes else True


@contextlib.contextmanager
def gallery_file(*, rows=1):
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "voices.sqlite3"
        with sqlite3.connect(path) as connection:
            connection.execute("CREATE TABLE profiles (id TEXT PRIMARY KEY)")
            connection.executemany(
                "INSERT INTO profiles(id) VALUES (?)",
                [(f"speaker-{index}",) for index in range(rows)],
            )
        yield path


def fake_engine(*, profiles=1, verify=None, identify=None):
    return SimpleNamespace(
        gallery=SimpleNamespace(list_profiles=lambda: [object()] * profiles),
        verify=verify if verify is not None else Mock(),
        identify=identify if identify is not None else Mock(),
        gallery_path="voices.sqlite3",
    )


def sample_size(audio):
    if isinstance(audio, (bytes, bytearray, memoryview)):
        return len(audio) // 2
    return getattr(audio, "size", len(audio))


class PcmRingTests(unittest.TestCase):
    def test_ring_is_bounded_drains_once_and_clears(self):
        ring = PcmRing(max_chunks=3)
        for chunk in (b"a", b"bb", b"ccc", b"dddd"):
            ring.append(chunk)
        self.assertEqual(len(ring), 3)
        self.assertEqual(ring.drain(), b"bbcccdddd")
        self.assertEqual(ring.drain(), b"")

        ring.append(b"old")
        ring.clear()
        self.assertEqual(len(ring), 0)
        self.assertEqual(ring.drain(), b"")

    def test_ring_requires_positive_capacity(self):
        for invalid in (0, -1, True, 1.5):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                PcmRing(invalid)


class BvrHearingSessionTests(unittest.TestCase):
    def test_final_caption_payload_pauses_and_discards_active_stream(self):
        stream = FakeStream(
            outputs=[(utterance(" 你好 ", speaker_id="owner", language="zh"),)]
        )
        transcriber = FakeTranscriber(stream)
        session = BvrHearingSession(transcriber=transcriber)

        self.assertEqual(
            transcriber.calls,
            [{"track_id": "mic", "offset_ms": 0}],
        )
        payload = session.accept_pcm(b"\x01\x00" * 1600)

        self.assertEqual(
            payload,
            {
                "user_input": "你好",
                "sender": "ASR",
                "speaker_id": "owner",
                "language": "zh",
                "start_ms": 100,
                "end_ms": 900,
            },
        )
        self.assertTrue(session.paused)
        self.assertFalse(session.has_stream)
        self.assertEqual(len(stream.chunks), 1)

        self.assertIsNone(session.accept_pcm(b"\x02\x00" * 1600))
        self.assertEqual(len(stream.chunks), 1)

    def test_control_pause_resume_opens_fresh_stream_without_replaying_audio(self):
        gate = FakeGate([True])
        first = FakeStream()
        second = FakeStream(outputs=[(utterance("new sentence"),)])
        factory = FakeStreamFactory(first, second)
        session = BvrHearingSession(
            stream_factory=factory,
            voiceprint_gate=gate,
            start=True,
        )

        self.assertIsNone(session.accept_pcm(b"old!"))
        self.assertTrue(session.handle_control({"cough": "start"}))
        self.assertTrue(session.paused)
        self.assertFalse(session.has_stream)
        self.assertEqual(first.flushes, 0)

        self.assertTrue(session.handle_control({"cough": "end"}))
        self.assertFalse(session.paused)
        self.assertEqual(len(factory.created), 2)
        self.assertIs(session._stream, second)
        self.assertEqual(len(second.chunks), 0)

        payload = session.accept_pcm(b"new!")
        self.assertIsNotNone(payload)
        self.assertEqual(len(first.chunks), 1)
        self.assertEqual(len(second.chunks), 1)
        self.assertEqual(gate.calls, [b"new!"])

    def test_stale_capture_generation_is_rejected_after_resume(self):
        first = FakeStream()
        second = FakeStream()
        factory = FakeStreamFactory(first, second)
        session = BvrHearingSession(stream_factory=factory, start=True)
        stale_generation = session.generation

        session.pause()
        session.resume()
        self.assertIsNone(
            session.accept_pcm(b"pre!", generation=stale_generation)
        )
        self.assertEqual(len(second.chunks), 0)

    def test_caption_finishing_during_concurrent_pause_is_discarded(self):
        gate = FakeGate([True])
        sessions = []
        stream = FakeStream(
            outputs=[(utterance("stale"),)],
            on_accept=lambda _chunk: sessions[0].pause(),
        )
        session = BvrHearingSession(
            stream_factory=lambda: stream,
            voiceprint_gate=gate,
            start=False,
        )
        sessions.append(session)
        session.resume()

        self.assertIsNone(session.accept_pcm(b"au"))
        self.assertTrue(session.paused)
        self.assertEqual(gate.calls, [])

    def test_multiple_captions_return_first_approved_and_discard_remaining(self):
        gate = FakeGate(
            [
                VoiceprintDecision(False, None, "unknown"),
                VoiceprintDecision(True, "alice", "matched"),
            ]
        )
        stream = FakeStream(
            outputs=[(utterance("first"), utterance("second"))]
        )
        session = BvrHearingSession(
            stream_factory=lambda: stream,
            voiceprint_gate=gate,
        )

        payload = session.accept_pcm(b"combined-audio")

        self.assertEqual(payload["user_input"], "second")
        self.assertEqual(payload["speaker_id"], "alice")
        self.assertEqual(gate.calls, [b"combined-audio", b"combined-audio"])
        self.assertTrue(session.paused)

    def test_first_approved_caption_skips_gate_for_remaining_captions(self):
        gate = FakeGate([True, True])
        stream = FakeStream(outputs=[(utterance("first"), utterance("second"))])
        session = BvrHearingSession(
            stream_factory=lambda: stream,
            voiceprint_gate=gate,
        )

        payload = session.accept_pcm(b"au")

        self.assertEqual(payload["user_input"], "first")
        self.assertEqual(len(gate.calls), 1)
        self.assertTrue(session.paused)

    def test_gate_exception_fails_closed_then_new_audio_can_retry(self):
        gate = FakeGate([RuntimeError("model failed"), True])
        first = FakeStream(outputs=[(utterance("blocked"),)])
        factory = FakeStreamFactory(first)
        session = BvrHearingSession(
            stream_factory=factory,
            voiceprint_gate=gate,
        )
        with self.assertLogs("bines.hearing.bvr", level="ERROR"):
            self.assertIsNone(session.accept_pcm(b"bad!"))
        self.assertFalse(session.paused)

        first.outputs.append((utterance("allowed"),))
        payload = session.accept_pcm(b"new!")
        self.assertEqual(payload["user_input"], "allowed")
        self.assertEqual(gate.calls, [b"bad!", b"new!"])

    def test_boolean_gate_adapter_and_flush_end_of_recording(self):
        gate = AllowsOnlyGate([True])
        stream = FakeStream(
            flush_outputs=[(utterance("tail"),)],
        )
        session = BvrHearingSession(
            stream_factory=lambda: stream,
            voiceprint_gate=gate,
        )

        self.assertIsNone(session.accept_pcm(b"tail"))
        payload = session.flush()

        self.assertEqual(payload["user_input"], "tail")
        self.assertEqual(stream.flushes, 1)
        self.assertEqual(gate.calls, [b"tail"])
        self.assertTrue(session.paused)

    def test_close_flushes_and_pause_only_discards(self):
        stream = FakeStream()
        session = BvrHearingSession(stream_factory=lambda: stream)
        session.close()

        self.assertEqual(stream.flushes, 1)
        self.assertTrue(session.paused)
        session.close()
        self.assertEqual(stream.flushes, 1)

    def test_stream_accept_error_rebuilds_only_the_current_stream(self):
        class BrokenStream(FakeStream):
            def accept(self, chunk):
                super().accept(chunk)
                raise RuntimeError("decoder died")

        broken = BrokenStream()
        healthy = FakeStream()
        factory = FakeStreamFactory(broken, healthy)
        session = BvrHearingSession(stream_factory=factory, start=True)

        with self.assertLogs("bines.hearing.bvr", level="ERROR"):
            self.assertIsNone(session.accept_pcm(b"au"))
        self.assertEqual(len(factory.created), 2)
        self.assertFalse(session.paused)
        self.assertIs(session._stream, healthy)

    def test_caption_payload_omits_missing_optional_fields(self):
        payload = caption_payload({"text": "hello", "speaker_id": "", "language": None})
        self.assertEqual(payload, {"user_input": "hello", "sender": "ASR"})
        self.assertIsNone(caption_payload({"text": "   "}))


class VoiceprintGateTests(unittest.TestCase):
    def test_missing_and_empty_galleries_allow_audio_without_engine(self):
        factory = Mock()
        with tempfile.TemporaryDirectory() as directory:
            missing = Path(directory) / "missing.sqlite3"
            zero_byte = Path(directory) / "empty.sqlite3"
            zero_byte.touch()
            candidates = [missing, zero_byte]
            with gallery_file(rows=0) as empty_schema:
                candidates.append(empty_schema)

            for path in candidates:
                with self.subTest(path=path):
                    gate = VoiceprintGate(path, engine_factory=factory)
                    self.assertTrue(gate.allows(b"\x01\x00" * 100))
                    self.assertFalse(gate.enabled)
                    self.assertTrue(gate.initialized)
        factory.assert_not_called()

    def test_empty_engine_profile_list_keeps_gate_disabled(self):
        factory = Mock(return_value=fake_engine(profiles=0))
        with gallery_file(rows=1) as path:
            gate = VoiceprintGate(path, engine_factory=factory)
            self.assertTrue(gate.allows(b"\x01\x00" * 100))
        factory.assert_called_once_with()
        self.assertFalse(gate.enabled)

    def test_owner_verification_accepts_and_decorates_payload(self):
        engine = fake_engine(
            verify=Mock(
                return_value=SimpleNamespace(verified=True, reason="match")
            )
        )
        with gallery_file() as path:
            gate = VoiceprintGate(
                path,
                "alice",
                models_dir="/models",
                auto_download=False,
                num_threads=3,
                enable_denoiser=False,
                enable_semantic_filter=True,
                engine_factory=lambda: engine,
            )
            decision = gate.evaluate(b"\x01\x00" * 500)

        self.assertTrue(decision.allowed)
        self.assertEqual(decision.speaker_id, "alice")
        engine.verify.assert_called_once()
        speaker, source = engine.verify.call_args.args
        self.assertEqual(speaker, "alice")
        self.assertEqual(source[1], 16000)
        self.assertEqual(sample_size(source[0]), 500)
        engine.identify.assert_not_called()

    def test_owner_verification_failure_rejects(self):
        engine = fake_engine(
            verify=Mock(
                return_value=SimpleNamespace(verified=False, reason="below_threshold")
            )
        )
        with gallery_file() as path:
            gate = VoiceprintGate(path, "alice", engine_factory=lambda: engine)
            with self.assertLogs("bines.hearing.bvr", level="WARNING"):
                decision = gate.evaluate(b"\x01\x00" * 500)

        self.assertFalse(decision.allowed)
        self.assertIsNone(decision.speaker_id)
        self.assertIn("below_threshold", decision.reason)
        self.assertIn("below_threshold", gate.last_reason)

    def test_open_set_identification_accepts_only_identified_status(self):
        identified = SimpleNamespace(value="identified")
        unknown = SimpleNamespace(value="unknown")
        engine = fake_engine(
            identify=Mock(
                side_effect=[
                    SimpleNamespace(status=identified, speaker_id="bob", reason="matched"),
                    SimpleNamespace(status=unknown, speaker_id=None, reason="below_threshold"),
                ]
            )
        )
        with gallery_file() as path:
            gate = VoiceprintGate(path, engine_factory=lambda: engine)
            accepted = gate.evaluate(b"\x01\x00" * 500)
            with self.assertLogs("bines.hearing.bvr", level="WARNING"):
                rejected = gate.evaluate(b"\x02\x00" * 500)

        self.assertTrue(accepted.allowed)
        self.assertEqual(accepted.speaker_id, "bob")
        self.assertFalse(rejected.allowed)
        self.assertIsNone(rejected.speaker_id)
        engine.verify.assert_not_called()

    def test_engine_and_gallery_errors_fail_closed(self):
        engine = fake_engine(identify=Mock(side_effect=RuntimeError("inference broke")))
        with gallery_file() as path:
            runtime_gate = VoiceprintGate(path, engine_factory=lambda: engine)
            with self.assertLogs("bines.hearing.bvr", level="ERROR"):
                self.assertFalse(runtime_gate.allows(b"\x01\x00" * 500))
            self.assertIn("声纹门控错误", runtime_gate.last_reason)

        with gallery_file() as path:
            init_gate = VoiceprintGate(
                path,
                engine_factory=Mock(side_effect=RuntimeError("models missing")),
            )
            with self.assertLogs("bines.hearing.bvr", level="ERROR"):
                self.assertFalse(init_gate.allows(b"\x01\x00" * 500))
            self.assertIn("初始化失败", init_gate.error)

    def test_corrupt_nonempty_gallery_fails_closed_without_engine(self):
        factory = Mock()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "voices.sqlite3"
            path.write_bytes(b"this is not a sqlite database")
            gate = VoiceprintGate(path, engine_factory=factory)
            with self.assertLogs("bines.hearing.bvr", level="ERROR"):
                self.assertFalse(gate.allows(b"\x01\x00" * 500))
        factory.assert_not_called()
        self.assertIn("初始化失败", gate.error)

    def test_build_engine_forwards_all_required_settings(self):
        captured = {}

        class FakeConfig:
            def __init__(self, **kwargs):
                self.kwargs = kwargs
                captured["config"] = kwargs

        class FakeEngine:
            def __init__(self, config, *, models_dir, gallery_path):
                captured.update(
                    config=config.kwargs,
                    models_dir=models_dir,
                    gallery_path=gallery_path,
                )

        fake_bvr = ModuleType("bvr")
        fake_bvr.EngineConfig = FakeConfig
        fake_bvr.VoiceprintEngine = FakeEngine
        with patch.dict(sys.modules, {"bvr": fake_bvr}):
            engine = build_voiceprint_engine(
                models_dir="",
                gallery_path="voices.sqlite3",
                auto_download=False,
                num_threads=4,
                enable_denoiser=False,
                enable_semantic_filter=True,
            )

        self.assertIsInstance(engine, FakeEngine)
        self.assertEqual(
            captured["config"],
            {
                "auto_download": False,
                "num_threads": 4,
                "enable_denoiser": False,
                "enable_semantic_filter": True,
            },
        )
        self.assertIsNone(captured["models_dir"])
        self.assertEqual(captured["gallery_path"], Path("voices.sqlite3"))

    def test_gallery_has_profiles_distinguishes_schema_and_rows(self):
        self.assertFalse(gallery_has_profiles(None))
        with gallery_file(rows=0) as path:
            self.assertFalse(gallery_has_profiles(path))
        with gallery_file(rows=1) as path:
            self.assertTrue(gallery_has_profiles(path))


class EnrollmentCliTests(unittest.TestCase):
    def test_cli_enrolls_all_audio_files_with_shared_config(self):
        engine_calls = {}
        enroll_calls = {}

        class Engine:
            gallery_path = "chosen-gallery.sqlite3"

            def enroll(self, speaker_id, sources, **kwargs):
                enroll_calls.update(
                    speaker_id=speaker_id,
                    sources=list(sources),
                    **kwargs,
                )
                return SimpleNamespace(
                    profile_id=speaker_id,
                    display_name=kwargs["display_name"],
                    accepted_seconds=6.5,
                    sample_count=2,
                    quality_score=0.9,
                    consistency=0.85,
                    replaced=kwargs["replace"],
                    warnings=("enroll_multiple_samples_for_better_robustness",),
                )

        stdout, stderr = io.StringIO(), io.StringIO()

        def build_engine(**kwargs):
            engine_calls.update(kwargs)
            return Engine()

        with patch.object(enrollment_cli, "build_voiceprint_engine", build_engine):
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = enrollment_cli.main(
                    [
                        "alice",
                        "one.wav",
                        "two.wav",
                        "--name",
                        "Alice",
                        "--replace",
                        "--models-dir",
                        "models",
                        "--gallery",
                        "chosen-gallery.sqlite3",
                        "--offline",
                    ]
                )

        self.assertEqual(code, 0, stderr.getvalue())
        self.assertEqual(enroll_calls["speaker_id"], "alice")
        self.assertEqual(
            enroll_calls["sources"],
            [Path("one.wav"), Path("two.wav")],
        )
        self.assertEqual(enroll_calls["display_name"], "Alice")
        self.assertTrue(enroll_calls["replace"])
        self.assertEqual(engine_calls["models_dir"], Path("models"))
        self.assertEqual(engine_calls["gallery_path"], Path("chosen-gallery.sqlite3"))
        self.assertFalse(engine_calls["auto_download"])
        self.assertIn("auto_download", engine_calls)
        self.assertIn("num_threads", engine_calls)
        self.assertIn("enable_denoiser", engine_calls)
        self.assertIn("enable_semantic_filter", engine_calls)
        self.assertIn("声纹注册成功", stdout.getvalue())
        self.assertIn("Alice", stdout.getvalue())
        self.assertIn("enroll_multiple_samples_for_better_robustness", stdout.getvalue())

    def test_cli_reports_enrollment_failure(self):
        class Engine:
            gallery_path = "voices.sqlite3"

            def enroll(self, *_args, **_kwargs):
                raise RuntimeError("profile already exists")

        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = enrollment_cli.main(
                ["alice", "sample.wav"],
                engine_factory=Engine,
            )

        self.assertEqual(code, 1)
        self.assertIn("profile already exists", stderr.getvalue())

    def test_cli_accepts_zero_argument_engine_factory(self):
        class Engine:
            gallery_path = "voices.sqlite3"

            def enroll(self, speaker_id, _sources, **_kwargs):
                return SimpleNamespace(profile_id=speaker_id)

        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = enrollment_cli.main(
                ["alice", "sample.wav"],
                engine_factory=lambda: Engine(),
            )

        self.assertEqual(code, 0, stderr.getvalue())
        self.assertIn("声纹注册成功", stdout.getvalue())


class ServiceEntryImportTests(unittest.TestCase):
    def test_hearing_entry_imports_without_bvr_or_pyaudio(self):
        spec = importlib.util.spec_from_file_location(
            "hearing_service_under_test",
            ROOT / "hearing" / "1.py",
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertTrue(callable(module.hearing_model))
        self.assertTrue(callable(module.main))


if __name__ == "__main__":
    unittest.main()
