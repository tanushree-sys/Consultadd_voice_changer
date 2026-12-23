"""Local-only host controls for disclosed meeting audio and engineer talkback."""

import ipaddress
import sys
from urllib.parse import quote, urlsplit

import gradio as gr

from assets.i18n.i18n import I18nAuto
from rvc.realtime.bridge import bridge


def require_local(request):
    try:
        peer = ipaddress.ip_address(request.client.host)
        host = urlsplit(str(request.request.url)).hostname
        local_host = host == "localhost" or ipaddress.ip_address(host).is_loopback
        if peer.is_loopback and local_host:
            return
    except (ValueError, AttributeError):
        pass
    raise gr.Error("Bridge controls are available only from the local computer.")


def status_text():
    state = bridge.status()
    if not state["active"]:
        return "Audio sharing OFF." + (" " + state["error"] if state["error"] else "")
    mic_state = "LIVE" if state["engineer_microphone_active"] else "muted"
    if not state["engineer_microphone_allowed"]:
        mic_state = "not permitted"
    return (
        f"AUDIO SHARING ACTIVE — {state['listeners']} remote participant(s). "
        f"Meeting peak: {state['meeting_peak']:.3f}; "
        f"your-side peak: {state['your_side_peak']:.3f}; "
        f"engineer peak: {state['engineer_peak']:.3f}; engineer microphone: {mic_state}. "
        f"Audio warnings: {state['audio_warnings']}; "
        f"clipped blocks: {state['limited_blocks']} (lower volume if increasing). "
        "No recording. Stop revokes the session key."
    )


