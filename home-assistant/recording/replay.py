"""Inspect or play a saved interaction without contacting Home Assistant."""

import argparse
from array import array
import asyncio
from collections import Counter
from http.client import HTTPConnection
import json
from pathlib import Path
import re
import subprocess
import sys
import wave

RATE = 16000


def read(directory):
    with (directory / "events.jsonl").open() as stream:
        records = [json.loads(line) for line in stream]
    if (
        not records
        or records[0]["kind"] != "session"
        or records[0]["data"]["schema"] != 1
    ):
        raise ValueError("Unsupported voice archive")
    return records


def check(directory, records):
    sizes = Counter()
    issues = []
    continuous = False
    for row in records:
        data = row["data"]
        if row["kind"] == "detect":
            sizes[data["file"]] = int(data["bytes"])
            if data["action"] == "start" and data.get("continuous") == "1":
                continuous = True
        elif row["kind"] == "idle" and "mic_bytes" in data:
            sizes["microphone.pcm"] = data["mic_bytes"]
        elif row["kind"] == "mic-gap":
            issues.append(f"Microphone gap from byte {data['from']} to {data['to']}")
        elif row["kind"] == "chunk":
            sizes[data["file"]] += data["bytes"]
        elif row["kind"] == "response":
            sizes[data["file"]] += 0
        elif row["kind"] == "incomplete":
            issues.append(f"Incomplete clip {data}")
    if continuous and "microphone.pcm" not in sizes:
        issues.append("Device did not report the final microphone length")
    for name, size in sizes.items():
        if not re.fullmatch(
            r"microphone\.pcm|wake-[0-9a-f]+\.pcm|[0-9]+-(?:input\.pcm|stt\.pcm|reply-[0-9]+\.[a-zA-Z0-9]+)",
            name,
        ):
            raise ValueError("Invalid audio filename")
        path = directory / name
        if (
            not size
            or path.is_symlink()
            or not path.is_file()
            or path.stat().st_size != size
        ):
            issues.append(f"Missing or truncated {name} (expected {size} bytes)")
    if sum(r["kind"] == "configuration" for r in records) != sum(
        r["kind"] == "run-end" for r in records
    ):
        issues.append("Unfinished pipeline run")
    if not any(r["kind"] == "detect" for r in records):
        issues.append("No wake audio from the device")
    if any(r["kind"] == "detect" and r["data"]["action"] == "start" for r in records):
        if not any(r["kind"] == "idle" for r in records):
            issues.append("Device did not report the end of the interaction")
    return issues


def timeline(records):
    """Use device time for playback and interruptions, server time for pipeline stages."""
    origin = None
    for row in records:
        at = row["time"]
        data = row["data"]
        if row["kind"] in ("detect", "play", "idle"):
            if origin is None:
                origin = int(data["ms"])
            at = ((int(data["ms"]) - origin) % 2**32) / 1000
        yield at, row


def render(directory, records, target):
    # Keep the microphone and the speaker separate even during interruptions.
    spans = []
    microphone = directory / "microphone.pcm"
    continuous = microphone.is_file() and not microphone.is_symlink()
    inputs = set()
    playing = {}
    stops = []
    end = 0
    for at, row in timeline(records):
        kind, data, turn = row["kind"], row["data"], row["turn"]
        end = max(end, at)
        if kind == "play":
            playing[turn] = at
        elif kind == "idle":
            stops.append(at)
        elif kind == "detect":
            if data["action"] != "start":
                stops.append(at)
                if continuous:
                    continue
            spans.append((at - int(data["bytes"]) / (RATE * 2), 0, data["file"], turn))
        elif (
            kind == "chunk"
            and not continuous
            and data["file"].endswith("-input.pcm")
            and turn not in inputs
        ):
            inputs.add(turn)
            spans.append((at - data["bytes"] / (RATE * 2), 0, data["file"], turn))
        elif kind == "response":
            spans.append((at, 1, data["file"], turn))
    if continuous:
        spans.append((0, 0, microphone.name, 0))
    if not spans:
        raise ValueError("No audio")
    start = min(0, min(s[0] for s in spans))
    if end - start > 3600:
        raise ValueError("Invalid session duration")
    stereo = array("h", [0]) * (2 * round((end - start) * RATE))
    for at, channel, name, turn in spans:
        path = directory / name
        if not path.is_file() or path.is_symlink():
            continue
        data = path.read_bytes()
        if channel:
            at = playing.get(turn, at)
            # Pipe only the saved bytes into ffmpeg. No network or external files.
            data = subprocess.run(
                [
                    "ffmpeg",
                    "-v",
                    "error",
                    "-protocol_whitelist",
                    "pipe",
                    "-i",
                    "pipe:0",
                    "-ac",
                    "1",
                    "-ar",
                    str(RATE),
                    "-f",
                    "s16le",
                    "pipe:1",
                ],
                input=data,
                stdout=subprocess.PIPE,
                check=True,
            ).stdout
            stop = min((t for t in stops if t >= at), default=None)
            if stop is not None:
                data = data[: 2 * round((stop - at) * RATE)]
        samples = array("h", data)
        offset = 2 * round((at - start) * RATE)
        needed = offset + 2 * len(samples)
        if needed > len(stereo):
            stereo.extend(array("h", [0]) * (needed - len(stereo)))
        stereo[offset + channel : needed : 2] = samples
    with wave.open(target, "wb") as out:
        out.setparams((2, 2, RATE, 0, "NONE", ""))
        out.writeframes(stereo.tobytes())


