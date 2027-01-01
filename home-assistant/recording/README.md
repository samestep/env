# Voice archive

Switching to this configuration enables indefinite local recording of wake-triggered
Assist sessions on the NixOS host. The [Home Assistant patch](home-assistant.patch)
records the commands and replies it sees. Install the [Voice PE patch](../voice-pe/archive.patch)
on each satellite to include the sounds that triggered it, including interruptions.

## Install

1. Run `nh os switch` on the NixOS machine. Keep the existing Assist pipeline,
   ESPHome pairing and Qwen credentials. No new token, Labs feature, firewall
   port or Home Assistant automation is needed.
2. Check the device variant and IP in the [ESPHome integration](https://my.home-assistant.io/redirect/integration/?domain=esphome).
   The [8 MB variant](https://github.com/esphome/home-assistant-voice-pe/blob/26.12.3/home-assistant-voice.8mb.yaml)
   uses the stock name prefix `ha-voice-8mb`. The [16 MB variant](https://github.com/esphome/home-assistant-voice-pe/blob/26.12.3/home-assistant-voice.yaml#L36-L63)
   uses `home-assistant-voice`. Verify flash size before installing if renamed.
3. From this repo on an x86-64 Linux machine with Docker and LAN access, build
   for the matching size. Here is the 16 MB example. Supply the actual device IP
   when ready to update. Only the second command uploads firmware.

   ```sh
   nix run .#voice-pe -- 16mb
   nix run .#voice-pe -- 16mb --flash "$VOICE_PE_IP" --prompt-ota-key
   ```

   Use `8mb` for an 8 MB device. The [ESPHome prompt](https://github.com/esphome/esphome/blob/2026.12.3/esphome/__main__.py#L2463-L2469)
   reads the device's current OTA encryption key without adding it to the
   repository or firmware. If the installed firmware does not require a key,
   omit `--prompt-ota-key`. The build prints the OTA file path.
4. Try a normal command, a follow-up and an interruption. Check for a
   `detect` event with `action` equal to `start`, another with `interrupt`
   for the interrupted reply, and an `idle` event. The second detection can
   finish uploading after idle. Allow a few seconds before checking a session.

[Nix](../voice-pe/default.nix) pins and patches the Voice PE source, models and
sounds. The command compiles in a digest-pinned ESPHome container. It needs
network access for toolchain and component downloads and caches them under
`$XDG_CACHE_HOME/voice-pe` or `~/.cache/voice-pe`. This is not a hermetic or
bit-reproducible firmware build. Ordinary server changes only need a switch.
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

The left channel contains the wake and interruption clips and command audio.
The right channel contains the actual reply stream served to the device,
cut at recorded interruptions. Timing uses device timestamps for detections,
announcements and idle, and server timestamps for pipeline stages. Playback is
approximate because of network and speaker buffering. The firmware's local
chime and room audio between clips are absent. Invalid or missing clip sizes
and incomplete runs produce warnings and a nonzero exit status.

Each session contains `events.jsonl`, `wake-*.pcm`, numbered `NN-input.pcm`
(satellite audio consumed by the pipeline), `NN-stt.pcm` (audio sent to
Wyoming), and `NN-reply-N.*` (encoded audio fetched by the player), as
applicable. Raw audio is signed little-endian 16-bit mono at 16 kHz. The
[firmware](../voice-pe/archive.h) keeps a 1.5-second rolling buffer in RAM
using the wake detector's input channel and gain. Only detections transmit
that buffer. A bounded queue protects the voice path if the receiver falls
behind. Disconnects, mute, queue overflow or disk failure can lose data.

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

**Privacy and storage.** False triggers can include bystanders. Transcripts,
prompts, entity data and audio are sensitive. Files persist across rebuilds
without an expiry or size cap. Monitor free space, restrict access to exported
copies, and include this directory in backup or deletion decisions. Each mono
PCM track takes 1.92 MB per recorded minute, plus events and reply media.

## Tests

```sh
nix build --no-link .#nixosConfigurations.nixos.config.system.build.voice-archive-tests
```

The tests use the patched Home Assistant package, simulated ESPHome messages,
and synthetic audio. They require no satellite, live home, GPU or downloaded
model weights.
