"""Opt-in meeting audio bridge with explicitly authorized engineer talkback.

No audio is recorded. PortAudio callbacks only put frames in bounded queues;
conversion and distribution happen off the audio callback threads.
"""

import atexit
import hmac
import math
import queue
import secrets
import threading
import time

import numpy as np

SAMPLE_RATE = 48000
BLOCK_SIZE = 960  # 20 ms
QUEUE_SIZE = 8
SESSION_SECONDS = 4 * 60 * 60
MIC_STALE_SECONDS = 0.35
MAX_MIC_FRAMES_PER_SECOND = 100  # Expected cadence is 50 frames/second.


def drain(target):
    while True:
        try:
            target.get_nowait()
        except queue.Empty:
            return


def put_latest(target, value):
    """Bound latency: discard oldest audio rather than building a backlog."""
    try:
        target.put_nowait(value)
    except queue.Full:
        try:
            target.get_nowait()
        except queue.Empty:
            pass
        try:
            target.put_nowait(value)
        except queue.Full:
            pass


def mix_pcm(meeting, microphone, meeting_gain=0.65, microphone_gain=0.65):
    """Mix independently captured inputs into little-endian mono PCM16."""
    mixed = meeting * meeting_gain + microphone * microphone_gain
    return (np.clip(mixed, -1, 1) * 32767).astype("<i2").tobytes()


