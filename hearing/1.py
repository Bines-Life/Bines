"""Hearing service: PyAudio capture -> in-process BVR ASR -> ZMQ ``asr`` topic."""
from __future__ import annotations

import json
import sys
import threading
import time
import traceback
from pathlib import Path


ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


def exception_hook(exc_type, exc_value, exc_tb):
    print("!!! Uncaught Exception !!!", file=sys.stderr, flush=True)
    traceback.print_exception(exc_type, exc_value, exc_tb, file=sys.stderr)
    sys.stderr.flush()
    if sys.stdin is not None and sys.stdin.isatty():
        try:
            input("Press Enter to exit...")
        except EOFError:
            pass


def hearing_model(stop=None):
    """Run capture and transcription until ``stop`` is set."""
    stop = stop if stop is not None else threading.Event()

    import pyaudio
    import zmq

    from config import (
        BVR_ASR_LANGUAGE,
        BVR_AUTO_DOWNLOAD,
        BVR_ENABLE_DENOISER,
        BVR_ENABLE_SEMANTIC_FILTER,
        BVR_GALLERY_PATH,
        BVR_MODELS_DIR,
        BVR_NUM_THREADS,
        HEARING_VOICEPRINT_OWNER,
    )
    from common.bvr_hearing import (
        PAYLOAD_TOPIC,
        SAMPLE_RATE,
        BvrHearingSession,
        VoiceprintGate,
    )
    from common.module_ready import notify_module_ready
    from common.zmq_bus import create_publisher, create_subscriber

    chunk_samples = 1600
    channels = 1
    audio_format = pyaudio.paInt16

    audio = None
    audio_stream = None
    context = None
    pub_socket = None
    session = None
    control_thread = None
    listener_ready = threading.Event()
    listener_errors = []

    def send_payload(payload):
        try:
            encoded = json.dumps(
                payload, ensure_ascii=False, separators=(",", ":")
            ).encode("utf-8")
            frames = [PAYLOAD_TOPIC, encoded]
            try:
                pub_socket.send_multipart(frames, flags=zmq.DONTWAIT)
            except zmq.Again:
                pub_socket.send_multipart(frames)
            print(f"[Hearing] 已发送 ASR: {payload['user_input'][:40]}", flush=True)
            return True
        except Exception as exc:
            print(f"[Hearing] 发送 ASR 数据失败: {exc}", flush=True)
            return False

    def control_listener():
        sub_socket = None
        try:
            sub_socket = create_subscriber(
                context, "control", label="Hearing control"
            )
            sub_socket.setsockopt(zmq.RCVTIMEO, 250)
            listener_ready.set()
            while not stop.is_set():
                try:
                    frames = sub_socket.recv_multipart()
                except zmq.Again:
                    continue
                if not frames:
                    continue
                try:
                    message = json.loads(frames[-1].decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    print(f"[Hearing] 忽略无效控制消息: {exc}", flush=True)
                    continue
                cough = message.get("cough") if isinstance(message, dict) else None
                if cough == "start":
                    if session.pause():
                        print(
                            "[Hearing] 收到 cough=start，暂停并丢弃当前流",
                            flush=True,
                        )
                elif cough == "end":
                    try:
                        session.resume()
                        print(
                            "[Hearing] 收到 cough=end，已打开新的 BVR 流",
                            flush=True,
                        )
                    except Exception as exc:
                        print(
                            f"[Hearing] 恢复 BVR 流失败，保持暂停: {exc}",
                            flush=True,
                        )
        except Exception as exc:
            if not stop.is_set():
                listener_errors.append(exc)
                print(f"[Hearing] Control Listener Error: {exc}", flush=True)
            listener_ready.set()
        finally:
            if sub_socket is not None:
                sub_socket.close(linger=0)

    try:
        audio = pyaudio.PyAudio()
        try:
            default_device = audio.get_default_input_device_info()
            print(
                f"[Hearing] 使用默认音频输入设备: {default_device['name']}",
                flush=True,
            )
            try:
                audio.is_format_supported(
                    rate=SAMPLE_RATE,
                    input_format=audio_format,
                    input_channels=channels,
                    input_device=default_device["index"],
                )
            except ValueError:
                print("[Hearing] 默认设备会按配置尝试打开 16 kHz 单声道输入", flush=True)
        except IOError:
            print("[Hearing] 未找到默认音频输入设备，尝试打开系统默认流", flush=True)

        audio_stream = audio.open(
            format=audio_format,
            channels=channels,
            rate=SAMPLE_RATE,
            input=True,
            frames_per_buffer=chunk_samples,
            input_device_index=None,
            start=False,
        )

        from bvr.asr import Transcriber

        transcriber = Transcriber(
            models_dir=BVR_MODELS_DIR or None,
            auto_download=BVR_AUTO_DOWNLOAD,
            language=BVR_ASR_LANGUAGE,
            num_threads=BVR_NUM_THREADS,
        )
        voiceprint_gate = VoiceprintGate(
            BVR_GALLERY_PATH,
            HEARING_VOICEPRINT_OWNER,
            models_dir=BVR_MODELS_DIR or None,
            auto_download=BVR_AUTO_DOWNLOAD,
            num_threads=BVR_NUM_THREADS,
            enable_denoiser=BVR_ENABLE_DENOISER,
            enable_semantic_filter=BVR_ENABLE_SEMANTIC_FILTER,
        )
        session = BvrHearingSession(
            transcriber=transcriber,
            voiceprint_gate=voiceprint_gate,
            start=False,
        )
        session.resume()

        context = zmq.Context()
        pub_socket = create_publisher(context, label="Hearing ASR")
        control_thread = threading.Thread(
            target=control_listener,
            name="Hearing-control",
            daemon=True,
        )
        control_thread.start()
        if not listener_ready.wait(timeout=2.0):
            raise RuntimeError("Hearing 控制监听线程未能就绪")
        if listener_errors:
            raise RuntimeError(f"Hearing 控制监听启动失败: {listener_errors[0]}")

        audio_stream.start_stream()
        print("[Hearing] BVR 流式转写已就绪，正在监听麦克风...", flush=True)
        try:
            notify_module_ready("Hearing")
        except Exception as exc:
            print(f"[Hearing] 就绪上报失败: {exc}", flush=True)

        while not stop.is_set():
            generation = session.generation
            try:
                chunk = audio_stream.read(
                    chunk_samples,
                    exception_on_overflow=False,
                )
            except Exception as exc:
                if stop.is_set():
                    break
                print(f"[Hearing] 麦克风读取失败: {exc}", flush=True)
                time.sleep(0.1)
                continue
            if stop.is_set():
                break

            try:
                payload = session.accept_pcm(chunk, generation=generation)
            except Exception as exc:
                if stop.is_set():
                    break
                print(f"[Hearing] BVR 转写处理失败: {exc}", flush=True)
                continue
            if payload is not None:
                send_payload(payload)
    finally:
        stop.set()
        if control_thread is not None:
            control_thread.join(timeout=2.0)

        if audio_stream is not None:
            try:
                audio_stream.stop_stream()
            except Exception:
                pass
            try:
                audio_stream.close()
            except Exception:
                pass

        if session is not None:
            try:
                session.close()
            except Exception as exc:
                print(f"[Hearing] 关闭 BVR 流失败: {exc}", flush=True)
        if pub_socket is not None:
            try:
                pub_socket.close(linger=0)
            except Exception:
                pass
        if context is not None:
            try:
                if control_thread is not None and control_thread.is_alive():
                    context.destroy(linger=0)
                else:
                    context.term()
            except Exception:
                pass
        if audio is not None:
            try:
                audio.terminate()
            except Exception:
                pass


def main():
    from common.service_shutdown import run_service

    sys.excepthook = exception_hook
    return run_service(hearing_model, name="Hearing", force_exit=True)


if __name__ == "__main__":
    main()
