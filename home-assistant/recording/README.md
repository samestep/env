# Voice archive

Switching to this configuration enables indefinite local recording of wake-triggered
Assist sessions on the NixOS host. The [Home Assistant patch](home-assistant.patch)
records the commands and replies it sees. Install the [Voice PE patch](../voice-pe/archive.patch)
on each satellite for continuous microphone audio during a wake-triggered interaction.

The recording includes up to 1.5 seconds before the first detection, then
continues through listening, processing, replies and automatic follow-ups
until Assist returns to idle. This includes unsuccessful attempts to interrupt
a reply, even if no later wake word is detected. It cannot reveal earlier missed
attempts while the device was idle. A detection that only stops a timer or
unrelated announcement gets a short clip. Button presses alone do not start
a recording.

## Install

1. Run `nh os switch` on the NixOS machine. Keep the existing Assist pipeline,
   ESPHome pairing and Qwen credentials. No new token, Labs feature, firewall
   port or Home Assistant automation is needed.
2. Check the device variant and IP in the [ESPHome integration](https://my.home-assistant.io/redirect/integration/?domain=esphome).
   The [8 MB variant](https://github.com/esphome/home-assistant-voice-pe/blob/26.12.3/home-assistant-voice.8mb.yaml)
   uses the stock name prefix `ha-voice-8mb`. The [16 MB variant](https://github.com/esphome/home-assistant-voice-pe/blob/26.12.3/home-assistant-voice.yaml#L36-L63)
   uses `home-assistant-voice`. Verify flash size before installing if renamed.
3. From this repo on x86-64 Linux, build for the matching size. This example
   uses the 16 MB device. Substitute `voice-pe-8mb` for the 8 MB device.

   ```sh
   nix build .#voice-pe-16mb
   ```

   Nix puts `firmware.ota.bin` and `firmware.factory.bin` in `result/`. The
   factory image is for serial installation. To upload the OTA image, set
   `VOICE_PE_IP` to the device's address and run this on the LAN from the same
   checkout. The app prints the OTA path and only uploads with `--flash`.

   ```sh
   nix run .#voice-pe-16mb -- --flash "$VOICE_PE_IP" --prompt-ota-key
   ```

   The [ESPHome uploader](https://github.com/esphome/esphome/blob/2026.12.3/esphome/__main__.py#L1862-L1932)
   reads the device's current OTA encryption key at upload time. Omit
   `--prompt-ota-key` if the installed firmware does not require a key.
   The old `nix run .#voice-pe -- 16mb` syntax still works but pulls in both sizes.
4. Try a normal command, a follow-up and an interruption. Say a test phrase
   during a long reply, wait a few seconds, then interrupt with the wake word.
   Check for a `detect` event with `action` equal to `start` and `continuous` set
   to `1`, another detection with `interrupt`, and an `idle` event with
   `mic_bytes`. Allow a few seconds for the last packets to upload. Listen for
   the test phrase in the left channel of the WAV.

[Nix](../voice-pe/default.nix) pins the source, models, sounds, XMOS firmware,
[toolchain](../voice-pe/toolchain.nix) and [components](../voice-pe/components.nix).
The first build needs network access to fetch missing inputs. Compilation runs
in the Nix sandbox without Docker or access to ESPHome's user cache. The
[ESPHome patch](../voice-pe/esphome.patch) fixes the embedded build time to
the upstream Voice PE release commit time, so the date stays the same across
local edits. Use the file hash to compare builds.

Ordinary server changes only need a switch.
A stock firmware update replaces the custom recording code. A NixOS rollback
does not reflash the device. The firmware requires a handshake from the patched
receiver before transmitting archive frames. The [stock firmware installer](https://esphome.github.io/home-assistant-voice-pe/)
is available for recovery.

## Inspect and replay

The archive lives in `/var/lib/assist-recordings`, owned by `hass` with mode
0700. Each directory name starts with its UTC detection time on the host.
The following commands inspect the latest session and create a stereo WAV in
the caller's directory. Choose an older directory to inspect a specific run.

```sh
root=/var/lib/assist-recordings
session="$root/$(sudo -u hass ls -1 "$root" | tail -1)"
sudo -u hass assist-replay "$session"
sudo -u hass assist-replay "$session" --events
umask 077
sudo -u hass assist-replay "$session" --wav - > interaction.wav
```

The left channel joins the initial wake clip to `microphone.pcm` at the detection
boundary. That file uses the wake detector's processed microphone channel and
gain. Room sounds may be suppressed by the device's audio processing. Older
sessions without this track use the available clips and command audio.
The right channel contains the actual reply stream served to the device,
cut at recorded interruptions. Timing uses device timestamps for detections,
announcements and idle, and server timestamps for pipeline stages. Playback is
approximate because of network and speaker buffering. Local chimes are not
part of the reply stream. Detected microphone gaps play as silence. These
gaps, missing or truncated audio and incomplete runs produce warnings and
a nonzero exit status.

Each session contains `events.jsonl`, `wake-*.pcm`, numbered `NN-input.pcm`
(satellite audio consumed by the pipeline), `NN-stt.pcm` (audio sent to
Wyoming), and `NN-reply-N.*` (encoded audio fetched by the player), as
applicable. Raw audio is signed little-endian 16-bit mono at 16 kHz. The
[firmware](../voice-pe/archive.h) uses a six-second circular buffer in RAM
to absorb upload delays. Only the last 1.5 seconds are eligible for a new
wake clip. The device freezes the recording endpoint before draining queued
audio. Mute or disconnect clears pending uploads. Network stalls, queue
overflow or disk failure can lose data.

### Compare individual stages

```sh
sudo -u hass assist-replay "$session" --vad
sudo assist-replay-asr "$session"
sudo -u hass assist-replay "$session" --ollama
```

* `--vad` runs the installed Home Assistant audio processing and end-of-speech
  detector on the recorded input chunks. It compares the resulting bytes
  with the Wyoming input. It cannot recover speech beyond the original cutoff.
* `assist-replay-asr` reruns [Qwen](../qwen-asr.py) on the CUDA host using the
  recorded vocabulary, beam size and cached model revision. It needs access
  to the private Qwen model cache and sufficient free GPU memory.
* `--ollama` explicitly resubmits recorded chat requests to the loopback Ollama
  server. Use it with locally installed models. Each request includes its
  original history and any preceding tool results. Returned tool calls are
  displayed and never dispatched to real devices.

The event log contains Assist stage results, exposed entity names and states,
service calls, tool requests and results, model inputs and outputs, and build
identifiers. It does not freeze dependencies or model weights. These comparisons
do not simulate an entire home or recreate the detector's internal state.
Fresh model outputs can differ. Use recorded events and audio to review what
actually happened.

**Privacy and storage.** Let people nearby know that background conversations
can be recorded throughout a reply, including after false triggers. Transcripts,
prompts, entity data and audio are sensitive. Files persist across rebuilds
without an expiry or size cap. Monitor free space, restrict access to exported
copies, and include this directory in backup or deletion decisions. Each mono
PCM track takes 1.92 MB per recorded minute. The continuous track adds that
amount over the full interaction alongside the command audio, events and replies.

## Tests

```sh
nix build --no-link .#nixosConfigurations.nixos.config.system.build.voice-archive-tests
```

The tests use the patched Home Assistant package, simulated ESPHome messages,
and synthetic audio. They require no satellite, live home, GPU or downloaded
model weights.

On x86-64 Linux, check the images selected by both upload commands, then
force clean offline rebuilds and ask Nix to compare them with the stored
outputs. Neither command contacts a satellite.

```sh
nix build --no-link .#checks.x86_64-linux.voice-pe
nix build --no-link --offline --rebuild .#voice-pe-16mb .#voice-pe-8mb
```
