"""Home Assistant hooks. All session routing happens on the HA event loop."""

import atexit
import base64
from collections import OrderedDict
from contextvars import ContextVar
from dataclasses import dataclass, fields, is_dataclass
from datetime import UTC, datetime
import json
import logging
import os
from pathlib import Path
from queue import Full, Queue
import re
from threading import Thread
import time
from uuid import uuid4

_LOG = logging.getLogger(__name__)
ROOT = os.getenv("VOICE_ARCHIVE_DIR")
current = ContextVar("voice_archive_turn", default=None)
_queue = Queue(maxsize=4096)
_writer = None
_sessions = {}
_clips = OrderedDict()
_streams = OrderedDict()


def _write():
    while (item := _queue.get()) is not None:
        directory, filename, data, gap = item
        try:
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            with (directory / filename).open("ab") as f:
                if gap:
                    # Preserve timing after a dropped frame. Sparse holes read as silence.
                    f.truncate(f.tell() + gap)
                f.write(data)
        except OSError:
            _LOG.exception("Could not write voice recording")
        finally:
            _queue.task_done()


def _shutdown():
    _queue.put(None)
    _writer.join()


def _append(directory, filename, data, gap=0):
    global _writer
    if _writer is None:
        _writer = Thread(target=_write, name="voice-archive", daemon=True)
        _writer.start()
        atexit.register(_shutdown)
    try:
        _queue.put_nowait((directory, filename, data, gap))
    except Full:
        _LOG.error("Voice archive queue full, dropped %s", filename)


def _encode(obj):
    if hasattr(obj, "model_dump"):
        return obj.model_dump(mode="json", exclude_none=True)
    if hasattr(obj, "as_dict"):
        return obj.as_dict()
    if is_dataclass(obj):
        return {f.name: getattr(obj, f.name) for f in fields(obj)}
    if isinstance(obj, (set, frozenset)):
        return sorted(obj)
    return str(obj)


class Session:
    def __init__(self, device):
        self.started = time.monotonic()
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S.%fZ")
        self.path = Path(ROOT) / f"{stamp}-{uuid4().hex[:10]}"
        self.turn = 0
        self.follow_up = False
        self.last = self.started
        self.conversation = None
        self.mic_offset = 0
        self.mic_end = None
        self.log(
            "session",
            {
                "device": device,
                "schema": 1,
                "pcm": "s16le/16000/mono",
                "build": os.getenv("VOICE_ARCHIVE_BUILD"),
            },
        )

    def log(self, kind, data, turn=0):
        try:
            record = {
                "time": time.monotonic() - self.started,
                "turn": turn,
                "kind": kind,
                "data": data,
            }
            line = json.dumps(record, default=_encode, ensure_ascii=False)
            _append(self.path, "events.jsonl", (line + "\n").encode())
        except Exception:
            _LOG.exception("Could not archive %s", kind)


@dataclass
class Turn:
    session: Session
    number: int
    replies: int = 0
    active: bool = True

    def log(self, kind, data):
        self.session.log(kind, data, self.number)

    def audio(self, name, data):
        filename = f"{self.number:02}-{name}"
        _append(self.session.path, filename, bytes(data))
        self.log("chunk", {"file": filename, "bytes": len(data)})


def receive(device, fields):
    """Consume private ESPHome frames, keeping late audio tied to its detection."""
    if not ROOT or not device:
        return
    try:
        kind = fields["kind"]
        session = _sessions.get(device)
        if kind in ("idle", "play"):
            if session:
                data = {"ms": int(fields["ms"])}
                if kind == "idle" and "mic_bytes" in fields:
                    key = device, int(fields["id"])
                    if _streams.get(key) is not session:
                        return
                    data["mic_bytes"] = session.mic_end = int(fields["mic_bytes"])
                    if session.mic_offset >= session.mic_end:
                        del _streams[key]
                session.log(kind, data, session.turn)
                if kind == "idle":
                    del _sessions[device]
            return

        key = device, int(fields["id"])
        if kind == "detect":
            action = fields["action"]
            if action not in ("start", "timer", "announcement", "interrupt"):
                raise ValueError("Unknown wake action")
            size = int(fields["bytes"])
            if not 0 <= size <= 48000 or size % 2:
                raise ValueError("Invalid clip size")
            if action == "start" or not session:
                session = Session(device)
                if action == "start":
                    _sessions[device] = session
                    if fields.get("continuous") == "1":
                        _streams[key] = session
                        if len(_streams) > 32:
                            _streams.popitem(last=False)
            # Only locally generated names are used for filesystem access.
            filename = f"wake-{uuid4().hex[:10]}.pcm"
            session.log("detect", {**fields, "file": filename}, session.turn)
            if size:
                _clips[key] = session, filename, size, bytearray()
                if len(_clips) > 32:
                    _, (old, name, _, _) = _clips.popitem(last=False)
                    old.log("incomplete", name)
            return

        if kind == "mic" and key in _streams:
            # The last packets may arrive after idle or even the next detection.
            session = _streams[key]
            offset = int(fields["offset"])
            chunk = base64.b64decode(fields["pcm"], validate=True)
            end = offset + len(chunk)
            if (
                not 0 < len(chunk) <= 1536
                or offset % 2
                or end % 2
                or offset < session.mic_offset
                or offset - session.mic_offset > 3600 * 32000
                or (session.mic_end is not None and end > session.mic_end)
            ):
                raise ValueError("Invalid microphone frame")
            if offset != session.mic_offset:
                session.log("mic-gap", {"from": session.mic_offset, "to": offset})
            _append(session.path, "microphone.pcm", chunk, offset - session.mic_offset)
            session.mic_offset = end
            if end == session.mic_end:
                del _streams[key]
            return

        if kind == "audio" and key in _clips:
            session, name, size, buf = _clips[key]
            chunk = base64.b64decode(fields["pcm"], validate=True)
            if int(fields["offset"]) != len(buf) or not 0 < len(chunk) <= min(
                1536, size - len(buf)
            ):
                del _clips[key]
                session.log("incomplete", name)
                return
            buf.extend(chunk)
            if len(buf) == size:
                del _clips[key]
                _append(session.path, name, bytes(buf))
    except Exception:
        _LOG.exception("Invalid voice archive frame")


