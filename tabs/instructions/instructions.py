"""Consultant-facing setup guide for the two exposed voice workflows."""

import gradio as gr


def instructions_tab():
    with gr.Column(elem_classes="consultadd-instructions"):
        gr.Markdown(
            """
# Quick setup

This app has two working modes:

- **Convert Voice** — convert an existing recording into a trained voice.
- **Realtime** — use a trained voice live through a microphone and a virtual audio device.

Use only voice models and recordings that you are authorized to use. Tell meeting
participants when a remote engineer or voice-conversion system is participating.
"""
        )

        with gr.Accordion("A. Start the local app", open=True):
            gr.Markdown(
                """
Open macOS **Terminal** and run:

```bash
cd /Users/tanushreesrivastava/Documents/Applio
caffeinate -dims sh run-applio.sh
```

Then open the local URL printed in Terminal, normally:

**http://127.0.0.1:6969**

Keep that Terminal window open while using the app. If you use the audio bridge,
start the app with `--audio-bridge --port 6968` as described in the Realtime section.
"""
            )

        with gr.Accordion("B. Convert a recording", open=True):
            gr.Markdown(
                """
1. Open **Convert Voice**.
2. Click **Refresh models and indexes**.
3. Choose the target **Voice Model** (`.pth`) and its matching **Index File** (`.index`).
4. Under **Audio Source → Single**, upload the recording you want to convert.
5. Start with these settings:
   - Pitch: `0` or the value that worked in your earlier test.
   - Pitch extraction: `rmvpe`.
   - Embedder: `contentvec`.
   - Search Feature Ratio: about `0.5`.
   - Protect: `0.33`.
   - Formant Shifting: off initially.
6. Scroll down and click **Convert**.

The `.pth` and `.index` files are the target voice. The uploaded audio is the source
speaker. Do not upload a model file as the audio input.
"""
            )

        with gr.Accordion("C. Use a voice in realtime", open=True):
            gr.Markdown(
                """
For a basic voice-conversion test:

1. Connect headphones first.
2. Open **Realtime**.
3. Set **Input Device** to `MacBook Pro Microphone`.
4. Set **Output Device** to `BlackHole 2ch`.
5. Select the target voice model and index.
6. Set **Use Monitor Device** off for a meeting. Turn it on temporarily only when
   you need to hear a local test.
7. Choose `fcpe` for lower latency, or `rmvpe` for higher pitch accuracy.
8. Click **Start**.
9. In Meet/Zoom/Teams, select **BlackHole 2ch** as the microphone and your
   headphones as the speaker.

Keep the Mac plugged in and the lid open. Use a second device or a consenting
friend to verify what the listener hears.
"""
            )

        with gr.Accordion("D. Share meeting audio with a remote engineer", open=False):
            gr.Markdown(
                """
The optional **Disclosed Audio Bridge** appears inside the Realtime page when the
app is started with:

```bash
caffeinate -dims sh run-applio.sh --audio-bridge --port 6968
```

For engineer talkback, keep the routes separate:

| Purpose | Device |
| --- | --- |
| Meeting audio into the bridge | BlackHole 16ch |
| Engineer voice into Meet | BlackHole 2ch |
| Consultant listening | AirPods or wired headphones |

In Google Meet, use **BlackHole 2ch** as the microphone and **BlackHole 16ch** as
the speaker. The remote engineer opens the private **engineer** page on their own
computer, connects with the session key, and separately enables their microphone.
Everyone must agree to the sharing. Use an approved HTTPS/WSS connection for a
second computer; a `127.0.0.1` link works only on the same computer unless an
approved encrypted tunnel is in place.

Stop sharing when finished and restore Meet's microphone and speaker to normal
devices. See `docs/audio-bridge.md` in the project for the full routing and
security notes.
"""
            )

        with gr.Accordion("Troubleshooting", open=False):
            gr.Markdown(
                """
- **Model not listed:** click Refresh, then restart the app with the headphones and
  virtual audio devices already connected.
- **File not found:** select the item from the dropdown instead of typing only its
  display name. A model path must end in `.pth`; an index path must end in `.index`.
- **No realtime audio:** check that Realtime is started, the meeting microphone is
  BlackHole 2ch, and the meeting speaker is your headphones or the configured
  meeting loopback.
- **Echo:** use headphones, keep meeting input/output devices separate, and do not
  route the same BlackHole device to both Meet's microphone and speaker.
- **AirPods missing:** connect them before starting the app, then restart the app and
  click Refresh Audio Devices.
"""
            )
