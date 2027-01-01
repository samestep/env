"""Integration tests using the patched HA package. No hardware or model downloads."""

import asyncio
import base64
import io
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock, patch
import wave

from homeassistant import voice_archive as archive
from homeassistant.components.assist_pipeline.const import DATA_CONFIG
from homeassistant.components.assist_pipeline.models import PipelineEvent, PipelineStage
from homeassistant.components.assist_pipeline.run import PipelineInput, PipelineRun
from homeassistant.components.assist_pipeline.runtime import (
    KEY_ASSIST_PIPELINE,
    PipelineData,
)
from homeassistant.components.esphome.assist_satellite import EsphomeAssistSatellite
from homeassistant.components.esphome.manager import ESPHomeManager
from homeassistant.components.homeassistant.exposed_entities import (
    DATA_EXPOSED_ENTITIES,
)
from homeassistant.components.tts import ResultStream
from homeassistant.components.wyoming import stt
from wyoming.asr import Transcript
import replay


async def chunks(*parts):
    for part in parts:
        yield part


def frame(device, kind, **data):
    manager = NS(hass=None, entry_data=NS(main_device_entry_id=device))
    ESPHomeManager.async_on_service_call(
        manager,
        NS(is_event=True, service="esphome.voice_archive", data={"kind": kind, **data}),
    )


def trigger(
    device, action="start", serial="1", pcm=b"\x01\x00" * 1600, ms=1000, **extra
):
    frame(
        device,
        "detect",
        action=action,
        id=serial,
        bytes=str(len(pcm)),
        ms=str(ms),
        **extra,
    )
    for i in range(0, len(pcm), 1536):
        frame(
            device,
            "audio",
            id=serial,
            offset=str(i),
            pcm=base64.b64encode(pcm[i : i + 1536]).decode(),
        )


def microphone(serial, offset, data):
    for i in range(0, len(data), 1536):
        frame(
            "a",
            "mic",
            id=serial,
            offset=str(offset + i),
            pcm=base64.b64encode(data[i : i + 1536]).decode(),
        )


class ArchiveTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.enterContext(patch.object(archive, "ROOT", str(self.root)))
        self.enterContext(patch.object(archive, "_sessions", {}))
        self.enterContext(patch.object(archive, "_clips", {}))
        self.enterContext(patch.object(archive, "_streams", {}))
        self.addCleanup(archive._queue.join)

    async def run_turn(self, device, pcm, follow_up=False, word="Hey Jarvis"):
        queue = asyncio.Queue()
        queue.put_nowait(pcm)
        queue.put_nowait(None)
        stream = EsphomeAssistSatellite._wrap_audio_stream(NS(_audio_queue=queue))
        hass = NS(
            data={
                KEY_ASSIST_PIPELINE: PipelineData(Mock()),
                DATA_CONFIG: {},
                DATA_EXPOSED_ENTITIES: Mock(),
            },
            states=NS(async_all=lambda: []),
        )
        run = PipelineRun(
            hass,
            Mock(),
            NS(id="p", language="en"),
            PipelineStage.STT,
            PipelineStage.TTS,
            lambda _: None,
        )
        response = NS(
            token="secret",
            url="/secret",
            content_type="audio/wav",
            options={},
            engine="kokoro",
            extension="wav",
        )

        async def execute(request):
            client = NS(write_event=AsyncMock())
            await asyncio.create_task(
                stt._async_upload_audio(client, request.stt_stream)
            )
            run.process_event(
                PipelineEvent(
                    "intent-end",
                    {"intent_output": {"continue_conversation": follow_up}},
                )
            )
            async for _ in await archive.chat(
                NS(chat=AsyncMock(return_value=chunks({"message": {"content": "OK"}}))),
                model="local",
                stream=True,
            ):
                pass

        run._processor = NS(
            response_audio=response,
            supports_streaming_response=True,
            async_execute=execute,
        )
        await PipelineInput(
            run=run,
            session=NS(conversation_id="c"),
            device_id=device,
            satellite_id="satellite",
            stt_stream=stream,
            wake_word_phrase=word,
        ).execute()
        self.assertIsNone(archive.current.get())
        return response

    async def test_pipeline(self):
        trigger("a")
        trigger("b")
        a, _ = await asyncio.gather(
            self.run_turn("a", b"aa", True), self.run_turn("b", b"bb")
        )

        session = archive._sessions["a"]
        other = archive._sessions["b"]
        # The speaker fetches the response in another task after run-end.
        buf = io.BytesIO()
        with wave.open(buf, "wb") as f:
            f.setparams((1, 2, 16000, 0, "NONE", ""))
            f.writeframes(b"\x01\x00" * 16000)
        wav = buf.getvalue()
        a._archive_stream_result = lambda: chunks(wav[:24], wav[24:])
        self.assertEqual(
            b"".join([c async for c in ResultStream.async_stream_result(a)]), wav
        )
        frame("a", "play", ms="1100")
        await self.run_turn("a", b"cc")
        trigger("a", "interrupt", "2", ms=1500)
        frame("a", "idle", ms="1501")
        archive._queue.join()
        self.assertEqual((session.path / "01-input.pcm").read_bytes(), b"aa")
        self.assertEqual((session.path / "02-stt.pcm").read_bytes(), b"cc")
        self.assertEqual((other.path / "01-stt.pcm").read_bytes(), b"bb")
        self.assertEqual((session.path / "01-reply-1.wav").read_bytes(), wav)
        self.assertEqual(len(list(session.path.glob("wake-*.pcm"))), 2)
        rows = replay.read(session.path)
        self.assertNotIn("secret", str(rows))
        self.assertIn("ollama-response", [row["kind"] for row in rows])
        self.assertEqual(replay.check(session.path, rows), [])
        rendered = io.BytesIO()
        replay.render(session.path, rows, rendered)
        with wave.open(io.BytesIO(rendered.getvalue())) as f:
            self.assertEqual(f.getnchannels(), 2)
            self.assertLess(f.getnframes(), 16000)  # interruption truncated playback

    def test_receiver_handshake(self):
        manager = NS(cli=Mock())
        ESPHomeManager.async_on_state_subscription(
            manager, "sensor.voice_archive_protocol"
        )
        manager.cli.send_home_assistant_state.assert_called_once_with(
            "sensor.voice_archive_protocol", None, "voice-archive-v1"
        )
        ESPHomeManager.async_on_state_subscription(
            manager, "sensor.voice_archive_protocol_v2"
        )
        manager.cli.send_home_assistant_state.assert_called_with(
            "sensor.voice_archive_protocol_v2", None, "voice-archive-v2"
        )

    async def test_continuous_interaction(self):
        wake = b"ww" * 24000
        trigger("a", pcm=wake, continuous="1")
        first = archive._sessions["a"].path
        await self.run_turn("a", b"aa", True)
        frame("a", "play", ms="1100")
        # An unsuccessful interruption far outside the next wake clip.
        mic = bytes(6400) + b"mm" * 1600 + bytes(86400)
        microphone("1", 0, mic[:-2])
        await self.run_turn("a", b"bb")
        trigger("a", "interrupt", "2", ms=3900)
        frame("a", "idle", id="1", ms="4000", mic_bytes=str(len(mic)))
        trigger("a", serial="3", continuous="1")
        second = archive._sessions["a"].path
        microphone("1", len(mic) - 2, mic[-2:])
        microphone("1", len(mic), b"xx")  # after idle
        microphone("3", 0, b"cc")
        frame("a", "idle", id="3", ms="1001", mic_bytes="2")
        archive._queue.join()
        self.assertEqual((first / "microphone.pcm").read_bytes(), mic)
        self.assertEqual((second / "microphone.pcm").read_bytes(), b"cc")
        self.assertEqual((first / "02-input.pcm").read_bytes(), b"bb")
        self.assertFalse(archive._streams)
        rows = replay.read(first)
        self.assertEqual(replay.check(first, rows), [])
        rendered = io.BytesIO()
        replay.render(first, rows, rendered)
        with wave.open(io.BytesIO(rendered.getvalue())) as f:
            left = memoryview(f.readframes(f.getnframes())).cast("h")[::2]
            self.assertEqual(left.tobytes(), wake + mic)

    def test_microphone_loss(self):
        trigger("a", continuous="1")
        directory = archive._sessions["a"].path
        microphone("1", 0, b"aa")
        microphone("1", 6, b"bb")
        frame("a", "idle", id="1", ms="1100", mic_bytes="10")
        archive._queue.join()
        self.assertEqual(
            (directory / "microphone.pcm").read_bytes(), b"aa" + bytes(4) + b"bb"
        )
        issues = replay.check(directory, replay.read(directory))
        self.assertIn("Microphone gap from byte 2 to 6", issues)
        self.assertTrue(any("truncated microphone.pcm" in issue for issue in issues))

    def test_ollama_replay_never_executes_tools(self):
        request = {"model": "example", "stream": True, "messages": []}
        with (
            patch.object(replay, "HTTPConnection") as connection,
            patch("builtins.print"),
        ):
            response = connection.return_value.getresponse.return_value
            response.status = 200
            response.__iter__.return_value = [
                b'{"message":{"tool_calls":[{"function":{"name":"TurnOn"}}]}}'
            ]
            replay.rerun_ollama(
                [{"turn": 1, "kind": "ollama-request", "data": request}]
            )
            connection.assert_called_once_with("127.0.0.1", 11434, timeout=300)
            connection.return_value.request.assert_called_once()
            self.assertEqual(
                connection.return_value.request.call_args.args[:2],
                ("POST", "/api/chat"),
            )

    async def test_no_activation(self):
        await self.run_turn("a", b"aa", word=None)
        archive._queue.join()
        self.assertFalse(list(self.root.iterdir()))

    async def test_partial_and_late_packets(self):
        frame("a", "detect", action="start", id="1", bytes="4", ms="700")
        first = archive._sessions["a"]
        frame("a", "idle", ms="710")
        trigger("a", serial="2")
        frame("a", "audio", id="1", offset="0", pcm="YWJjZA==")
        frame("a", "detect", action="interrupt", id="3", bytes="4", ms="1500")
        frame("a", "audio", id="3", offset="2", pcm="YWJjZA==")
        frame("a", "idle", ms="1600")
        archive._queue.join()
        (name,) = first.path.glob("wake-*.pcm")
        self.assertEqual(name.read_bytes(), b"abcd")
        self.assertEqual(replay.check(first.path, replay.read(first.path)), [])
        (second,) = set(self.root.iterdir()) - {first.path}
        self.assertTrue(replay.check(second, replay.read(second)))

    async def test_vad(self):
        pcm = bytes(3200)
        (self.root / "01-input.pcm").write_bytes(pcm)
        expected = self.root / "01-stt.pcm"
        expected.write_bytes(pcm)
        rows = [
            {"turn": 1, "kind": kind, "data": data}
            for kind, data in [
                ("configuration", {"audio": {"is_vad_enabled": True}}),
                ("stt-start", {"audio_processing": {"requires_external_vad": True}}),
                ("chunk", {"file": "01-input.pcm", "bytes": 100}),
                ("chunk", {"file": "01-input.pcm", "bytes": 3100}),
            ]
        ]
        (result,) = await replay.rerun_vad(self.root, rows)
        self.assertTrue(result["matches"])
        expected.write_bytes(b"xx")
        (result,) = await replay.rerun_vad(self.root, rows)
        self.assertFalse(result["matches"])

    async def test_wyoming_trace(self):
        result = Transcript(text="Hi").event()
        result.data["voice_archive"] = {"names": ["lamp"]}
        with patch.object(archive, "event") as record:
            await stt._async_receive_result(
                NS(read_event=AsyncMock(return_value=result))
            )
            record.assert_called_once_with("recognition", {"names": ["lamp"]})


if __name__ == "__main__":
    unittest.main()
