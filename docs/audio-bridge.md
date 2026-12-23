# Disclosed meeting audio bridge (experimental)

Run Applio **on the consultant's laptop**, where the meeting is open. The engineer
opens a separate bridge page **in their own computer's browser**. Jump Desktop can
still control the consultant's screen, but this bridge, not Jump, transports audio.
Everyone in the meeting must know and agree to the engineer's participation.

## Two modes

**Listen-only** is the default: meeting audio plays through consultant headphones
and is sent to one authenticated remote listener. An optional local mic is sent
only to that listener, never monitored locally. Existing `/audio-bridge/listen`
links keep working and cannot upload microphone audio.

**Engineer talkback** must be enabled explicitly by the host at Start. The engineer
opens `/audio-bridge/engineer`, connects with the session key, then separately clicks
**Enable microphone** and grants browser permission. The routing is:

```text
Client speech -> Meet speaker -> Meeting loopback INPUT
                              -> Consultant headphones
                              -> Engineer browser / headphones

Engineer headset mic -> Secure browser connection -> Applio
                      -> Separate meeting-mic loopback OUTPUT -> Meet -> Client
                      -> Consultant headphones
                      X NOT mixed into the engineer's return audio
```

This is a **mix-minus** route: the engineer hears the client and optional
consultant microphone, not the engineer's own transmitted speech. Headphones are
still recommended at both ends: acoustic feedback and meeting echo cancellation
are separate from digital mix-minus routing.

No audio is recorded. The bridge does not alter video, hide participants, perform
voice conversion, or synchronize lips. Network/device latency is unavoidable.

## Consultant: local setup

### 1. Install two separate virtual audio devices

Talkback needs separate paths for incoming meeting audio and outgoing engineer
speech. On macOS, one example is **BlackHole 16ch** plus **BlackHole 2ch**:

```sh
brew install blackhole-16ch
```

Only run installation if needed and approved. Restart if the device does not
appear. In Audio MIDI Setup, use **48,000 Hz** on both virtual devices and the
local headphone output. Connect Bluetooth headphones before starting Applio; use
the MacBook mic rather than a Bluetooth mic for optional consultant capture.

### 2. Start locally

Stop the old server with Ctrl+C in its own terminal first. Then:

```sh
cd /Users/tanushreesrivastava/Documents/Applio
caffeinate -dims sh run-applio.sh --audio-bridge --port 6968
```

Use the actual URL printed by the terminal if that port is occupied. Do not use
`--share`, expose Applio's full port publicly, or bind bridge controls to a public
interface. Bridge mode deliberately refuses `--share` and non-localhost bindings.

### 3. Configure Realtime → Disclosed Audio Bridge — listener / engineer

For a first talkback test, **keep RVC stopped** and disable duplicate Jump Desktop
microphone/audio forwarding. Otherwise the same engineer speech can arrive twice,
or RVC/Jump may compete for the meeting microphone loopback.

| Bridge control | Selection |
| --- | --- |
| Meeting audio — dedicated loopback INPUT | BlackHole 16ch |
| Your side — optional INPUT | Leave empty initially; optionally MacBook microphone for engineer to hear the consultant |
| Local headphone OUTPUT — client and engineer audio | Consultant's AirPods or wired headphones |
| Allow authorized engineer microphone | Checked only with everyone's agreement |
| Engineer voice OUTPUT — separate loopback selected as Meet microphone | BlackHole 2ch |
| Consent checkbox | Check after all participants agree |

Do **not** select BlackHole 2ch as the optional your-side input in this mode:
that would feed the engineer their own voice. The software rejects selecting the
same device for engineer output and any capture/headphone route.

Click **Start audio sharing**. The status shows input peaks, engineer microphone
permission/activity, listener count, warnings and clipping count.

### 4. Configure the consultant's Google Meet

| Meet control | Selection |
| --- | --- |
| Microphone | BlackHole 2ch |
| Speaker | BlackHole 16ch |
| Camera | Normal consultant webcam |

Keep Meet unmuted when the engineer is speaking. With this selection, only the
engineer's speech is sent into Meet by the bridge. The optional consultant mic
is sent to the engineer, **not** automatically into the meeting. If the consultant
needs to answer personally, mute the engineer first and deliberately switch Meet's
microphone, or use a separately designed host-mic mixing workflow.

Start the bridge **before** changing Meet's speaker to the loopback, or the
consultant will hear silence until it starts. On Stop/app exit/expiry/device loss,
restore Meet's speaker to headphones and microphone to a normal local mic.

## Engineer: connect from their own computer

The host panel supplies two private paths plus a session key. Use the
**Private engineer path**, not the listen-only path, for speaking.

1. Establish the approved secure connection described below.
2. Open `https://<approved-host>/audio-bridge/engineer` in the engineer's own browser.
   Do not open it inside the consultant's remote desktop through Jump.
3. Enter the session key or use the private URL fragment, confirm authorization,
   and click **Connect and listen**. Only one remote participant can connect.
4. Ensure engineer computer output is the engineer's headset.
5. Once the page confirms the host allows microphone input, click **Enable
   microphone** and grant permission. In browser microphone settings, choose the
   intended headset mic. The page uses the browser-selected default device.
