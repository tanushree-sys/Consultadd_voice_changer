# Consultadd Voice Changer

Consultadd Voice Changer is a local voice-conversion application built on the RVC/Applio engine. It provides two main workflows:

- **Convert Voice** — convert an existing recording into a trained target voice.
- **Realtime** — use a trained target voice live through a microphone, meeting app and virtual audio device.

The application also includes an opt-in, consent-based audio bridge for a remote engineer who needs to hear the meeting and, when explicitly enabled, speak into the meeting while the consultant hears them locally.

> Use voice models only with the permission of the person whose voice is being modeled. Tell meeting participants when voice conversion or remote audio sharing is active.

## Main workflows

### Convert Voice

Use this when you already have an audio recording:

```text
Source recording → trained target voice model → converted recording
```

The source recording supplies the words and delivery. The selected `.pth` model and matching `.index` file supply the target voice.

### Realtime

Use this when you want the converted voice to be sent into a meeting:

```text
Microphone → Consultadd Voice Changer → BlackHole 2ch → Meet/Zoom/Teams microphone
```

Use headphones to avoid feedback. Realtime conversion has some delay and may sound less polished than offline conversion.

## Requirements

- macOS or Linux for the shell setup in this repository.
- Python 3.12, installed automatically by the setup script through `uv`.
- FFmpeg.
- A trained RVC voice model: a `.pth` file and its matching `.index` file.
- For realtime meetings, a virtual audio device such as [BlackHole](https://existential.audio/blackhole/).
- A clean voice dataset and permission to use that voice if you are training a new model.

## Local installation

On macOS or Linux, open Terminal and run:

```bash
cd /Users/<your-user>/Documents/Applio
sh run-install.sh
```

The installer creates `.venv`, installs the Python dependencies, installs FFmpeg where supported, and prepares the required model assets.

On macOS, the installer uses Python 3.12. Do not rely on the system Python 3.14 installation for this project.

## Start the local application

For normal local use:

```bash
cd /Users/<your-user>/Documents/Applio
caffeinate -dims sh run-applio.sh
```

Open the URL printed in the terminal, normally:

```text
http://127.0.0.1:6969
```

`caffeinate` keeps the Mac awake while the app is running. Keep the terminal window open.

## Train a target voice locally

Training teaches a model to reproduce the target speaker—not the person providing the input during conversion.

### Prepare the dataset

1. Collect at least 10–30 minutes of clean target-speaker audio.
2. Remove music, other speakers, heavy noise and long silences.
3. Use WAV files when possible.
4. Keep recordings from a consistent microphone and room.
5. Put the files in a dataset folder.

### Train in the UI

The consultant-facing interface hides the training page. To train locally, use the project’s training workflow or train through the Colab notebook below. The normal training sequence is:

```text
Preprocess Dataset → Extract Features → Train → Generate Index
```

Training produces:

- `.pth` — the trained target voice model.
- `.index` — a feature index that helps match the target timbre.

Training can take hours on a laptop. Keep the Mac plugged in, keep the lid open and save checkpoints regularly.

## Train with Google Colab

Google Colab is recommended when local training is slow or heats the laptop. It provides a temporary GPU runtime and can save checkpoints to Google Drive.

Open the official notebook:

**[Train with Consultadd Voice Changer on Google Colab](https://colab.research.google.com/github/iahispano/applio/blob/main/assets/Applio.ipynb)**

### Colab steps

1. Open the notebook link.
2. Choose **Runtime → Change runtime type → GPU**.
3. Run **Mount Drive** and approve Google Drive access.
4. Run **Setup runtime environment**.
5. Run **Sync with Google Drive** so model checkpoints can be backed up.
6. Run **Start server**.
7. Open the generated Gradio link.
8. Use the Training workflow:
   - Upload or select the target-speaker dataset.
   - Preprocess the dataset.
   - Extract features with `contentvec`.
   - Train the model.
   - Generate the index after training.
9. Download the best `.pth` and `.index` files from the Drive backup.
10. Copy them into the local `logs/<voice-name>/` folder to use them locally.

A second notebook without the web UI is also available:

**[Google Colab — no UI](https://colab.research.google.com/github/iahispano/applio/blob/main/assets/Applio_NoUI.ipynb)**

## Convert a recording

1. Start the application with the normal command.
2. Open **Convert Voice**.
3. Click **Refresh models and indexes**.
4. Select the target `.pth` model and matching `.index` file.
5. Under **Audio Source → Single**, upload the source recording.
6. Start with:
   - Pitch: `0`, or the value that worked in your earlier test.
   - Pitch extraction algorithm: `rmvpe`.
   - Embedder model: `contentvec`.
   - Search Feature Ratio: `0.5`.
   - Protect: `0.33`.
   - Formant Shifting: off initially.
7. Click **Convert** and listen to the output.

If the model is not listed, click Refresh or restart the application after connecting the audio devices. If you get a file-not-found error, select the dropdown entry instead of typing only its display name. A model path ends in `.pth`; an index path ends in `.index`.

## Use realtime voice conversion in a meeting

Install BlackHole if needed:

```bash
brew install blackhole-2ch
```

Start the app normally, then open **Realtime**:

- **Input Device:** MacBook Pro Microphone.
- **Output Device:** BlackHole 2ch.
- **Use Monitor Device:** off for a meeting.
- **Voice Model:** trained `.pth` file.
- **Index File:** matching `.index` file.
- **Speaker ID:** `0` for a single-speaker model.
- **Embedder:** `contentvec`.
- **Pitch extraction:** `fcpe` for lower latency, or `rmvpe` for pitch accuracy.
- **Search Feature Ratio:** start around `0.5`.
- **Protect:** `0.33`.
- **Chunk Size:** start around `250–350 ms`.

In the meeting application:

- **Microphone:** BlackHole 2ch.
- **Speaker:** headphones or AirPods.
- Keep noise suppression low or off while testing if it filters the converted signal.

Test with a second device or a consenting participant before using the setup in a real meeting.

## Disclosed remote audio bridge

The optional bridge lets a consultant and one authorized remote engineer hear meeting audio. It can also let the engineer speak into the meeting while the consultant hears the engineer locally.

Everyone must agree to the audio sharing. The bridge does not record audio, change video, hide participants or synchronize lips.

Install the second virtual device:

```bash
brew install blackhole-16ch
```

Restart macOS if required, then start bridge mode:

```bash
cd /Users/<your-user>/Documents/Applio
caffeinate -dims sh run-applio.sh --audio-bridge --port 6968
```

Open:

```text
http://127.0.0.1:6968
```

For engineer talkback, configure the bridge in **Realtime**:

| Purpose | Device |
| --- | --- |
| Meeting audio into the bridge | BlackHole 16ch |
| Engineer voice into Meet | BlackHole 2ch |
| Consultant listening | AirPods or wired headphones |

In Meet:

- **Microphone:** BlackHole 2ch.
- **Speaker:** BlackHole 16ch.
- **Camera:** normal consultant webcam.

The remote engineer opens the private **engineer** page on their own computer, enters the session key, connects and separately enables their microphone. Jump Desktop controls the consultant’s screen but does not automatically create the audio bridge connection.

For a different computer, use an approved HTTPS/WSS endpoint or an approved encrypted tunnel. A `127.0.0.1` URL works only on the same computer unless an approved tunnel is configured. Do not expose the full Applio server publicly or use `--share` for this purpose.

See the detailed guide:

- [Audio bridge setup and routing](docs/audio-bridge.md)
- [Restricted HTTPS proxy example](docs/audio-bridge-proxy.conf.example)

## Responsible use and license

Use this project lawfully and ethically:

- Obtain permission before training or using another person’s voice.
- Respect privacy, copyright and intellectual-property rights.
- Disclose voice conversion and remote audio sharing to meeting participants.
- Do not use the application to impersonate someone without permission.

The source code and model weights are distributed under the [MIT License](LICENSE). The repository also includes the project [Terms of Use](TERMS_OF_USE.md). Users are responsible for complying with applicable laws, agreements and platform policies.

## Testing

Run the Python bridge tests:

```bash
.venv/bin/python -m unittest discover -s tests -v
```

Run the browser lifecycle and microphone tests:

```bash
node --test tests/test_bridge_engineer.js
```

The automated tests use fake audio devices and browser mocks. They do not replace a real two-computer audio test using the intended headphones, meeting app and approved secure connection.
