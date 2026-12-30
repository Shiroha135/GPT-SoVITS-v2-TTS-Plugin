import asyncio
import base64
import re
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import aiohttp
from maibot_sdk import (
    CONFIG_RELOAD_SCOPE_SELF,
    Action,
    Command,
    Field,
    MaiBotPlugin,
    PluginConfigBase,
)
from maibot_sdk.types import ActivationType


class PluginSectionConfig(PluginConfigBase):
    __ui_label__ = "插件"
    __ui_icon__ = "package"
    __ui_order__ = 0

    config_version: str = Field(default="3.2.0", description="配置版本")
    enabled: bool = Field(default=True, description="是否启用插件")


class ComponentsConfig(PluginConfigBase):
    __ui_label__ = "组件"
    __ui_icon__ = "sliders-horizontal"
    __ui_order__ = 1

    action_enabled: bool = Field(default=True, description="启用 Action 和显式关键词触发")
    command_enabled: bool = Field(default=True, description="是否启用 /vits 命令")
    mode_command_enabled: bool = Field(default=True, description="启用 /vitsmode 迁移提示")


class VitsConfig(PluginConfigBase):
    __ui_label__ = "GPT-SoVITS"
    __ui_icon__ = "volume-2"
    __ui_order__ = 2

    api_url: str = Field(default="http://localhost:9880/", description="GPT-SoVITS API 地址")
    default_voice_id: str = Field(default="0", description="默认音色 ID")
    language: str = Field(default="zh", description="文本与参考音频语言")
    ref_audio_path: str = Field(default="", description="参考音频绝对路径")
    prompt_text: str = Field(default="", description="参考音频文本")
    timeout: int = Field(default=60, description="请求超时时间（秒）")
    max_text_length: int = Field(default=500, description="单次合成最大文本长度")
    retry_count: int = Field(default=2, description="单次合成最多尝试次数（含首次）")
    audio_format: str = Field(default="wav", description="音频缓存扩展名")
    auto_language_rewrite: bool = Field(default=True, description="发送到 TTS 前按 language 自动改写语言")
    language_rewrite_model: str = Field(default="utils", description="语言改写使用的模型任务")
    block_on_language_rewrite_failure: bool = Field(default=True, description="语言改写失败时阻止继续合成")
    keyword_trigger_enabled: bool = Field(default=True, description="是否启用显式关键词直触发")
    keyword_trigger_phrases: str = Field(
        default="再发一句语音,再来一句语音,发语音,发一句语音,来句语音,来一句语音,再说一句,再说句话,说句话,说一句,念一句,朗读,念出来,用语音说,语音说",
        description="逗号分隔的显式触发关键词",
    )
    keyword_default_text: str = Field(
        default="行吧，就再说一句。测试到这里差不多了。", description="只有触发词没有朗读内容时使用的默认文本"
    )


class CacheConfig(PluginConfigBase):
    __ui_label__ = "缓存"
    __ui_icon__ = "database"
    __ui_order__ = 3

    expire_minutes: int = Field(default=30, description="缓存保留时间（分钟）")
    max_size_mb: int = Field(default=100, description="缓存最大容量（MB）")


class GPTSoVITSConfig(PluginConfigBase):
    plugin: PluginSectionConfig = Field(default_factory=PluginSectionConfig)
    components: ComponentsConfig = Field(default_factory=ComponentsConfig)
    vits: VitsConfig = Field(default_factory=VitsConfig)
    cache: CacheConfig = Field(default_factory=CacheConfig)