def bridge_panel():
    i18n = I18nAuto()
    with gr.Accordion(i18n("Disclosed Audio Bridge — listener / engineer"), open=False):
        gr.Markdown(
            "Hear meeting audio locally and share it with one authorized remote participant. "
            "Optionally allow that engineer to speak into the meeting while you hear them in headphones. "
            "**All meeting participants must agree.** No recording, voice conversion or camera changes in this bridge."
        )
        if "--audio-bridge" not in sys.argv:
            gr.Markdown(
                "Bridge is disabled. Restart locally with `sh run-applio.sh --audio-bridge`. "
                "Do not use `--share`. See `docs/audio-bridge.md` for routing and secure connections."
            )
            return
        gr.Markdown(
            "**Engineer talkback routing:** Meet speaker → BlackHole 16ch (meeting input); "
            "Meet microphone → BlackHole 2ch (engineer output); local output → headphones. "
            "Keep these three routes separate and keep RVC stopped for this mode. "
            "Disable duplicate Jump Desktop audio/microphone forwarding when using the browser bridge. "
            "All local devices must support 48 kHz."
        )
        try:
            inputs, outputs = bridge.devices()
        except Exception as error:
            inputs, outputs = [], []
            gr.Markdown(f"Audio device enumeration failed: {error}")
        meeting = gr.Dropdown(
            label=i18n("Meeting audio — dedicated loopback INPUT"),
            choices=inputs,
            value=None,
        )
        microphone = gr.Dropdown(
            label=i18n(
                "Your side — optional INPUT (leave empty for meeting audio only)"
            ),
            choices=inputs,
            value=None,
            info="Optional consultant microphone for the engineer to hear. In talkback mode do NOT capture the engineer's output loopback here (that would echo their voice).",
        )
        headphones = gr.Dropdown(
            label=i18n("Local headphone OUTPUT — client and engineer audio"),
            choices=outputs,
            value=None,
        )
        engineer_enabled = gr.Checkbox(
            label=i18n(
                "Allow authorized engineer microphone into the meeting and my headphones"
            ),
            value=False,
            info="Off by default. Applies at Start. Engineer must also click Enable microphone in their own browser. Revoking requires a new session before it can be enabled again.",
        )
        engineer_output = gr.Dropdown(
            label=i18n(
                "Engineer voice OUTPUT — separate loopback selected as Meet microphone"
            ),
            choices=outputs,
            value=None,
            info="Required only for engineer talkback, e.g. BlackHole 2ch. Must differ from meeting input, optional your-side input and headphones. Do not also send RVC or Jump microphone audio to this device.",
        )
        refresh = gr.Button(i18n("Refresh bridge devices"))
        with gr.Accordion(i18n("Bridge volume controls"), open=True):
            meeting_volume = gr.Slider(
                0,
                300,
                value=65,
                step=5,
                label=i18n("Meeting volume to remote participant (%)"),
            )
            microphone_volume = gr.Slider(
                0,
                300,
                value=65,
                step=5,
                label=i18n("Consultant microphone volume to remote participant (%)"),
            )
            headphone_volume = gr.Slider(
                0,
                300,
                value=100,
                step=5,
                label=i18n("Client volume in local headphones (%)"),
            )
            engineer_meeting_volume = gr.Slider(
                0,
                300,
                value=100,
                step=5,
                label=i18n("Engineer volume sent to meeting (%)"),
            )
            engineer_headphone_volume = gr.Slider(
                0,
                300,
                value=100,
                step=5,
                label=i18n("Engineer volume in local headphones (%)"),
            )
            gr.Markdown(
                "100% preserves source volume. Increase gradually for quiet speech; boost also raises noise. "
                "If clipped blocks keep increasing, lower the relevant volume. Changes apply live. "
                "Consultant microphone is never played back locally. Engineer is never mixed into their own return audio."
            )
        consent = gr.Checkbox(
            label=i18n(
                "All meeting participants agree to sharing these sources and to engineer talkback if enabled"
            ),
            value=False,
        )
        with gr.Row():
            start = gr.Button(i18n("Start audio sharing"), variant="primary")
            revoke_mic = gr.Button(i18n("Revoke engineer microphone"))
            stop = gr.Button(i18n("Stop sharing and revoke key"))
        status = gr.Textbox(
            label=i18n("Audio sharing status"), value=status_text, interactive=False
        )
        listener = gr.Textbox(
            label=i18n("Private listener path — contains the session key"),
            interactive=False,
            info="Listen-only page. One remote participant total: close the local listener test before the engineer connects.",
        )
        engineer_link = gr.Textbox(
            label=i18n("Private engineer path — listen and optionally speak"),
            interactive=False,
            info="Open on the engineer's OWN computer over approved HTTPS. Jump Desktop controls the screen; this browser connection carries microphone audio. A localhost URL alone will not connect another computer.",
        )
        key = gr.Textbox(label=i18n("Session key"), type="password", interactive=False)
        gr.Markdown(
            "Use this page's origin (same hostname and port, no double slash) plus the private path for local tests. "
            "Different computers require approved HTTPS/WSS; no public endpoint is created automatically. "
            "A restricted proxy must expose only `/audio-bridge/listen`, `/audio-bridge/engineer` and `/audio-bridge/ws`. "
            "Keys expire after four hours. **Stop also stops local playback and engineer speech into Meet:** "
            "restore Meet's microphone and speaker to normal devices afterwards."
        )

        def refresh_devices(request: gr.Request):
            require_local(request)
            if bridge.status()["active"]:
                raise gr.Error("Stop sharing before refreshing or changing devices.")
            inputs, outputs = bridge.devices()
            return (
                gr.update(choices=inputs, value=None),
                gr.update(choices=inputs, value=None),
                gr.update(choices=outputs, value=None),
                gr.update(choices=outputs, value=None),
            )

        def start_sharing(
            meeting,
            microphone,
            headphones,
            consent,
            enabled,
            output,
            meeting_level,
            microphone_level,
            headphone_level,
            engineer_meeting_level,
            engineer_headphone_level,
            request: gr.Request,
        ):
            require_local(request)
            try:
                if bridge.status()["active"]:
                    raise ValueError(
                        "Stop the existing bridge before starting another session."
                    )
                bridge.set_levels(meeting_level, microphone_level, headphone_level)
                bridge.set_engineer_levels(
                    engineer_meeting_level, engineer_headphone_level
                )
                token = bridge.start(
                    meeting,
                    microphone,
                    headphones,
                    consent,
                    engineer_enabled=enabled,
                    engineer_output_device=output,
                )
            except Exception as error:
                raise gr.Error(f"Bridge did not start: {error}") from error
            fragment = "#token=" + quote(token, safe="")
            return (
                status_text(),
                "/audio-bridge/listen" + fragment,
                "/audio-bridge/engineer" + fragment,
                token,
            )

        def stop_sharing(request: gr.Request):
            require_local(request)
            bridge.stop()
            return status_text(), "", "", ""

        def revoke_microphone(request: gr.Request):
            require_local(request)
            bridge.revoke_engineer_microphone()
            return status_text()

        def refresh_status(request: gr.Request):
            require_local(request)
            return status_text()

        levels = [
            meeting_volume,
            microphone_volume,
            headphone_volume,
            engineer_meeting_volume,
            engineer_headphone_volume,
        ]

        def change_levels(
            meeting_level,
            microphone_level,
            headphone_level,
            engineer_meeting_level,
            engineer_headphone_level,
            request: gr.Request,
        ):
            require_local(request)
            bridge.set_levels(meeting_level, microphone_level, headphone_level)
            bridge.set_engineer_levels(engineer_meeting_level, engineer_headphone_level)
            return status_text()

        for slider in levels:
            slider.change(
                change_levels,
                inputs=levels,
                outputs=status,
                queue=False,
                api_name=False,
            )
        refresh.click(
            refresh_devices,
            outputs=[meeting, microphone, headphones, engineer_output],
            api_name=False,
        )
        start.click(
            start_sharing,
            inputs=[
                meeting,
                microphone,
                headphones,
                consent,
                engineer_enabled,
                engineer_output,
            ]
            + levels,
            outputs=[status, listener, engineer_link, key],
            api_name=False,
        )
        revoke_mic.click(revoke_microphone, outputs=status, queue=False, api_name=False)
        stop.click(
            stop_sharing,
            outputs=[status, listener, engineer_link, key],
            queue=False,
            api_name=False,
        )
        timer = gr.Timer(1)
        timer.tick(
            refresh_status,
            outputs=status,
            queue=False,
            show_progress="hidden",
            api_name=False,
        )
