"""No microphone, network service, model loading or recording required.

Run: .venv/bin/python -m unittest discover -s tests -v
"""

import asyncio
import queue
import threading
import unittest
from unittest.mock import patch

import numpy as np
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocket, WebSocketDisconnect

from rvc.realtime.bridge import AudioBridge, BLOCK_SIZE, mix_pcm, put_latest
from rvc.realtime.bridge_web import router, same_origin, trusted_transport


class FakeStream:
    def __init__(self, **kwargs):
        self.options = kwargs
        self.active = False
        self.closed = False

    def start(self):
        self.active = True

    def close(self):
        self.closed = True
        self.active = False


class FakeAudio:
    def __init__(self):
        self.streams = []
        self.fail_output = False
        self.devices = [
            {
                "name": "Meeting loopback",
                "max_input_channels": 16,
                "max_output_channels": 16,
            },
            {"name": "Microphone", "max_input_channels": 1, "max_output_channels": 0},
            {"name": "Headphones", "max_input_channels": 0, "max_output_channels": 2},
            {
                "name": "Engineer loopback",
                "max_input_channels": 2,
                "max_output_channels": 2,
            },
        ]

    def query_devices(self, device=None):
        return self.devices if device is None else self.devices[device]

    def check_input_settings(self, **kwargs):
        pass

    def check_output_settings(self, **kwargs):
        pass

    def InputStream(self, **kwargs):
        stream = FakeStream(**kwargs)
        self.streams.append(stream)
        return stream

    def OutputStream(self, **kwargs):
        if self.fail_output:
            raise RuntimeError("Device unavailable")
        return self.InputStream(**kwargs)


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.audio = FakeAudio()
        self.bridge = AudioBridge(self.audio)
        self.addCleanup(self.bridge.stop)

    def start(self):
        return self.bridge.start(0, 1, 2, consent=True)

    def test_no_consent_never_opens_devices(self):
        with self.assertRaises(ValueError):
            self.bridge.start(0, 1, 2)
        self.assertEqual(self.audio.streams, [])

    def test_echo_routes_rejected(self):
        for args in ((0, 1, 0), (0, 0, 2), (0, 2, 2)):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.bridge.start(*args, consent=True)

    def test_mix_little_endian_clips_without_wrap(self):
        one = np.ones(BLOCK_SIZE, dtype=np.float32)
        pcm = np.frombuffer(mix_pcm(one, one), dtype="<i2")
        self.assertTrue(np.all(pcm == 32767))
        self.assertTrue(
            np.all(np.frombuffer(mix_pcm(-one, -one), dtype="<i2") == -32767)
        )
        self.assertEqual(len(mix_pcm(one, one)), BLOCK_SIZE * 2)

    def test_queue_discards_stale_audio(self):
        q = queue.Queue(2)
        for i in range(20):
            put_latest(q, i)
        self.assertEqual([q.get_nowait(), q.get_nowait()], [18, 19])

    def test_auth_one_listener_and_revocation(self):
        token = self.start()
        with self.assertRaises(PermissionError):
            self.bridge.subscribe("wrong")
        identity, q = self.bridge.subscribe(token)
        with self.assertRaises(PermissionError):
            self.bridge.subscribe(token)
        self.bridge.stop()
        self.assertIsNone(q.get(timeout=1))
        with self.assertRaises(PermissionError):
            self.bridge.subscribe(token)
        new_token = self.start()
        self.assertNotEqual(new_token, token)
        with self.assertRaises(PermissionError):
            self.bridge.subscribe(token)
        self.bridge.subscribe(new_token)
        self.assertTrue(identity)

    def test_expired_token_rejected(self):
        token = self.start()
        self.bridge._expires = 0
        with self.assertRaises(PermissionError):
            self.bridge.subscribe(token)

    def test_capture_mix_and_meeting_only_monitor(self):
        token = self.start()
        _, listener = self.bridge.subscribe(token)
        meeting = np.full((BLOCK_SIZE, 2), 0.2, dtype=np.float32)
        mic = np.full((BLOCK_SIZE, 1), 0.1, dtype=np.float32)
        self.audio.streams[1].options["callback"](mic, BLOCK_SIZE, None, None)
        self.audio.streams[0].options["callback"](meeting, BLOCK_SIZE, None, None)
        pcm = np.frombuffer(listener.get(timeout=2), dtype="<i2")
        self.assertAlmostEqual(float(pcm[0]) / 32767, 0.195, places=4)
        out = np.empty((BLOCK_SIZE, 2), dtype=np.float32)
        self.audio.streams[2].options["callback"](out, BLOCK_SIZE, None, None)
        np.testing.assert_allclose(out, 0.2)
        self.assertEqual(self.bridge.status()["listeners"], 1)

    def test_levels_apply_to_remote_mix_and_local_meeting_only(self):
        token = self.start()
        _, listener = self.bridge.subscribe(token)
        self.bridge.set_levels(200, 300, 150)
        meeting = np.full((BLOCK_SIZE, 2), 0.1, dtype=np.float32)
        mic = np.full((BLOCK_SIZE, 1), 0.05, dtype=np.float32)
        self.audio.streams[1].options["callback"](mic, BLOCK_SIZE, None, None)
        self.audio.streams[0].options["callback"](meeting, BLOCK_SIZE, None, None)
        pcm = np.frombuffer(listener.get(timeout=2), dtype="<i2")
        self.assertAlmostEqual(float(pcm[0]) / 32767, 0.35, places=4)
        out = np.empty((BLOCK_SIZE, 2), dtype=np.float32)
        self.audio.streams[2].options["callback"](out, BLOCK_SIZE, None, None)
        np.testing.assert_allclose(out, 0.15)
        self.assertEqual(self.bridge.status()["volume_percent"], (200, 300, 150))

    def test_invalid_levels_do_not_change_gains(self):
        for value in (-1, 301, float("nan"), float("inf")):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.bridge.set_levels(value, 100, 100)
        self.assertEqual(self.bridge.status()["volume_percent"], (65, 65, 100))

    def test_boosted_audio_is_bounded_and_clipping_reported(self):
        token = self.start()
        _, listener = self.bridge.subscribe(token)
        self.bridge.set_levels(300, 300, 300)
        audio = np.full((BLOCK_SIZE, 1), 0.8, dtype=np.float32)
        self.audio.streams[1].options["callback"](audio, BLOCK_SIZE, None, None)
        self.audio.streams[0].options["callback"](audio, BLOCK_SIZE, None, None)
        pcm = np.frombuffer(listener.get(timeout=2), dtype="<i2")
        self.assertTrue(np.all(pcm == 32767))
        out = np.empty((BLOCK_SIZE, 2), dtype=np.float32)
        self.audio.streams[2].options["callback"](out, BLOCK_SIZE, None, None)
        self.assertTrue(np.all(out == 1))
        self.assertEqual(self.bridge.status()["limited_blocks"], 1)

    def test_muting_mic_leaves_meeting_audible(self):
        frame = np.full(BLOCK_SIZE, 0.2, dtype=np.float32)
        pcm = np.frombuffer(mix_pcm(frame, frame, 1, 0), dtype="<i2")
        self.assertAlmostEqual(float(pcm[0]) / 32767, 0.2, places=4)

    def test_devices_closed_on_output_failure(self):
        self.audio.fail_output = True
        with self.assertRaises(RuntimeError):
            self.start()
        self.assertTrue(all(stream.closed for stream in self.audio.streams))
        self.assertFalse(self.bridge.status()["active"])

    def test_stop_closes_all_devices(self):
        self.start()
        self.bridge.stop()
        self.assertTrue(all(stream.closed for stream in self.audio.streams))
        self.assertFalse(self.bridge.status()["active"])

    def test_no_mic_is_supported(self):
        self.bridge.start(0, None, 2, consent=True)
        self.assertEqual(len(self.audio.streams), 2)