class GPTSoVITSV2TTSPlugin(MaiBotPlugin):
    config_model = GPTSoVITSConfig

    def __init__(self) -> None:
        super().__init__()
        self._session: aiohttp.ClientSession | None = None
        self._cache_dir = Path(__file__).resolve().with_name("tts_audio_cache")
        self._cache_lock = asyncio.Lock()
        self._tts_endpoint: str | None = None

    def get_components(self) -> list[dict[str, Any]]:
        components = super().get_components()
        for component in components:
            if component["name"] == "vits_keyword_command":
                component["metadata"]["command_pattern"] = self._keyword_pattern()
        return components

    def _keyword_pattern(self) -> str:
        config = self.get_plugin_config_data() or self.build_default_config()
        vits = config["vits"]
        if not (
            config["plugin"]["enabled"] and config["components"]["action_enabled"] and vits["keyword_trigger_enabled"]
        ):
            return r"(?!)"
        phrases = {item.strip() for item in re.split(r"[,，\n]+", vits["keyword_trigger_phrases"]) if item.strip()}
        if not phrases:
            return r"(?!)"
        choices = "|".join(re.escape(item) for item in sorted(phrases, key=lambda item: (-len(item), item)))
        return rf"(?is)^(?!\s*/).*?(?P<phrase>{choices}).*$"

    async def on_load(self) -> None:
        if self.config.plugin.enabled:
            await self._ensure_session()
        self.ctx.logger.info("GPT-SoVITS TTS 插件加载完成")

    async def on_unload(self) -> None:
        await self._close_session()
        self.ctx.logger.info("GPT-SoVITS TTS 插件已卸载")

    async def on_config_update(self, scope: str, config_data: dict[str, object], version: str) -> None:
        del config_data, version
        if scope == CONFIG_RELOAD_SCOPE_SELF:
            await self._close_session()
            self._tts_endpoint = None
            if self.config.plugin.enabled:
                await self._ensure_session()

    @Action(
        "vits_tts_action",
        description="使用 GPT-SoVITS 语音合成将文本转换为语音发送",
        activation_type=ActivationType.KEYWORD,
        activation_keywords=["语音", "说话", "朗读", "念出来", "用语音说", "vits", "tts"],
        action_parameters={
            "text": "需要朗读的文本内容。优先按插件 config.toml 中 vits.language 指定的语言组织原句，例如 language=ja 时应传入自然日语。",
            "voice_id": "音色 ID，可选",
        },
        action_require=["用户明确要求语音、朗读、念出文本时使用", "待朗读文本应尽量使用 TTS 配置的目标语言"],
        associated_types=["text"],
    )
    async def handle_vits_action(self, stream_id: str = "", text: str = "", voice_id: str = "", **kwargs: Any):
        del kwargs
        if not self.config.components.action_enabled:
            return False, "关键词语音触发未启用"
        success, message, _ = await self._synthesize_and_send(
            text=text,
            stream_id=stream_id,
            voice_id=voice_id,
        )
        return success, message

    @Command(
        "vits_tts_command",
        description="手动语音合成",
        pattern=r"(?s)^/vits\s+(?P<text>.+?)(?:\s+(?P<voice_id>\d+))?\s*$",
    )
    async def handle_vits_command(self, stream_id: str = "", **kwargs: Any):
        if not self.config.plugin.enabled or not self.config.components.command_enabled:
            return False, "/vits 命令未启用", True

        matched_groups = kwargs.get("matched_groups")
        if not isinstance(matched_groups, dict):
            matched_groups = {}

        text = str(matched_groups.get("text") or "").strip()
        voice_id = str(matched_groups.get("voice_id") or "").strip() or None
        return await self._synthesize_and_send(text=text, stream_id=stream_id, voice_id=voice_id)

    @Command(
        "vits_keyword_command",
        description="显式关键词直接触发语音",
        pattern=r"(?!)",
    )
    async def handle_vits_keyword_command(self, text: str = "", stream_id: str = "", **kwargs: Any):
        del kwargs
        if (
            not self.config.plugin.enabled
            or not self.config.components.action_enabled
            or not self.config.vits.keyword_trigger_enabled
        ):
            return False, None, False

        tts_text = self._extract_keyword_tts_text(text)
        if not tts_text:
            return False, None, False

        success, message, _ = await self._synthesize_and_send(text=tts_text, stream_id=stream_id)
        if not success and stream_id:
            await self.ctx.send.text(f"语音发送失败：{message}", stream_id)
        return success, message, True

    @Command("vits_clean_command", description="清理 TTS 缓存", pattern=r"^/vitsclean$")
    async def handle_vits_clean_command(self, stream_id: str = "", **kwargs: Any):
        del kwargs
        if not self.config.plugin.enabled:
            return False, None, False
        ok = await self.clean_cache_task(force=True)
        message = "缓存已清理" if ok else "缓存清理失败，请检查目录权限"
        if stream_id:
            await self.ctx.send.text(message, stream_id)
        return ok, message, True

    @Command("vits_mode_command", description="旧版自动 TTS 模式提示", pattern=r"^/vitsmode\s*(?P<mode>on|off)?\s*$")
    async def handle_vits_mode_command(self, stream_id: str = "", **kwargs: Any):
        del kwargs
        if not self.config.plugin.enabled or not self.config.components.mode_command_enabled:
            return False, None, False
        if stream_id:
            await self.ctx.send.text(
                "新版 MaiBot 插件运行时暂不支持旧版全局自动 TTS 拦截，请使用 /vits <文本>。", stream_id
            )
        return False, "新版暂不支持旧版全局自动 TTS 拦截", True

    async def _synthesize_and_send(self, text: str, stream_id: str, voice_id: str | None = None):
        if not self.config.plugin.enabled:
            return False, "TTS 插件未启用", True

        text = (text or "").strip()
        if not text:
            return False, "没有提供需要朗读的文本", True
        if not stream_id:
            return False, "缺少聊天流 stream_id", True

        audio = await self.synthesize_voice(text, voice_id=voice_id)
        if not audio:
            return False, "语音合成失败", True

        try:
            sent = await self.ctx.send.custom(
                "voice",
                base64.b64encode(audio).decode("ascii"),
                stream_id,
                processed_plain_text=f"[语音] {text[:80]}",
            )
        except (RuntimeError, OSError) as exc:
            self.ctx.logger.error(f"语音发送失败：{type(exc).__name__}")
            return False, "语音已合成但发送失败", True
        if not sent:
            return False, "语音已合成但发送失败", True
        await self.clean_cache_task(audio=audio)
        return True, "语音发送成功", True

    def _extract_keyword_tts_text(self, raw_text: str) -> str | None:
        text = (raw_text or "").strip()
        if not text or text.startswith("/"):
            return None

        match = re.match(self._keyword_pattern(), text)
        if not match:
            return None
        after = self._normalize_keyword_payload(text[match.end("phrase") :])
        before = self._normalize_keyword_payload(text[: match.start("phrase")], strip_leading=True)
        return after or before or self.config.vits.keyword_default_text.strip() or None

    @staticmethod
    def _normalize_keyword_payload(text: str, strip_leading: bool = False) -> str:
        if not strip_leading:
            label = re.match(r"\s*(?:内容|这段话|这句话|一下)?\s*[:：]", text)
            if label:
                return text[label.end() :].strip()
        value = (text or "").strip().strip(" \t\r\n,，。.:：;；!！?？")
        prefixes = (
            "内容是",
            "内容为",
            "内容",
            "说一下",
            "说下",
            "读一下",
            "读下",
            "念一下",
            "念下",
            "一下",
            "一段",
            "一句",
            "这段话",
            "这句话",
            "这个",
        )
        if strip_leading:
            prefixes = ("请", "麻烦", "帮我", "帮忙", "把", "将", "让", "来", "再", "能不能", "能") + prefixes

        changed = True
        while changed:
            changed = False
            for prefix in prefixes:
                if value.startswith(prefix):
                    value = value[len(prefix) :].strip(" \t\r\n,，。.:：;；!！?？")
                    changed = True

        if GPTSoVITSV2TTSPlugin._is_keyword_request_fluff(value):
            return ""
        return value

    @staticmethod
    def _is_keyword_request_fluff(value: str) -> bool:
        normalized = (value or "").strip().strip(" \t\r\n,，。.:：;；!！?？")
        return normalized in {
            "",
            "你",
            "您",
            "请",
            "麻烦",
            "帮我",
            "帮忙",
            "可以",
            "能不能",
            "能",
            "你再",
            "您再",
            "再",
            "吧",
            "嘛",
            "吗",
            "啦",
            "了",
            "呗",
            "啊",
            "呀",
            "呢",
            "哈",
            "欸",
            "看看",
            "试试",
            "一下",
            "下",
            "一条",
            "一句",
        }

    async def _ensure_session(self) -> None:
        if self._session and not self._session.closed:
            return
        timeout = aiohttp.ClientTimeout(total=max(1, int(self.config.vits.timeout)))
        self._session = aiohttp.ClientSession(timeout=timeout)

    async def _close_session(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()
        self._session = None

    async def synthesize_voice(self, text: str, voice_id: str | None = None) -> bytes | None:
        config = self.config.vits
        max_text_length = max(1, config.max_text_length)
        text = text.strip()[:max_text_length]
        if not text:
            return None
        ref_path = config.ref_audio_path.strip()
        if not ref_path:
            self.ctx.logger.warning("请设置 vits.ref_audio_path，路径应在合成服务端可读")
            return None
        try:
            spk_id = int(config.default_voice_id if voice_id is None or voice_id == "" else voice_id)
        except (TypeError, ValueError):
            self.ctx.logger.warning("音色 ID 必须为整数")
            return None
        api_urls = self._candidate_api_urls(config.api_url)
        if not api_urls:
            self.ctx.logger.warning("请设置有效的 HTTP(S) 地址 vits.api_url")
            return None
        language, _ = self._normalize_language(config.language)
        tts_text = await self.prepare_tts_text(text, language=language, max_text_length=max_text_length)
        if not tts_text:
            self.ctx.logger.warning("TTS 文本语言改写失败，已阻止继续合成")
            return None

        payload = {
            "text": tts_text,
            "speaker_id": spk_id,
            "text_lang": language,
            "prompt_lang": language,
            "ref_audio_path": ref_path,
            "speed": 1.0,
            "volume": 1.0,
        }

        if config.prompt_text.strip():
            payload["prompt_text"] = config.prompt_text.strip()
        await self._ensure_session()
        return await self._request_audio(api_urls, payload, max(1, config.retry_count))

    async def _request_audio(self, urls: list[str], payload: dict, attempts: int) -> bytes | None:
        index = 1 if len(urls) == 2 and urls[1] == self._tts_endpoint else 0
        for attempt in range(attempts):
            try:
                while True:
                    async with self._session.post(urls[index], json=payload, allow_redirects=False) as response:
                        status = response.status
                        if status == 404 and index + 1 < len(urls):
                            index += 1
                            continue
                        if status == 200:
                            mime = response.content_type
                            if not (mime.startswith("audio/") or mime == "application/octet-stream"):
                                self.ctx.logger.warning(f"TTS 返回了非音频响应：{mime}")
                                return None
                            audio = await response.read()
                            if not audio or audio[:64].lstrip().startswith((b"{", b"[", b"<")):
                                self.ctx.logger.warning("TTS 返回空音频或错误内容")
                                return None
                            if index == 1:
                                self._tts_endpoint = urls[index]
                            return audio
                        self.ctx.logger.warning(f"TTS API 返回 HTTP {status}")
                        if status not in {408, 429} and status < 500:
                            return None
                        break
            except (TimeoutError, aiohttp.ClientConnectionError, aiohttp.ClientPayloadError) as exc:
                self.ctx.logger.warning(f"TTS 请求失败：{type(exc).__name__}")
            except aiohttp.ClientError as exc:
                self.ctx.logger.error(f"TTS 请求错误：{type(exc).__name__}")
                return None
            if attempt + 1 < attempts:
                await asyncio.sleep(0.5)
        return None

    @staticmethod
    def _candidate_api_urls(api_url: str) -> list[str]:
        raw = (api_url or "").strip()
        if not raw:
            return []

        try:
            parsed = urlsplit(raw)
            if parsed.scheme not in {"http", "https"} or not parsed.hostname:
                return []
        except ValueError:
            return []
        urls = [raw]
        path = parsed.path or "/"
        if not path.rstrip("/"):
            tts_url = urlunsplit((parsed.scheme, parsed.netloc, "/tts", parsed.query, parsed.fragment))
            if tts_url not in urls:
                urls.append(tts_url)
        return urls

    async def prepare_tts_text(self, text: str, language: str, max_text_length: int) -> str | None:
        text = (text or "").strip()
        if not text:
            return ""

        target_code, target_name = self._normalize_language(language)
        if not self.config.vits.auto_language_rewrite or target_code in {"", "auto"}:
            return text[:max_text_length]

        prompt = (
            "你是 TTS 朗读文本本地化器。请把原文改写为自然、口语、适合语音合成朗读的"
            f"{target_name}。\n"
            "要求：\n"
            "1. 只输出最终要交给 TTS 的文本，不要解释，不要引号，不要 Markdown。\n"
            "2. 保留原文含义、角色口吻、情绪、称呼和语气，不要添加新信息。\n"
            "3. 如果原文已经是目标语言，只做轻微口语化润色。\n"
            "4. 如果目标语言是日语，必须输出标准自然日语，不要把中文按日语读音硬转写。\n"
            "5. 数字、符号、缩写改成适合朗读的表达。\n\n"
            f"目标语言代码：{target_code}\n"
            f"目标语言：{target_name}\n"
            f"原文：{text}"
        )

        try:
            result = await self.ctx.llm.generate(
                prompt,
                model=self.config.vits.language_rewrite_model,
                temperature=0.2,
                max_tokens=max(128, min(1024, max_text_length * 2)),
            )
        except (RuntimeError, OSError, ValueError, aiohttp.ClientError) as exc:
            self.ctx.logger.warning(f"TTS 语言改写失败：{type(exc).__name__}")
            if self.config.vits.block_on_language_rewrite_failure:
                return None
            return text[:max_text_length]

        rewritten = ""
        if isinstance(result, dict):
            rewritten = str(result.get("response") or "").strip()
            if not result.get("success", True):
                self.ctx.logger.warning("TTS 语言改写返回失败")
                if self.config.vits.block_on_language_rewrite_failure:
                    return None
                return text[:max_text_length]

        rewritten = self._clean_llm_text(rewritten)
        if not rewritten:
            self.ctx.logger.warning("TTS 语言改写结果为空")
            if self.config.vits.block_on_language_rewrite_failure:
                return None
            return text[:max_text_length]

        return rewritten[:max_text_length]

    @staticmethod
    def _clean_llm_text(text: str) -> str:
        cleaned = (text or "").strip()
        if cleaned.startswith("```"):
            lines = cleaned.splitlines()
            if lines and lines[0].startswith("```"):
                lines = lines[1:]
            if lines and lines[-1].strip().startswith("```"):
                lines = lines[:-1]
            cleaned = "\n".join(lines).strip()
        return cleaned.strip().strip('"').strip("'").strip("「」『』“”‘’").strip()

    @staticmethod
    def _normalize_language(language: str) -> tuple[str, str]:
        code = (language or "").strip().lower().replace("_", "-")
        aliases = {
            "jp": "ja",
            "jpn": "ja",
            "japanese": "ja",
            "cn": "zh",
            "chinese": "zh",
            "zh-cn": "zh",
            "zh-hans": "zh",
            "en-us": "en",
            "en-gb": "en",
            "english": "en",
        }
        code = aliases.get(code, code)
        names = {
            "ja": "日语",
            "zh": "简体中文",
            "en": "英语",
            "ko": "韩语",
            "fr": "法语",
            "de": "德语",
            "es": "西班牙语",
            "ru": "俄语",
        }
        return code, names.get(code, code or "配置指定语言")

    async def clean_cache_task(self, force: bool = False, audio: bytes | None = None) -> bool:
        async with self._cache_lock:
            try:
                await asyncio.to_thread(self._update_cache, force, audio)
            except OSError as exc:
                self.ctx.logger.error(f"TTS 缓存操作失败：{exc}")
                return False
        return True

    def _update_cache(self, force: bool, audio: bytes | None) -> None:
        directory = self._cache_dir
        limit = max(0, self.config.cache.max_size_mb) * 1024 * 1024
        lifetime = max(0, self.config.cache.expire_minutes) * 60
        cutoff = time.time() - lifetime
        extension = self.config.vits.audio_format.strip().lower()
        if audio and lifetime and len(audio) <= limit and re.fullmatch(r"[a-z0-9]{1,10}", extension):
            directory.mkdir(exist_ok=True)
            (directory / f"vits_{uuid.uuid4().hex}.{extension}").write_bytes(audio)
        if not directory.exists():
            return
        live = []
        for path in directory.iterdir():
            if not re.fullmatch(r"vits_(?:[a-f0-9]{8}|[a-f0-9]{32})\.[a-zA-Z0-9]{1,10}", path.name):
                continue
            if path.is_symlink() or not path.is_file():
                continue
            stat = path.stat()
            if force or not lifetime or stat.st_mtime < cutoff:
                path.unlink(missing_ok=True)
            else:
                live.append((stat.st_mtime, path, stat.st_size))
        total = sum(size for _, _, size in live)
        if total > limit:
            for _, path, size in sorted(live):
                path.unlink(missing_ok=True)
                total -= size
                if total <= limit:
                    break


def create_plugin() -> GPTSoVITSV2TTSPlugin:
    return GPTSoVITSV2TTSPlugin()
