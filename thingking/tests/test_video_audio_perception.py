"""Mocked BVR integration tests for video audio and merged perception timelines."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sys
import tempfile
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch

import helpers

from common import video_audio
import video_analysis_standalone as standalone


class AudioLoadError(Exception):
    pass


class ModelUnavailableError(Exception):
    pass


def timeline_payload(workspace: Path, *, utterances=None, warnings=None) -> dict:
    if utterances is None:
        utterances = [
            {
                "track_id": "speech.speaker_01",
                "speaker_id": "speaker_01",
                "start_ms": 3200,
                "end_ms": 4500,
                "text": "第二句",
                "language": "zh",
                "tokens": [{"text": "第", "time_ms": 3250}],
            },
            {
                "track_id": "speech.speaker_01",
                "speaker_id": "speaker_01",
                "start_ms": 1000,
                "end_ms": 2200,
                "text": "第一句",
                "language": "zh",
                "tokens": [{"text": "第", "time_ms": 1050}],
            },
        ]
    return {
        "schema_version": "bvr.timeline.v1",
        "created_at": "2026-12-24T00:00:00+00:00",
        "source_name": str(workspace / "temporary-source.mp4"),
        "duration_ms": 6000,
        "sample_rate": 16000,
        "channels": 1,
        "master_file": str(workspace / "master.wav"),
        "tracks": [
            {
                "track_id": "master",
                "kind": "master",
                "label": "Original decoded mix",
                "file": "master.wav",
                "duration_ms": 6000,
                "render_mode": "original_master",
                "clips": [
                    {
                        "start_ms": 0,
                        "end_ms": 6000,
                        "labels": ["master"],
                        "confidence": 1.0,
                    }
                ],
            },
            {
                "track_id": "speech.speaker_01",
                "kind": "speech",
                "label": "Speaker 01",
                "file": str(workspace / "tracks" / "speech.wav"),
                "speaker_id": "speaker_01",
                "display_name": "小明",
                "confidence": 0.92,
                "duration_ms": 6000,
                "render_mode": "separated_stem",
                "clips": [
                    {
                        "start_ms": 900,
                        "end_ms": 4600,
                        "labels": ["speech"],
                        "confidence": 0.81,
                    }
                ],
                "utterances": utterances,
                "models": ["sensevoice-small"],
                "notes": [f"source={workspace / 'tracks' / 'speech.wav'}"],
            },
        ],
        "warnings": warnings if warnings is not None else [f"workspace={workspace}"],
        "models": ["sensevoice-small"],
        "processing_seconds": 0.25,
        "metadata": {
            "asr": {"model": "sensevoice-small", "language": "zh"},
            "custom": True,
            "project_dir": str(workspace),
            "debug_path": str(workspace / "tracks" / "speech.wav"),
            "description": f"generated at {workspace}",
        },
    }


class FakeBvr:
    def __init__(
        self,
        *,
        payload_builder=None,
        decompose_error=None,
        init_error=None,
        transcribe_error=None,
    ):
        self.payload_builder = payload_builder or timeline_payload
        self.decompose_error = decompose_error
        self.init_error = init_error
        self.transcribe_error = transcribe_error
        self.calls = {}

    def modules(self):
        harness = self
        package = ModuleType("bvr")
        package.__path__ = []
        asr = ModuleType("bvr.asr")

        class DecompositionConfig:
            def __init__(self, **kwargs):
                harness.calls["config"] = kwargs

        class Decomposer:
            def __init__(self, config, *, models_dir=None, gallery_path=None):
                harness.calls["decomposer"] = {
                    "config": config,
                    "models_dir": models_dir,
                    "gallery_path": gallery_path,
                }
                if harness.init_error is not None:
                    raise harness.init_error

            def decompose(self, source, output_dir):
                workspace = Path(output_dir)
                harness.calls["decompose"] = {
                    "source": source,
                    "workspace": workspace,
                }
                (workspace / "tracks").mkdir(parents=True)
                (workspace / "master.wav").write_bytes(b"master")
                (workspace / "tracks" / "speech.wav").write_bytes(b"speech")
                payload = harness.payload_builder(workspace)
                (workspace / "timeline.json").write_text(
                    json.dumps(payload, ensure_ascii=False), encoding="utf-8"
                )
                if harness.decompose_error is not None:
                    raise harness.decompose_error
                return SimpleNamespace(to_dict=lambda: payload)

        class Transcriber:
            def __init__(self, **kwargs):
                harness.calls["transcriber"] = kwargs

            def transcribe_project(self, project_dir):
                workspace = Path(project_dir)
                harness.calls["transcribe_project"] = workspace
                if harness.transcribe_error is not None:
                    raise harness.transcribe_error
                return json.loads(
                    (workspace / "timeline.json").read_text(encoding="utf-8")
                )

        package.Decomposer = Decomposer
        package.DecompositionConfig = DecompositionConfig
        package.AudioLoadError = AudioLoadError
        package.ModelUnavailableError = ModelUnavailableError
        asr.Transcriber = Transcriber
        return package, asr


class FakeVideoFile:
    def __init__(self, path, **kwargs):
        self.path = Path(path)
        self.kwargs = kwargs
        self.container = object()
        self.metadata = {
            "duration_seconds": 4.0,
            "planned_samples": 2,
            "sample_budget": kwargs.get("max_samples", 2400),
            "sampling_reduced": False,
            "storyboard_budget": 120,
            "storyboard_count": 1,
            "storyboard_limit_reached": False,
            "selected_times": [0.0, 4.0],
            "sampling_complete": True,
            "decode_budget_reached": False,
        }

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.container = None

    def close(self):
        self.container = None

    def storyboards(self, *, max_storyboards=120):
        self.metadata["storyboard_count"] = 1
        yield {"layout": "grid3", "frames": [{"t": 0.0}, {"t": 4.0}]}


class VideoAudioTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.video = self.root / "clip.mp4"
        self.video.write_bytes(b"controlled test video placeholder")
        self.models = self.root / "models"
        self.gallery = self.root / "gallery.sqlite3"

    def tearDown(self):
        self.temp.cleanup()

    def run_mocked_bvr(self, harness, *, probe=True):
        package, asr = harness.modules()
        with patch.dict(sys.modules, {"bvr": package, "bvr.asr": asr}), \
                patch.object(video_audio, "_probe_audio_stream", return_value=probe), \
                patch("config.BVR_MODELS_DIR", str(self.models)), \
                patch("config.BVR_GALLERY_PATH", self.gallery), \
                patch("config.BVR_NUM_THREADS", 3):
            return video_audio.analyze_video_audio(self.video)

    def test_successful_bvr_analysis_returns_sorted_sanitized_summary_and_cleans_up(self):
        harness = FakeBvr()
        result = self.run_mocked_bvr(harness)

        workspace = harness.calls["decompose"]["workspace"]
        self.assertFalse(workspace.exists())
        self.assertEqual(harness.calls["decompose"]["source"], str(self.video.resolve()))
        self.assertEqual(
            harness.calls["config"],
            {
                "num_threads": 3,
                "auto_download": False,
                "enable_blind_speaker_separation": False,
                "enable_music_separation": False,
                "enable_event_tracks": False,
                "overwrite": True,
            },
        )
        self.assertEqual(harness.calls["decomposer"]["models_dir"], str(self.models))
        self.assertEqual(harness.calls["decomposer"]["gallery_path"], self.gallery)
        self.assertEqual(
            harness.calls["transcriber"],
            {"models_dir": str(self.models), "auto_download": False, "num_threads": 3},
        )
        self.assertEqual(harness.calls["transcribe_project"], workspace)

        self.assertTrue(result["audio_observed"])
        self.assertEqual(result["status"], "analyzed")
        self.assertEqual(result["duration_ms"], 6000)
        self.assertEqual(
            [item["start_ms"] for item in result["utterances"]], [1000, 3200]
        )
        self.assertEqual(
            result["utterances"][0]["tokens"], [{"text": "第", "time_ms": 1050}]
        )
        speech = next(track for track in result["tracks"] if track["kind"] == "speech")
        self.assertEqual(speech["display_name"], "小明")
        self.assertEqual(speech["utterance_count"], 2)
        self.assertEqual(speech["clips"][0]["confidence"], 0.81)
        self.assertNotIn("file", speech)
        self.assertTrue(result["metadata"]["custom"])
        self.assertNotIn("project_dir", result["metadata"])
        self.assertNotIn("debug_path", result["metadata"])
        serialized = json.dumps(result, ensure_ascii=False, allow_nan=False)
        self.assertNotIn(str(workspace), serialized)
        self.assertNotIn(str(workspace.resolve()), serialized)

    def test_merge_timeline_orders_visual_and_audio_intervals_by_milliseconds(self):
        visual = [
            {
                "start_ms": 0,
                "end_ms": 4000,
                "sheet": 1,
                "frame_count": 2,
                "text": "画面描述",
            }
        ]
        audio = [
            {
                "track_id": "speech.1",
                "speaker_id": "alice",
                "start_ms": 1500,
                "end_ms": 2500,
                "text": "你好",
            }
        ]
        merged = standalone.merge_timeline(visual, audio)
        self.assertEqual(
            [(item["kind"], item["start_ms"], item["end_ms"]) for item in merged],
            [("visual", 0, 4000), ("audio", 1500, 2500)],
        )
        self.assertEqual(merged[0]["text"], "画面描述")
        self.assertEqual(merged[1]["text"], "你好")

    def test_probe_without_audio_reports_no_audio_without_loading_bvr(self):
        with patch.object(video_audio, "_probe_audio_stream", return_value=False), \
                patch.object(video_audio, "_load_bvr", side_effect=AssertionError("must not load BVR")):
            result = video_audio.analyze_video_audio(self.video)
        self.assertFalse(result["audio_observed"])
        self.assertEqual(result["status"], "no_audio")
        self.assertEqual(result["utterances"], [])
        self.assertIn("不包含可分析音轨", result["warnings"][0])

    def test_bvr_audio_load_error_is_reported_as_no_audio_and_cleans_workspace(self):
        harness = FakeBvr(decompose_error=AudioLoadError("媒体音轨为空"))
        result = self.run_mocked_bvr(harness)
        workspace = harness.calls["decompose"]["workspace"]
        self.assertFalse(result["audio_observed"])
        self.assertEqual(result["status"], "no_audio")
        self.assertFalse(workspace.exists())

    def test_observed_audio_without_utterances_reports_no_speech(self):
        harness = FakeBvr(
            payload_builder=lambda workspace: timeline_payload(workspace, utterances=[], warnings=[])
        )
        result = self.run_mocked_bvr(harness)
        workspace = harness.calls["decompose"]["workspace"]
        self.assertTrue(result["audio_observed"])
        self.assertEqual(result["status"], "no_speech")
        self.assertEqual(result["utterances"], [])
        self.assertIn("未检测到可识别的语音内容", result["warnings"][-1])
        self.assertFalse(workspace.exists())

    def test_transcription_failure_cleans_audio_tracks_and_preserves_error_context(self):
        harness = FakeBvr(transcribe_error=RuntimeError("ASR 模型返回损坏"))
        with self.assertRaisesRegex(
            video_audio.AudioAnalysisError, "BVR 音频分析失败.*ASR 模型返回损坏"
        ):
            self.run_mocked_bvr(harness)
        workspace = harness.calls["decompose"]["workspace"]
        self.assertTrue(harness.calls["transcribe_project"])
        self.assertFalse(workspace.exists())
        self.assertEqual(list(self.root.glob("bines-video-audio-*")), [])

    def test_model_failure_is_not_silently_degraded(self):
        harness = FakeBvr(init_error=ModelUnavailableError("缺少语音模型；请运行 bvr models download"))
        with self.assertRaisesRegex(
            video_audio.AudioAnalysisError, "BVR 音频分析失败.*缺少语音模型"
        ):
            self.run_mocked_bvr(harness)

    def run_cli(self, *, analyze_audio, bvr_available, audio_result=None):
        analyze_mock = patch.object(video_audio, "analyze_video_audio")
        with patch.object(standalone, "VideoFile", FakeVideoFile), \
                patch.object(standalone, "sheet_data_url", return_value="data:image/png;base64,AA=="), \
                patch.object(standalone, "sheet_label", return_value="第 1 张拼图"), \
                patch.object(standalone, "call_vision", return_value="画面中有人挥手"), \
                patch.object(video_audio, "bvr_available", return_value=bvr_available), \
                analyze_mock as analyze, \
                redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            if audio_result is None:
                analyze.side_effect = AssertionError("audio analysis should not run")
            else:
                analyze.return_value = audio_result
            output = self.root / f"result-{analyze_audio}.txt"
            metadata = standalone.run(
                str(self.video),
                output_path=str(output),
                analyze_audio=analyze_audio,
            )
        return metadata, output.read_text(encoding="utf-8"), analyze

    def test_run_auto_marks_missing_bvr_as_unanalyzed_and_keeps_visual_timeline(self):
        metadata, report, analyze = self.run_cli(
            analyze_audio=None, bvr_available=False
        )
        analyze.assert_not_called()
        self.assertFalse(metadata["audio_observed"])
        self.assertEqual(metadata["audio_status"], "unavailable")
        self.assertIn("未分析声音", report)
        self.assertIn("【音画时间线】", report)
        self.assertEqual(
            [(item["kind"], item["start_ms"]) for item in metadata["merged_timeline"]],
            [("visual", 0)],
        )

    def test_run_no_audio_disables_analysis_even_when_bvr_is_installed(self):
        metadata, report, analyze = self.run_cli(
            analyze_audio=False, bvr_available=True
        )
        analyze.assert_not_called()
        self.assertEqual(metadata["audio_status"], "disabled")
        self.assertIn("未分析声音", report)
        self.assertNotIn("【音频转写】\n已分析声音", report)

    def test_run_merges_successful_audio_transcript_into_report(self):
        audio_result = {
            "audio_observed": True,
            "status": "analyzed",
            "duration_ms": 4000,
            "tracks": [
                {
                    "track_id": "speech.1",
                    "kind": "speech",
                    "label": "Speaker 1",
                    "speaker_id": "speaker_1",
                    "display_name": "小明",
                    "clips": [],
                }
            ],
            "utterances": [
                {
                    "track_id": "speech.1",
                    "speaker_id": "speaker_1",
                    "start_ms": 1500,
                    "end_ms": 2600,
                    "text": "你好",
                    "language": "zh",
                    "tokens": [],
                }
            ],
            "warnings": [],
            "metadata": {},
        }
        metadata, report, analyze = self.run_cli(
            analyze_audio=None, bvr_available=True, audio_result=audio_result
        )
        analyze.assert_called_once()
        self.assertTrue(metadata["audio_observed"])
        self.assertEqual(
            [(item["kind"], item["start_ms"]) for item in metadata["merged_timeline"]],
            [("visual", 0), ("audio", 1500)],
        )
        self.assertIn("【音频转写】", report)
        self.assertIn("小明（speaker_1）：你好", report)
        self.assertIn("【音画时间线】", report)
        self.assertIn("人声 小明（speaker_1）：你好", report)
        self.assertNotIn("未分析声音", report)

    def test_audio_failure_preserves_previous_report_and_atomic_temp_file_cleanup(self):
        output = self.root / "existing-report.txt"
        output.write_text("已有报告", encoding="utf-8")
        with patch.object(standalone, "VideoFile", FakeVideoFile), \
                patch.object(video_audio, "bvr_available", return_value=True), \
                patch.object(
                    video_audio,
                    "analyze_video_audio",
                    side_effect=video_audio.AudioAnalysisError("BVR 模型缺失"),
                ), \
                redirect_stdout(StringIO()), redirect_stderr(StringIO()), \
                self.assertRaisesRegex(video_audio.AudioAnalysisError, "BVR 模型缺失"):
            standalone.run(str(self.video), output_path=str(output), analyze_audio=True)
        self.assertEqual(output.read_text(encoding="utf-8"), "已有报告")
        self.assertEqual(list(output.parent.glob(f".{output.name}.*")), [])

    def test_cli_no_audio_flag_maps_to_false(self):
        with patch.object(sys, "argv", ["video_analysis_standalone.py", "--video", str(self.video), "--no-audio"]), \
                patch.object(standalone, "run") as run, \
                patch("common.env.load_env"):
            standalone.main()
        self.assertIs(run.call_args.kwargs["analyze_audio"], False)


if __name__ == "__main__":
    unittest.main()