class EngineerBridgeTests(unittest.TestCase):
    def setUp(self):
        self.audio = FakeAudio()
        self.now = [100.0]
        self.bridge = AudioBridge(self.audio, clock=lambda: self.now[0])
        self.addCleanup(self.bridge.stop)

    def connect(self, microphone=None):
        token = self.bridge.start(
            0,
            microphone,
            2,
            consent=True,
            engineer_enabled=True,
            engineer_output_device=3,
        )
        identity, target = self.bridge.subscribe(token, role="engineer")
        return identity, target

    def test_talkback_requires_separate_output_and_no_loopback_capture(self):
        for output in (None, 0, 1, 2):
            with self.subTest(output=output), self.assertRaises(ValueError):
                self.bridge.start(
                    0,
                    1,
                    2,
                    consent=True,
                    engineer_enabled=True,
                    engineer_output_device=output,
                )
        self.assertEqual(self.audio.streams, [])

    def test_explicit_both_sides_permission_required(self):
        token = self.bridge.start(0, None, 2, consent=True)
        identity, _ = self.bridge.subscribe(token, role="engineer")
        with self.assertRaises(PermissionError):
            self.bridge.set_engineer_microphone(identity, True)
        self.bridge.stop()
        identity, _ = self.connect()
        with self.assertRaises(PermissionError):
            self.bridge.receive_engineer_audio(identity, bytes(BLOCK_SIZE * 2))
        with self.assertRaises(PermissionError):
            self.bridge.set_engineer_microphone("wrong-peer", True)
        with self.assertRaises(ValueError):
            self.bridge.set_engineer_microphone(identity, "true")

    def test_mix_minus_routes_engineer_to_client_and_consultant_only(self):
        identity, target = self.connect(microphone=1)
        self.bridge.set_engineer_microphone(identity, True)
        engineer = np.full(BLOCK_SIZE, 0.4, dtype=np.float32)
        self.bridge.receive_engineer_audio(
            identity, (engineer * 32768).astype("<i2").tobytes()
        )
        self.audio.streams[1].options["callback"](
            np.full((BLOCK_SIZE, 1), 0.1, dtype=np.float32), BLOCK_SIZE, None, None
        )
        self.audio.streams[0].options["callback"](
            np.full((BLOCK_SIZE, 2), 0.2, dtype=np.float32), BLOCK_SIZE, None, None
        )
        returned = np.frombuffer(target.get(timeout=2), dtype="<i2")
        # Engineer receives client + consultant, NOT their own .4 signal.
        self.assertAlmostEqual(float(returned[0]) / 32767, 0.195, places=4)
        local = np.zeros((BLOCK_SIZE, 2), dtype=np.float32)
        outgoing = np.zeros_like(local)
        self.audio.streams[2].options["callback"](local, BLOCK_SIZE, None, None)
        self.audio.streams[3].options["callback"](outgoing, BLOCK_SIZE, None, None)
        np.testing.assert_allclose(local, 0.6, atol=1e-4)
        # Meet microphone receives ONLY engineer, no client/consultant mix.
        np.testing.assert_allclose(outgoing, 0.4, atol=1e-4)
        self.assertAlmostEqual(self.bridge.status()["engineer_peak"], 0.4, places=3)

    def test_mute_disconnect_and_revoke_discard_all_queued_engineer_audio(self):
        identity, _ = self.connect()
        for action in ("mute", "disconnect", "revoke"):
            with self.subTest(action=action):
                if action == "disconnect":
                    self.bridge.set_engineer_microphone(identity, True)
                elif action == "revoke":
                    # Reconnect after the previous disconnect.
                    token = self.bridge._token
                    identity, _ = self.bridge.subscribe(token, role="engineer")
                    self.bridge.set_engineer_microphone(identity, True)
                else:
                    self.bridge.set_engineer_microphone(identity, True)
                self.bridge.receive_engineer_audio(identity, b"\x00\x20" * BLOCK_SIZE)
                self.bridge._meeting_output.put_nowait(np.ones(BLOCK_SIZE))
                self.bridge._monitor.put_nowait(np.ones(BLOCK_SIZE))
                if action == "mute":
                    self.bridge.set_engineer_microphone(identity, False)
                elif action == "disconnect":
                    self.bridge.unsubscribe(identity)
                else:
                    self.bridge.revoke_engineer_microphone()
                self.assertTrue(self.bridge._engineer.empty())
                self.assertTrue(self.bridge._meeting_output.empty())
                self.assertTrue(self.bridge._monitor.empty())
                with self.assertRaises(PermissionError):
                    self.bridge.receive_engineer_audio(identity, bytes(BLOCK_SIZE * 2))

    def test_stale_engineer_audio_is_dropped_and_can_resume(self):
        identity, target = self.connect()
        self.bridge.set_engineer_microphone(identity, True)
        self.bridge.receive_engineer_audio(identity, b"\x00\x20" * BLOCK_SIZE)
        self.now[0] += 0.5
        self.audio.streams[0].options["callback"](
            np.zeros((BLOCK_SIZE, 2), dtype=np.float32), BLOCK_SIZE, None, None
        )
        target.get(timeout=2)
        out = np.ones((BLOCK_SIZE, 2), dtype=np.float32)
        self.audio.streams[2].options["callback"](out, BLOCK_SIZE, None, None)
        self.assertTrue(np.all(out == 0))
        self.assertEqual(self.bridge.status()["engineer_peak"], 0)
        self.bridge.receive_engineer_audio(identity, b"\x00\x20" * BLOCK_SIZE)
        self.assertEqual(self.bridge._engineer.qsize(), 1)

    def test_bad_size_rate_and_invalid_role_are_rejected(self):
        identity, _ = self.connect()
        self.bridge.set_engineer_microphone(identity, True)
        for data in (b"", b"short", bytes(BLOCK_SIZE * 4)):
            with self.subTest(size=len(data)), self.assertRaises(ValueError):
                self.bridge.receive_engineer_audio(identity, data)
        for _ in range(100):
            self.bridge.receive_engineer_audio(identity, bytes(BLOCK_SIZE * 2))
        self.assertLessEqual(self.bridge._engineer.qsize(), 8)
        with self.assertRaises(ValueError):
            self.bridge.receive_engineer_audio(identity, bytes(BLOCK_SIZE * 2))
        with self.assertRaises(PermissionError):
            self.bridge.subscribe(self.bridge._token, role="admin")

    def test_stop_and_expiry_invalidate_microphone_authorization(self):
        identity, _ = self.connect()
        self.bridge.set_engineer_microphone(identity, True)
        self.bridge._expires = 0
        with self.assertRaises(PermissionError):
            self.bridge.receive_engineer_audio(identity, bytes(BLOCK_SIZE * 2))
        self.bridge.stop()
        self.assertFalse(self.bridge.status()["engineer_microphone_allowed"])
        with self.assertRaises(PermissionError):
            self.bridge.set_engineer_microphone(identity, True)

    def test_engineer_volume_validation(self):
        for value in (-1, 301, float("nan"), float("inf")):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.bridge.set_engineer_levels(value, 100)
        self.assertEqual(self.bridge.status()["engineer_volume_percent"], (100, 100))


