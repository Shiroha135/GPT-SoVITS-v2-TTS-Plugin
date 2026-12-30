import asyncio
import base64
import io
import os
import re
import tempfile
import time
import tomllib
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from aiohttp import web
from aiohttp.test_utils import TestServer

import plugin


def short_wav():
    data = io.BytesIO()
    with wave.open(data, "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", ""))
        wav.writeframes(bytes(640))
    return data.getvalue()


class TTSTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.audio = short_wav()
        self.requests = []
        self.responses = []
        app = web.Application()
        app.router.add_post("/{tail:.*}", self.respond)
        self.server = TestServer(app)
        await self.server.start_server()
        self.addAsyncCleanup(self.server.close)

        self.bot = plugin.create_plugin()
        self.bot._cache_dir = self.directory
        self.ctx = SimpleNamespace(
            logger=Mock(),
            llm=SimpleNamespace(generate=AsyncMock()),
            send=SimpleNamespace(custom=AsyncMock(return_value=True), text=AsyncMock()),
        )
        self.bot._set_context(self.ctx)
        self.config = tomllib.loads(Path(plugin.__file__).with_name("config.toml").read_text(encoding="utf8"))
        self.config["vits"].update(
            api_url=str(self.server.make_url("/")),
            ref_audio_path="/server/voice.wav",
            prompt_text="参考文本",
            auto_language_rewrite=False,
        )
        self.bot.set_plugin_config(self.config)
        await self.bot.on_load()
        self.addAsyncCleanup(self.bot.on_unload)

    async def respond(self, request):
        self.requests.append((request.path, await request.json()))
        if self.responses:
            return self.responses.pop(0)
        return web.Response(body=self.audio, content_type="audio/wav")

    def pattern(self, name):
        return next(c["metadata"]["command_pattern"] for c in self.bot.get_components() if c["name"] == name)

    async def test_command_to_voice(self):
        groups = re.fullmatch(self.pattern("vits_tts_command"), "/vits 初雪 2").groupdict()
        ok, _, _ = await self.bot.handle_vits_command("test", matched_groups=groups)
        self.assertTrue(ok)
        self.assertEqual(len(self.requests), 1)
        payload = self.requests[0][1]
        self.assertEqual(payload["text"], "初雪")
        self.assertEqual(payload["speaker_id"], 2)
        self.assertEqual(payload["prompt_text"], "参考文本")
        self.assertEqual(payload["ref_audio_path"], "/server/voice.wav")
        self.ctx.llm.generate.assert_not_awaited()
        kind, encoded, stream = self.ctx.send.custom.await_args.args
        self.assertEqual((kind, stream), ("voice", "test"))
        self.assertEqual(base64.b64decode(encoded), self.audio)
        self.assertEqual(next(self.directory.glob("vits_*.wav")).read_bytes(), self.audio)

    async def test_root_404_and_retry_current_endpoint(self):
        self.responses.extend([web.Response(status=404), web.Response(status=503)])
        self.assertEqual(await self.bot.synthesize_voice("你好"), self.audio)
        self.assertEqual([path for path, _ in self.requests], ["/", "/tts", "/tts"])

    async def test_permanent_errors_do_not_retry(self):
        for response in [
            web.Response(status=400),
            web.Response(status=422),
            web.Response(status=403),
            web.Response(text="not audio"),
            web.json_response({"error": "private text"}),
            web.Response(body=b""),
            web.Response(body=b'{"error":"bad"}', content_type="application/octet-stream"),
        ]:
            with self.subTest(status=response.status, mime=response.content_type):
                self.requests.clear()
                self.responses.append(response)
                ok, _ = await self.bot.handle_vits_action("test", "private text")
                self.assertFalse(ok)
                self.assertEqual(len(self.requests), 1)
        self.ctx.send.custom.assert_not_awaited()
        self.assertNotIn("private text", str(self.ctx.logger.mock_calls))

    async def test_explicit_path_does_not_switch(self):
        self.config["vits"].update(api_url=str(self.server.make_url("/tts")))
        self.bot.set_plugin_config(self.config)
        self.responses.append(web.Response(status=404))
        self.assertIsNone(await self.bot.synthesize_voice("请求"))
        self.assertEqual([p for p, _ in self.requests], ["/tts"])

    async def test_custom_keywords_are_literal(self):
        self.config["vits"]["keyword_trigger_phrases"] = "读，读+一下,读+一下"
        self.bot.set_plugin_config(self.config)
        pattern = self.pattern("vits_keyword_command")
        self.assertIsNone(re.search(pattern, "/vits 读+一下"))
        self.assertIsNone(re.search(pattern, "说一句"))
        self.assertEqual(re.search(pattern, "请读+一下你好").group("phrase"), "读+一下")
        ok, _, _ = await self.bot.handle_vits_keyword_command("请读+一下：下雪了！", "test")
        self.assertTrue(ok)
        self.assertEqual(self.requests[0][1]["text"], "下雪了！")

    async def test_keyword_payload(self):
        parse = self.bot._extract_keyword_tts_text
        self.assertEqual(parse("再说一句嘛"), self.config["vits"]["keyword_default_text"])
        self.assertEqual(parse("请朗读这段话：说一句你好"), "说一句你好")
        self.assertEqual(parse("用语音说下雪了"), "下雪了")
        self.assertIsNone(parse("/vits 朗读你好"))

    async def test_switches(self):
        self.config["components"].update(mode_command_enabled=False, command_enabled=False, action_enabled=False)
        self.bot.set_plugin_config(self.config)
        self.assertFalse((await self.bot.handle_vits_mode_command("test"))[2])
        self.assertFalse((await self.bot.handle_vits_command("test", matched_groups={"text": "test"}))[0])
        self.assertFalse((await self.bot.handle_vits_keyword_command("朗读你好", "test"))[2])
        self.assertFalse((await self.bot.handle_vits_action("test", "你好"))[0])
        self.assertIsNone(re.search(self.pattern("vits_keyword_command"), "朗读你好"))
        self.assertFalse(self.requests)
        self.ctx.send.text.assert_not_awaited()

    async def test_language_rewrite_bounds_and_failure(self):
        self.config["vits"].update(auto_language_rewrite=True, language="jp", max_text_length=3)
        self.bot.set_plugin_config(self.config)
        self.ctx.llm.generate.return_value = {"success": False, "error": "failed"}
        self.assertIsNone(await self.bot.synthesize_voice("测试"))
        self.assertFalse(self.requests)
        self.ctx.llm.generate.return_value = {"success": True, "response": "「こんにちは」"}
        await self.bot.synthesize_voice("你好呀不应发出")
        self.assertNotIn("不应发出", self.ctx.llm.generate.await_args.args[0])
        self.assertEqual(self.requests[0][1]["text"], "こんに")
        self.assertEqual(self.requests[0][1]["text_lang"], "ja")

    async def test_invalid_config_stops_before_model(self):
        for changes in [{"default_voice_id": "oops"}, {"ref_audio_path": ""}, {"api_url": "file:///tmp"}]:
            cfg = dict(self.config["vits"], auto_language_rewrite=True, **changes)
            self.bot.set_plugin_config(dict(self.config, vits=cfg))
            self.assertIsNone(await self.bot.synthesize_voice("test"))
        self.ctx.llm.generate.assert_not_awaited()
        self.assertFalse(self.requests)

    async def test_cache_lifetime_limit_and_cleanup(self):
        other = self.directory / "reference.wav"
        other.write_bytes(self.audio)
        self.config["cache"].update(max_size_mb=1, expire_minutes=5)
        self.bot.set_plugin_config(self.config)
        for i, age in enumerate([900, 100, 1]):
            path = self.directory / f"vits_{i:08x}.wav"
            path.write_bytes(bytes(600000))
            os.utime(path, (time.time() - age,) * 2)
        await self.bot.clean_cache_task()
        self.assertEqual([f.name for f in self.directory.glob("vits_*")], ["vits_00000002.wav"])
        await self.bot.handle_vits_clean_command("test")
        self.assertEqual(list(self.directory.iterdir()), [other])

    async def test_concurrent_send_without_cache(self):
        self.config["cache"]["max_size_mb"] = 0
        self.bot.set_plugin_config(self.config)
        results = await asyncio.gather(*(self.bot.handle_vits_action("test", str(i)) for i in range(4)))
        self.assertTrue(all(ok for ok, _ in results))
        self.assertEqual(self.ctx.send.custom.await_count, 4)
        self.assertFalse(list(self.directory.iterdir()))

    async def test_remember_tts_path_until_config_reload(self):
        self.responses.append(web.Response(status=404))
        await self.bot.synthesize_voice("一")
        await self.bot.synthesize_voice("二")
        session = self.bot._session
        await self.bot.on_config_update(plugin.CONFIG_RELOAD_SCOPE_SELF, self.config, "3.2.0")
        self.assertTrue(session.closed)
        await self.bot.synthesize_voice("三")
        self.assertEqual([p for p, _ in self.requests], ["/", "/tts", "/tts", "/"])

    async def test_cache_failure_does_not_resend_voice(self):
        self.bot._cache_dir = self.directory / "file"
        self.bot._cache_dir.write_text("keep", encoding="utf8")
        ok, _ = await self.bot.handle_vits_action("test", "你好")
        self.assertTrue(ok)
        self.ctx.send.custom.assert_awaited_once()
        self.ctx.logger.error.assert_called_once()
        self.assertFalse((await self.bot.handle_vits_clean_command("test"))[0])

    async def test_failed_send_is_not_cached(self):
        self.ctx.send.custom.return_value = False
        ok, _ = await self.bot.handle_vits_action("test", "你好")
        self.assertFalse(ok)
        self.assertFalse(list(self.directory.iterdir()))

    async def test_multiline_and_zero_speaker(self):
        self.config["vits"]["default_voice_id"] = "5"
        self.bot.set_plugin_config(self.config)
        groups = re.fullmatch(self.pattern("vits_tts_command"), "/vits 初雪\n樱花 0  ").groupdict()
        self.assertEqual(groups, {"text": "初雪\n樱花", "voice_id": "0"})
        await self.bot.handle_vits_action("test", "你好", voice_id=0)
        self.assertEqual(self.requests[0][1]["speaker_id"], 0)

    async def test_model_failure_policy(self):
        self.config["vits"].update(auto_language_rewrite=True, block_on_language_rewrite_failure=False)
        self.bot.set_plugin_config(self.config)
        self.ctx.llm.generate.side_effect = RuntimeError("not available")
        self.assertEqual(await self.bot.synthesize_voice("保持原文"), self.audio)
        self.assertEqual(self.requests[0][1]["text"], "保持原文")

    async def test_send_permission_error(self):
        self.ctx.send.custom.side_effect = PermissionError("no access")
        ok, _ = await self.bot.handle_vits_action("test", "你好")
        self.assertFalse(ok)
        self.ctx.send.custom.assert_awaited_once()
        self.assertEqual(len(self.requests), 1)
        self.assertFalse(list(self.directory.iterdir()))