async def rerun_vad(directory, records):
    """Run HA's own input processing and endpointing, without starting HA."""
    from types import SimpleNamespace
    from homeassistant.components.assist_pipeline.default_pipeline import (
        _DefaultPipelineProcessor,
        VoiceCommandSegmenter,
    )
    from homeassistant.components.assist_pipeline.models import AudioSettings

    results = []
    for config in records:
        if config["kind"] != "configuration":
            continue
        turn = int(config["turn"])
        events = [row for row in records if row["turn"] == turn]
        start = next((r for r in events if r["kind"] == "stt-start"), None)
        if start is None:
            continue
        audio = AudioSettings(**config["data"]["audio"])
        events_out = []
        processor = _DefaultPipelineProcessor(
            SimpleNamespace(
                audio_settings=audio,
                capture_audio=lambda _: None,
                process_event=events_out.append,
            )
        )
        vad = None
        if (
            audio.is_vad_enabled
            and start["data"]["audio_processing"]["requires_external_vad"]
        ):
            vad = VoiceCommandSegmenter(silence_seconds=audio.silence_seconds)
        filename = f"{turn:02}-input.pcm"

        async def source():
            with (directory / filename).open("rb") as f:
                for event in events:
                    if event["kind"] == "chunk" and event["data"]["file"] == filename:
                        yield f.read(event["data"]["bytes"])

        enhance = (
            processor.process_enhance_audio
            if audio.needs_processor
            else processor.process_volume_only
        )
        output = b"".join(
            [
                part
                async for part in processor._speech_to_text_stream(
                    enhance(source()), vad
                )
            ]
        )
        original = directory / f"{turn:02}-stt.pcm"
        results.append(
            {
                "turn": turn,
                "bytes": len(output),
                "matches": original.exists() and output == original.read_bytes(),
                "events": [{"kind": e.type, "data": e.data} for e in events_out],
            }
        )
    if not results:
        raise ValueError("No speech recognition runs")
    return results


def rerun_ollama(records):
    """Compare each recorded request independently. Never execute a returned tool."""
    count = 0
    for index, row in enumerate(records):
        if row["kind"] != "ollama-request":
            continue
        request = row["data"]
        if request["model"].endswith((":cloud", "-cloud")):
            raise ValueError("Cannot replay a cloud model offline")
        count += 1
        expected = []
        for later in records[index + 1 :]:
            if later["kind"] == "ollama-request":
                break
            if later["kind"] == "ollama-response":
                expected.append(later["data"]["message"])
        conn = HTTPConnection("127.0.0.1", 11434, timeout=300)
        try:
            conn.request(
                "POST",
                "/api/chat",
                json.dumps(request),
                {"Content-Type": "application/json"},
            )
            response = conn.getresponse()
            if response.status != 200:
                raise ValueError(f"Local Ollama returned HTTP {response.status}")
            actual = [json.loads(line)["message"] for line in response if line.strip()]
        finally:
            conn.close()

        def combine(messages):
            return {
                "text": "".join(m.get("content") or "" for m in messages),
                "calls": [c for m in messages for c in m.get("tool_calls") or []],
            }

        print(
            json.dumps(
                {
                    "turn": row["turn"],
                    "recorded": combine(expected),
                    "replayed": combine(actual),
                }
            )
        )
    if not count:
        raise ValueError("No Ollama calls in this session")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--wav", metavar="FILE", help="render stereo WAV, or - for stdout"
    )
    mode.add_argument(
        "--vad", action="store_true", help="compare Home Assistant speech segmentation"
    )
    mode.add_argument(
        "--ollama", action="store_true", help="re-run requests against local Ollama"
    )
    mode.add_argument(
        "--events", action="store_true", help="include detailed events and model data"
    )
    args = parser.parse_args()
    records = read(args.directory)
    issues = check(args.directory, records)
    for issue in issues:
        print(issue, file=sys.stderr)
    if args.wav:
        if args.wav == "-":
            render(args.directory, records, sys.stdout.buffer)
        else:
            with open(args.wav, "xb") as output:
                render(args.directory, records, output)
    elif args.vad:
        for result in asyncio.run(rerun_vad(args.directory, records)):
            print(json.dumps(result))
            if not result["matches"]:
                issues.append("Speech processing mismatch")
    elif args.ollama:
        rerun_ollama(records)
    else:
        for at, row in timeline(records):
            if args.events or row["kind"] in {
                "detect",
                "stt-end",
                "intent-end",
                "error",
                "service",
                "play",
                "idle",
                "run-end",
            }:
                print(
                    f"{at:8.3f}  {row['turn']:02}  {row['kind']}  {json.dumps(row['data'])}"
                )
    return int(bool(issues))


if __name__ == "__main__":
    sys.exit(main())