class WebTests(unittest.TestCase):
    def setUp(self):
        self.bridge = AudioBridge(FakeAudio())
        self.addCleanup(self.bridge.stop)
        self.token = self.bridge.start(0, None, 2, consent=True)
        self.patcher = patch("rvc.realtime.bridge_web.bridge", self.bridge)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        app = FastAPI()
        app.include_router(router, prefix="/audio-bridge")
        self.client = TestClient(app, base_url="https://bridge.example")
        self.origin = {"origin": "https://bridge.example"}

    def test_page_has_no_capture_and_no_cache(self):
        response = self.client.get("/audio-bridge/listen")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(self.token, response.text)
        self.assertNotIn("getUserMedia", response.text)
        self.assertIn("no-store", response.headers["cache-control"])
        self.assertIn("microphone=()", response.headers["permissions-policy"])
        self.assertNotIn("__NONCE__", response.text)

    def test_wrong_token_rejected(self):
        with self.client.websocket_connect(
            "wss://bridge.example/audio-bridge/ws", headers=self.origin
        ) as ws:
            ws.send_json({"token": "wrong"})
            with self.assertRaises(WebSocketDisconnect):
                ws.receive_json()
        self.assertEqual(self.bridge.status()["listeners"], 0)

    def test_cross_origin_rejected(self):
        with self.assertRaises(WebSocketDisconnect):
            with self.client.websocket_connect(
                "wss://bridge.example/audio-bridge/ws",
                headers={"origin": "https://evil.example"},
            ):
                pass

    def test_missing_origin_rejected(self):
        with self.assertRaises(WebSocketDisconnect):
            with self.client.websocket_connect("wss://bridge.example/audio-bridge/ws"):
                pass

    def test_authenticated_audio_and_stop(self):
        with self.client.websocket_connect(
            "wss://bridge.example/audio-bridge/ws", headers=self.origin
        ) as ws:
            ws.send_json({"token": self.token})
            self.assertEqual(ws.receive_json()["encoding"], "pcm_s16le")
            target = next(iter(self.bridge._subscribers.values()))
            target.put_nowait(b"\x01\x00" * BLOCK_SIZE)
            self.assertEqual(ws.receive_bytes(), b"\x01\x00" * BLOCK_SIZE)
            self.bridge.stop()
            with self.assertRaises(WebSocketDisconnect):
                ws.receive_bytes()
        self.assertEqual(self.bridge.status()["listeners"], 0)

    def test_remote_audio_injection_rejected(self):
        with self.client.websocket_connect(
            "wss://bridge.example/audio-bridge/ws", headers=self.origin
        ) as ws:
            ws.send_json({"token": self.token})
            ws.receive_json()
            ws.send_bytes(b"not permitted")
            with self.assertRaises(WebSocketDisconnect) as error:
                ws.receive_bytes()
            self.assertEqual(error.exception.code, 1008)
        self.assertEqual(self.bridge.status()["listeners"], 0)

    def test_origin_and_transport_rules(self):
        def socket(
            scheme="ws",
            peer="127.0.0.1",
            host="127.0.0.1:6969",
            origin="http://127.0.0.1:6969",
        ):
            return WebSocket(
                {
                    "type": "websocket",
                    "scheme": scheme,
                    "path": "/audio-bridge/ws",
                    "query_string": b"",
                    "client": (peer, 123),
                    "server": ("127.0.0.1", 6969),
                    "headers": [(b"host", host.encode()), (b"origin", origin.encode())],
                },
                receive=None,
                send=None,
            )

        self.assertTrue(trusted_transport(socket()))
        self.assertTrue(same_origin(socket()))
        self.assertFalse(trusted_transport(socket(peer="192.168.1.8")))
        self.assertFalse(trusted_transport(socket(host="bridge.example")))
        self.assertFalse(same_origin(socket(origin="null")))
        self.assertFalse(same_origin(socket(origin="http://127.0.0.1:7000")))
        self.assertTrue(trusted_transport(socket(scheme="wss", peer="192.168.1.8")))