6. The engineer hears client audio; the consultant hears both client and engineer;
   the client hears engineer speech through the consultant's meeting microphone.
7. **Mute microphone** stops the browser's capture tracks and discards pending
   outgoing audio. Disconnect/page close/socket failure also stop capture.

The page never starts a mic automatically, never adds audible mic sidetone, and
requires a secure context plus AudioWorklet support. Browser input may be 24,
44.1, 48 or 96 kHz; the worklet converts it to 48 kHz mono PCM16. Local consultant
PortAudio devices still need to support 48 kHz. Browser echo cancellation is
requested, not guaranteed; use headphones for the test.

## Secure connection without SSH

A localhost URL is **not reachable from another laptop** by itself, and Jump
Desktop does not establish this bridge's audio channel. This change implements
routing and browser talkback; it does not automatically provision internet access.

Have your administrator supply an approved **HTTPS/WSS reverse proxy or tunnel**
that exposes **only** these routes:

- `/audio-bridge/listen`
- `/audio-bridge/engineer`
- `/audio-bridge/ws` (WebSocket upgrades)

All other paths must be denied, including `/`, `/api`, `/gradio_api` and `/file`.
See `docs/audio-bridge-proxy.conf.example` for a restricted nginx example on the
host. Supply a real certificate; don't bypass browser certificate warnings.
Preserve Host/Origin, forward the HTTPS scheme from the trusted proxy, and apply
connection/rate limits. Do not expose the entire Gradio server or use `--share`.

A hosted tunnel provider may terminate TLS and handle meeting audio. Select an
organization/client-approved service with suitable data handling. No external
service is started or sent meeting audio by this code automatically.

SSH remains an **optional administrator-only test transport**, not a requirement:

```sh
ssh -N -L 16969:127.0.0.1:6968 <authorized-account>@<host-mac-address>
```

Then the engineer opens `http://127.0.0.1:16969/audio-bridge/engineer`. That HTTP leg
is loopback and the remote leg is encrypted SSH. This tunnel exposes the whole
Applio port to that SSH user, so use it only for a trusted existing administrator;
it is not a restricted listener-access solution. Do not enable public SSH or
router port forwarding just to use this feature.

## Local test and acceptance checks

The host can open the engineer page on their own localhost origin to check the
UI, permissions and transport, but two computers/headsets are needed to verify
actual full-duplex behavior. A local engineer page capturing the same laptop mic
as optional host input naturally duplicates that signal. Leave optional host input
empty for the local smoke test and prevent acoustic loops.

Use an agreed three-person test (client, consultant, engineer):

1. Client speaks: consultant and engineer hear them. Meeting peak rises.
2. Engineer enables mic and speaks: client and consultant hear them. Engineer peak
   rises. Engineer should not hear their own speech returned by the bridge.
3. Client and engineer speak together: both remain audible to the consultant.
4. Engineer mutes: client and consultant stop receiving engineer speech; client
   playback continues and browser mic tracks stop.
5. Host clicks **Revoke engineer microphone**: engineer upload stops. It cannot be
   re-enabled for this session; stop/start the host bridge to issue a new grant.
6. Engineer disconnects: queued engineer speech is discarded, while local client
   playback continues.
7. Host clicks **Stop sharing and revoke key**: all streams stop, key becomes
   invalid, and consultant restores Meet's normal mic/speaker devices.

Disconnect any local listener test before the remote engineer connects; there is
only one remote slot. Key-bearing paths are private credentials: don't put them
in public screenshots, chat channels or query strings. Keys expire after four
hours and rotate on every Start. No credential is persisted by the bridge.

## Volume, delays and limitations

Host controls update live: client/consultant levels to remote, client level in
local headphones, engineer level to meeting and engineer level in local headphones.
Start near 100% and increase gradually. Clipped-block increases indicate too much
gain; boost also raises noise. Engineer/listener pages have an independent
listening-volume slider with a near-full-scale compressor, not automatic speech
normalization. The consultant's own mic is never monitored locally.

Transport is raw mono PCM16 (48 kHz, 20 ms frames), roughly 0.77 Mbit/s per active
direction, before overhead. Bounded queues drop stale audio; malformed or excessive
uplink packets are rejected. Missing/stale engineer audio becomes silence, not a
replayed recording. Output hardware may still play a short already-buffered tail
after mute/revoke. This is a prototype: no Opus/WebRTC, automatic public gateway,
recording, RVC on engineer speech, or professional echo cancellation. Device clocks
can drift over long sessions. Test actual Bluetooth/browser/network combinations
before client use. Use wired headphones if Bluetooth call mode causes problems.

## Developer tests

```sh
.venv/bin/python -m unittest discover -s tests -v
node --test tests/test_bridge_engineer.js
```

Python tests use fake audio devices and in-process WebSockets. Node tests mock
browser APIs, validate the worklet/resampler and capture lifecycle, and never open
a real microphone. Actual two-machine audio, browser CSP compatibility, remote
TLS provisioning and subjective voice quality require manual testing.