class AudioBridge:
    def __init__(self, sounddevice=None, clock=time.monotonic):
        self._sd = sounddevice
        self._clock = clock
        self._control = threading.RLock()
        self._lock = threading.Lock()
        self._running = False
        self._token = None
        self._expires = 0
        self._streams = []
        self._thread = None
        self._stop_event = threading.Event()
        self._subscribers = {}
        self._meeting = queue.Queue(QUEUE_SIZE)
        self._microphone = queue.Queue(QUEUE_SIZE)
        self._monitor = queue.Queue(QUEUE_SIZE)
        self._error = ""
        self._overflows = 0
        self._peaks = (0.0, 0.0)
        self._names = ()
        self._gains = (0.65, 0.65, 1.0)
        self._limited_blocks = 0
        self._engineer = queue.Queue(QUEUE_SIZE)
        self._meeting_output = queue.Queue(QUEUE_SIZE)
        self._engineer_allowed = False
        self._engineer_id = None
        self._engineer_sending = False
        self._engineer_last_frame = None
        self._engineer_peak = 0.0
        self._engineer_gains = (1.0, 1.0)
        self._mic_rate_window = 0.0
        self._mic_rate_count = 0

    def set_engineer_levels(self, meeting_percent, headphone_percent):
        values = tuple(float(v) for v in (meeting_percent, headphone_percent))
        if any(not math.isfinite(v) or not 0 <= v <= 300 for v in values):
            raise ValueError("Engineer volume must be between 0 and 300 percent.")
        with self._lock:
            self._engineer_gains = tuple(v / 100 for v in values)

    def set_levels(self, meeting_percent, microphone_percent, headphone_percent):
        """Update volumes live; gain changes never start capture or alter routing."""
        values = tuple(
            float(v) for v in (meeting_percent, microphone_percent, headphone_percent)
        )
        if any(not math.isfinite(v) or not 0 <= v <= 300 for v in values):
            raise ValueError("Bridge volume must be between 0 and 300 percent.")
        with self._lock:
            self._gains = tuple(v / 100 for v in values)

    @property
    def sd(self):
        if self._sd is None:
            import sounddevice

            self._sd = sounddevice
        return self._sd

    def devices(self):
        inputs, outputs = [], []
        for i, device in enumerate(self.sd.query_devices()):
            label = f"{device['name']} [device {i}]"
            if device["max_input_channels"]:
                inputs.append((label, i))
            if device["max_output_channels"]:
                outputs.append((label, i))
        return inputs, outputs

    def _capture(self, target):
        def callback(indata, frames, times, status):
            if status:
                self._overflows += 1
            # Capture the first stereo pair where available, then downmix.
            put_latest(target, indata.mean(axis=1, dtype=np.float32))

        return callback

    def _playback(self, outdata, frames, times, status):
        self._play_queue(self._monitor, outdata, frames, status)

    def _engineer_playback(self, outdata, frames, times, status):
        self._play_queue(self._meeting_output, outdata, frames, status)

    def _play_queue(self, target, outdata, frames, status):
        if status:
            self._overflows += 1
        try:
            frame = target.get_nowait()
        except queue.Empty:
            outdata.fill(0)
            return
        outdata.fill(0)
        count = min(frames, len(frame))
        outdata[:count, :] = frame[:count, None]

    def start(
        self,
        meeting_device,
        microphone_device,
        headphone_device,
        consent=False,
        *,
        engineer_enabled=False,
        engineer_output_device=None,
    ):
        with self._control:
            if not consent:
                raise ValueError(
                    "Confirm that all participants agree to remote audio sharing."
                )
            if meeting_device is None or headphone_device is None:
                raise ValueError(
                    "Select a meeting loopback input and headphone output."
                )
            if self._running:
                raise ValueError(
                    "Stop the existing bridge before starting another session."
                )
            self.stop()  # Join and clean up a session that expired or lost its device.
            meeting_device, headphone_device = int(meeting_device), int(
                headphone_device
            )
            microphone_device = (
                int(microphone_device) if microphone_device is not None else None
            )
            if meeting_device == headphone_device:
                raise ValueError(
                    "Meeting capture and headphones must be different devices (echo loop)."
                )
            if microphone_device in (meeting_device, headphone_device):
                raise ValueError(
                    "Your-side input must be separate from meeting capture and headphones."
                )
            engineer_output_device = (
                int(engineer_output_device)
                if engineer_output_device is not None
                else None
            )
            if engineer_enabled:
                if engineer_output_device is None:
                    raise ValueError(
                        "Select a separate virtual OUTPUT for the engineer's meeting microphone."
                    )
                if engineer_output_device in (
                    meeting_device,
                    microphone_device,
                    headphone_device,
                ):
                    raise ValueError(
                        "Engineer meeting output must be separate from meeting capture, your-side input and headphones (echo loop)."
                    )
            else:
                engineer_output_device = None
            # Reject incompatible rates before starting any capture.
            input_channels = {}
            for device in (meeting_device, microphone_device):
                if device is not None:
                    channels = min(
                        2, int(self.sd.query_devices(device)["max_input_channels"])
                    )
                    if channels < 1:
                        raise ValueError(
                            "The selected input device has no input channels."
                        )
                    input_channels[device] = channels
                    self.sd.check_input_settings(
                        device=device,
                        channels=channels,
                        dtype="float32",
                        samplerate=SAMPLE_RATE,
                    )
            output_channels = min(
                2, int(self.sd.query_devices(headphone_device)["max_output_channels"])
            )
            if output_channels < 1:
                raise ValueError("The headphone device has no output channels.")
            self.sd.check_output_settings(
                device=headphone_device,
                channels=output_channels,
                dtype="float32",
                samplerate=SAMPLE_RATE,
            )
            engineer_channels = 0
            if engineer_output_device is not None:
                engineer_channels = min(
                    2,
                    int(
                        self.sd.query_devices(engineer_output_device)[
                            "max_output_channels"
                        ]
                    ),
                )
                if engineer_channels < 1:
                    raise ValueError("Engineer meeting device has no output channels.")
                self.sd.check_output_settings(
                    device=engineer_output_device,
                    channels=engineer_channels,
                    dtype="float32",
                    samplerate=SAMPLE_RATE,
                )
            self._meeting = queue.Queue(QUEUE_SIZE)
            self._microphone = queue.Queue(QUEUE_SIZE)
            self._monitor = queue.Queue(QUEUE_SIZE)
            self._engineer = queue.Queue(QUEUE_SIZE)
            self._meeting_output = queue.Queue(QUEUE_SIZE)
            self._error = ""
            self._overflows = 0
            self._limited_blocks = 0
            self._peaks = (0.0, 0.0)
            self._stop_event.clear()
            self._names = tuple(
                self.sd.query_devices(d)["name"] if d is not None else "Not shared"
                for d in (
                    meeting_device,
                    microphone_device,
                    headphone_device,
                    engineer_output_device,
                )
            )
            streams = []
            try:
                for device, target in (
                    (meeting_device, self._meeting),
                    (microphone_device, self._microphone),
                ):
                    if device is not None:
                        streams.append(
                            self.sd.InputStream(
                                device=device,
                                samplerate=SAMPLE_RATE,
                                channels=input_channels[device],
                                dtype="float32",
                                blocksize=BLOCK_SIZE,
                                callback=self._capture(target),
                            )
                        )
                streams.append(
                    self.sd.OutputStream(
                        device=headphone_device,
                        samplerate=SAMPLE_RATE,
                        channels=output_channels,
                        dtype="float32",
                        blocksize=BLOCK_SIZE,
                        callback=self._playback,
                    )
                )
                if engineer_output_device is not None:
                    streams.append(
                        self.sd.OutputStream(
                            device=engineer_output_device,
                            samplerate=SAMPLE_RATE,
                            channels=engineer_channels,
                            dtype="float32",
                            blocksize=BLOCK_SIZE,
                            callback=self._engineer_playback,
                        )
                    )
                for stream in streams:
                    stream.start()
            except Exception:
                for stream in streams:
                    try:
                        stream.close()
                    except Exception:
                        pass
                raise
            self._streams = streams
            with self._lock:
                self._token = secrets.token_urlsafe(32)
                self._expires = self._clock() + SESSION_SECONDS
                self._running = True
                self._engineer_allowed = bool(engineer_enabled)
                self._engineer_id = None
                self._clear_engineer_locked()
                self._subscribers.clear()
            self._thread = threading.Thread(
                target=self._pump, name="audio-bridge", daemon=True
            )
            self._thread.start()
            return self._token

    def _pump(self):
        silence = np.zeros(BLOCK_SIZE, dtype=np.float32)
        try:
            while not self._stop_event.is_set():
                if self._clock() >= self._expires:
                    self._error = (
                        "Session expired after four hours. Start a new session."
                    )
                    break
                if not all(stream.active for stream in self._streams):
                    raise RuntimeError(
                        "An audio device stopped. Reconnect devices and restart the bridge."
                    )
                # Meeting input is the pacing clock. A disconnected stream ends
                # the session rather than sending indefinitely stale audio.
                try:
                    meeting = self._meeting.get(timeout=0.5)
                except queue.Empty:
                    continue
                try:
                    microphone = self._microphone.get_nowait()
                except queue.Empty:
                    microphone = silence
                if len(meeting) != BLOCK_SIZE or len(microphone) != BLOCK_SIZE:
                    raise RuntimeError(
                        "Audio device delivered an unexpected block size."
                    )
                with self._lock:
                    if not self._running or self._stop_event.is_set():
                        break
                    engineer = silence
                    if self._engineer_sending and self._engineer_last_frame is not None:
                        if (
                            self._clock() - self._engineer_last_frame
                            > MIC_STALE_SECONDS
                        ):
                            self._clear_engineer_locked(keep_enabled=True)
                        else:
                            try:
                                engineer = self._engineer.get_nowait()
                            except queue.Empty:
                                pass
                    meeting_gain, microphone_gain, headphone_gain = self._gains
                    engineer_meeting_gain, engineer_headphone_gain = (
                        self._engineer_gains
                    )
                    # Mix-minus: engineer NEVER appears in audio sent back to the
                    # remote peer. Client audio NEVER enters the meeting mic output.
                    remote_mix = meeting * meeting_gain + microphone * microphone_gain
                    local_audio = (
                        meeting * headphone_gain + engineer * engineer_headphone_gain
                    )
                    engineer_output = engineer * engineer_meeting_gain
                    put_latest(self._monitor, np.clip(local_audio, -1, 1))
                    if self._engineer_allowed:
                        put_latest(
                            self._meeting_output, np.clip(engineer_output, -1, 1)
                        )
                    limited = any(
                        bool(np.any(np.abs(frame) > 1))
                        for frame in (remote_mix, local_audio, engineer_output)
                    )
                    pcm = mix_pcm(meeting, microphone, meeting_gain, microphone_gain)
                    self._limited_blocks += int(limited)
                    self._peaks = (
                        float(np.max(np.abs(meeting))),
                        float(np.max(np.abs(microphone))),
                    )
                    self._engineer_peak = float(np.max(np.abs(engineer)))
                    for target in self._subscribers.values():
                        put_latest(target, pcm)
        except Exception as error:
            self._error = str(error)
        finally:
            # Do not acquire _control here: stop() joins this thread while
            # holding it. The public stop path performs the final cleanup.
            self._stop_event.set()
            with self._lock:
                self._running = False
                self._token = None
                self._engineer_allowed = False
                self._engineer_id = None
                self._clear_engineer_locked()
                for target in self._subscribers.values():
                    put_latest(target, None)
                self._subscribers.clear()
            for stream in self._streams:
                try:
                    stream.close()
                except Exception:
                    pass

    def _clear_engineer_locked(self, keep_enabled=False):
        if not keep_enabled:
            self._engineer_sending = False
        self._engineer_last_frame = None
        self._engineer_peak = 0.0
        drain(self._engineer)
        drain(self._meeting_output)
        drain(self._monitor)

    def _authorize_engineer_locked(self, listener_id):
        if (
            not self._running
            or self._stop_event.is_set()
            or self._clock() >= self._expires
            or not self._engineer_allowed
            or listener_id != self._engineer_id
            or listener_id not in self._subscribers
        ):
            raise PermissionError(
                "Engineer microphone is not authorized for this session."
            )

    def revoke_engineer_microphone(self):
        with self._lock:
            self._engineer_allowed = False
            self._clear_engineer_locked()

    def set_engineer_microphone(self, listener_id, enabled):
        if not isinstance(enabled, bool):
            raise ValueError("Microphone state must be true or false.")
        with self._lock:
            self._authorize_engineer_locked(listener_id)
            self._clear_engineer_locked()
            self._engineer_sending = enabled

    def receive_engineer_audio(self, listener_id, data):
        if not isinstance(data, bytes) or len(data) != BLOCK_SIZE * 2:
            raise ValueError(
                "Engineer audio must be exactly one 20 ms PCM16 mono frame."
            )
        with self._lock:
            self._authorize_engineer_locked(listener_id)
            if not self._engineer_sending:
                raise PermissionError(
                    "Enable the engineer microphone before sending audio."
                )
            now = self._clock()
            if now - self._mic_rate_window >= 1:
                self._mic_rate_window, self._mic_rate_count = now, 0
            self._mic_rate_count += 1
            if self._mic_rate_count > MAX_MIC_FRAMES_PER_SECOND:
                raise ValueError("Engineer audio exceeded the real-time frame limit.")
            frame = np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768
            put_latest(self._engineer, frame)
            self._engineer_last_frame = now

    def subscribe(self, token, role="listener"):
        if role not in ("listener", "engineer"):
            raise PermissionError("Unknown bridge role.")
        with self._lock:
            if (
                not self._running
                or self._clock() >= self._expires
                or not isinstance(token, str)
                or not hmac.compare_digest(token, self._token or "")
            ):
                raise PermissionError("Invalid, expired or stopped session.")
            if self._subscribers:
                raise PermissionError(
                    "One remote listener is already connected. Stop the bridge to revoke access."
                )
            listener_id = secrets.token_hex(8)
            target = queue.Queue(QUEUE_SIZE)
            self._subscribers[listener_id] = target
            if role == "engineer":
                self._engineer_id = listener_id
                self._clear_engineer_locked()
                self._mic_rate_window = self._clock()
                self._mic_rate_count = 0
            return listener_id, target

    def unsubscribe(self, listener_id):
        with self._lock:
            self._subscribers.pop(listener_id, None)
            if listener_id == self._engineer_id:
                self._clear_engineer_locked()
                self._engineer_id = None

    def stop(self):
        with self._control:
            self._stop_event.set()
            if (
                self._thread is not None
                and self._thread is not threading.current_thread()
            ):
                self._thread.join(timeout=2)
                if self._thread.is_alive():
                    raise RuntimeError(
                        "Audio shutdown is still pending. Close Applio before restarting the bridge."
                    )
            for stream in self._streams:
                try:
                    stream.close()
                except Exception:
                    pass
            self._streams = []
            self._thread = None
            with self._lock:
                self._running = False
                self._token = None
                self._engineer_allowed = False
                self._engineer_id = None
                self._clear_engineer_locked()
                for target in self._subscribers.values():
                    put_latest(target, None)
                self._subscribers.clear()
                self._peaks = (0.0, 0.0)

    def status(self):
        with self._lock:
            return {
                "active": self._running,
                "listeners": len(self._subscribers),
                "meeting_peak": round(self._peaks[0], 3),
                "your_side_peak": round(self._peaks[1], 3),
                "audio_warnings": self._overflows,
                "limited_blocks": self._limited_blocks,
                "volume_percent": tuple(round(v * 100) for v in self._gains),
                "engineer_microphone_allowed": self._engineer_allowed,
                "engineer_microphone_active": self._engineer_sending,
                "engineer_peak": round(self._engineer_peak, 3),
                "engineer_volume_percent": tuple(
                    round(v * 100) for v in self._engineer_gains
                ),
                "devices": self._names,
                "error": self._error,
            }


bridge = AudioBridge()
atexit.register(bridge.stop)