class EngineerWebTests(unittest.TestCase):
    def setUp(self):
        WebTests.setUp(self)

    def enable_engineer(self):
        self.bridge.stop()
        self.token = self.bridge.start(
            0, None, 2, consent=True, engineer_enabled=True, engineer_output_device=3
        )

    def test_engineer_page_has_opt_in_mic_and_worklet_policy(self):
        response = self.client.get("/audio-bridge/engineer")
        self.assertEqual(response.status_code, 200)
        self.assertIn("microphone=(self)", response.headers["permissions-policy"])
        self.assertIn("blob:", response.headers["content-security-policy"])
        self.assertNotIn(self.token, response.text)
        self.assertNotIn("__NONCE__", response.text)

    def test_ready_reports_permission_and_disallowed_capture_closes(self):
        with self.client.websocket_connect(
            "wss://bridge.example/audio-bridge/ws", headers=self.origin
        ) as ws:
            ws.send_json({"token": self.token, "role": "engineer"})
            ready = ws.receive_json()
            self.assertEqual(ready["role"], "engineer")
            self.assertFalse(ready["engineer_microphone_allowed"])
            ws.send_json({"type": "microphone", "enabled": True})
            with self.assertRaises(WebSocketDisconnect):
                ws.receive_json()

    def test_authorized_microphone_frames_and_mute(self):
        self.enable_engineer()
        received = threading.Event()
        original = self.bridge.receive_engineer_audio

        def accept(identity, data):
            original(identity, data)
            received.set()

        with patch.object(self.bridge, "receive_engineer_audio", side_effect=accept):
            with self.client.websocket_connect(
                "wss://bridge.example/audio-bridge/ws", headers=self.origin
            ) as ws:
                ws.send_json({"token": self.token, "role": "engineer"})
                self.assertTrue(ws.receive_json()["engineer_microphone_allowed"])
                ws.send_json({"type": "microphone", "enabled": True})
                self.assertEqual(
                    ws.receive_json(), {"type": "microphone_ack", "enabled": True}
                )
                ws.send_bytes(b"\x00\x20" * BLOCK_SIZE)
                self.assertTrue(received.wait(timeout=2))
                self.assertEqual(self.bridge._engineer.qsize(), 1)
                ws.send_json({"type": "microphone", "enabled": False})
                self.assertFalse(ws.receive_json()["enabled"])
                self.assertTrue(self.bridge._engineer.empty())
        self.assertEqual(self.bridge.status()["listeners"], 0)
        self.assertFalse(self.bridge.status()["engineer_microphone_active"])

    def test_malformed_microphone_packet_disconnects_and_clears(self):
        self.enable_engineer()
        with self.client.websocket_connect(
            "wss://bridge.example/audio-bridge/ws", headers=self.origin
        ) as ws:
            ws.send_json({"token": self.token, "role": "engineer"})
            ws.receive_json()
            ws.send_json({"type": "microphone", "enabled": True})
            ws.receive_json()
            ws.send_bytes(b"bad-packet")
            with self.assertRaises(WebSocketDisconnect) as error:
                ws.receive_bytes()
            self.assertEqual(error.exception.code, 1008)
        self.assertFalse(self.bridge.status()["engineer_microphone_active"])
        self.assertTrue(self.bridge._engineer.empty())

    def test_unknown_role_and_plain_remote_websocket_rejected(self):
        with self.client.websocket_connect(
            "wss://bridge.example/audio-bridge/ws", headers=self.origin
        ) as ws:
            ws.send_json({"token": self.token, "role": "admin"})
            with self.assertRaises(WebSocketDisconnect):
                ws.receive_json()
        with self.assertRaises(WebSocketDisconnect):
            with self.client.websocket_connect(
                "ws://bridge.example/audio-bridge/ws",
                headers={"origin": "http://bridge.example"},
            ):
                pass

    def test_host_revoke_prevents_more_frames(self):
        self.enable_engineer()
        with self.client.websocket_connect(
            "wss://bridge.example/audio-bridge/ws", headers=self.origin
        ) as ws:
            ws.send_json({"token": self.token, "role": "engineer"})
            ws.receive_json()
            ws.send_json({"type": "microphone", "enabled": True})
            ws.receive_json()
            self.bridge.revoke_engineer_microphone()
            ws.send_bytes(bytes(BLOCK_SIZE * 2))
            try:
                message = ws.receive_json()
                self.assertEqual(message["type"], "error")
                with self.assertRaises(WebSocketDisconnect):
                    ws.receive_json()
            except WebSocketDisconnect:
                pass
        self.assertTrue(self.bridge._meeting_output.empty())


if __name__ == "__main__":
    unittest.main()