def begin(run, request):
    """One activation can span several runs. Ignore unrelated button/UI uses."""
    turn = None
    try:
        device = request.device_id
        if ROOT and device and request.satellite_id and request.stt_stream is not None:
            conversation = request.session.conversation_id
            session = _sessions.get(device)
            # ESPHome can repeat the initial phrase on automatic follow-ups.
            continuing = (
                session
                and session.follow_up
                and session.conversation == conversation
                and time.monotonic() - session.last < 300
            )
            if request.wake_word_phrase and not continuing:
                # Also keep the server-side part when using unmodified firmware.
                if (
                    not session
                    or session.turn
                    or time.monotonic() - session.started > 10
                ):
                    session = _sessions[device] = Session(device)
            elif not continuing:
                session = None
            if session:
                session.turn += 1
                session.conversation = conversation
                session.follow_up = False
                turn = Turn(session, session.turn)
                turn.log(
                    "configuration",
                    {
                        "pipeline": run.pipeline,
                        "audio": run.audio_settings,
                        "wake_word": request.wake_word_phrase,
                        "run": run.id,
                        "satellite": request.satellite_id,
                        "conversation": conversation,
                    },
                )
                from homeassistant.components.homeassistant.exposed_entities import (
                    DATA_EXPOSED_ENTITIES,
                )

                exposure = run.hass.data[DATA_EXPOSED_ENTITIES]
                turn.log(
                    "states",
                    {
                        s.entity_id: {"state": s.state, "name": s.name}
                        for s in run.hass.states.async_all()
                        if exposure.async_get_should_expose("conversation", s.entity_id)
                    },
                )
    except Exception:
        _LOG.exception("Could not capture Assist configuration")
    return current.set(turn)


def finish(token):
    if turn := current.get():
        turn.session.last = time.monotonic()
        turn.active = False
    current.reset(token)


def event(kind, data):
    if (turn := current.get()) and turn.active:
        turn.log(kind, data)


def pipeline_event(item):
    if turn := current.get():
        data = item.data
        if item.type == "intent-end" and data:
            turn.session.follow_up = (data.get("intent_output") or {}).get(
                "continue_conversation", False
            )
        if data and "tts_output" in data and data["tts_output"]:
            # Never store the bearer URL for a TTS stream.
            data = {
                **data,
                "tts_output": {
                    k: v
                    for k, v in data["tts_output"].items()
                    if k not in ("url", "token", "media_id")
                },
            }
        turn.log(item.type, data)


def audio(name, chunk):
    if (turn := current.get()) and turn.active:
        turn.audio(name, chunk)


async def reply(stream, chunks):
    """Tee the actual media response, including cache hits and overrides."""
    turn = getattr(stream, "archive_turn", None)
    if turn:
        turn.replies += 1
        ext = (
            stream.extension
            if re.fullmatch("[a-zA-Z0-9]{1,8}", stream.extension)
            else "bin"
        )
        name = f"reply-{turn.replies}.{ext}"
        turn.log(
            "response",
            {
                "file": f"{turn.number:02}-{name}",
                "engine": stream.engine,
                "options": stream.options,
                "mime": stream.content_type,
            },
        )
    async for chunk in chunks:
        if turn:
            turn.audio(name, chunk)
        yield chunk


async def chat(client, **request):
    if not current.get():
        return await client.chat(**request)
    event("ollama-request", request)
    result = await client.chat(**request)

    async def responses():
        async for part in result:
            event("ollama-response", part)
            yield part

    return responses()
