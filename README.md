# GPT-SoVITS V2 TTS · MaiBot 语音插件

把聊天里的文字交给 GPT-SoVITS 合成，再把语音发回当前会话。可以直接发 `/vits 晚安`，也可以说「请朗读这段话：今天下雪了！」，或让 MaiBot 的 Planner 选择语音 Action。

插件只负责请求和发送。模型、参考音频和推理服务由你在 [GPT-SoVITS](https://github.com/RVC-Boss/GPT-SoVITS) 或[兼容后端](https://github.com/v3ucn/GPT-SoVITS-V2) 中准备。请使用有权使用的音色和录音。

## 快速开始

1. **启动语音服务。** 按后端的说明加载模型并启动 API，确认它能通过 HTTP POST 接收 JSON、直接返回音频。常见地址是 `http://127.0.0.1:9880/tts`。如果服务提供接口文档，可在 [本机 /docs](http://127.0.0.1:9880/docs) 先试合成一句话。
2. **安装插件。** 在 MaiBot 根目录执行：

   ```bash
   git clone https://github.com/Shiroha135/GPT-SoVITS-v2-TTS-Plugin.git plugins/vits_tts_plugin
   ```

   手动下载也可以。确保 `plugins/vits_tts_plugin/` 下直接包含 `plugin.py`、`_manifest.json` 和 `config.toml`。请使用支持 manifest v2 的 MaiBot 1.x 和插件 SDK 2.5.2 至 2.x；Python 版本跟随宿主。若提示缺少依赖，在插件运行环境执行 `python -m pip install "aiohttp>=3.12.0"`。
3. **修改 [config.toml](./config.toml)。** 下面是能独立使用的最小示例。已有配置就修改对应字段，避免重复添加同名节。

   ```toml
   [plugin]
   config_version = "3.2.0"
   enabled = true

   [vits]
   api_url = "http://127.0.0.1:9880/tts"
   ref_audio_path = "D:/GPT-SoVITS/voices/sample.wav"
   prompt_text = "这是参考录音里实际说的那句话。"
   language = "zh"
   auto_language_rewrite = false
   ```

   `ref_audio_path` 填**合成服务所在机器或容器内**的路径，插件只传路径，不上传文件。Windows 可用正斜杠。若 MaiBot 和合成服务分开部署，`api_url` 填 MaiBot 能访问的服务地址。容器里的 `127.0.0.1` 指向容器自己。
4. **重启 MaiBot，发送 `/vits 你好，今天下雪了！`。** 收到语音后，再按需要启用语言改写。示例关闭了改写，方便先单独验证语音服务。仓库默认开启改写，会把文本交给 MaiBot 的模型任务，可能产生模型费用。

## 使用方法

| 输入 | 效果 |
| --- | --- |
| `/vits 早上好！` | 用默认音色朗读，也支持多行文本。 |
| `/vits 晚安 1` | 使用音色 ID 1。末尾由空格隔开的整数会作为 ID，想读出数字可写成 `/vits 今天是 25 号。` |
| `请朗读这段话：下雪了！` | 直接朗读冒号后的内容，保留标点。 |
| `再说一句嘛` | 没有指定正文时使用 `keyword_default_text`。 |
| `/vitsclean` | 清理这个插件实例的语音缓存，影响所有会话。 |
| `/vitsmode on`、`/vitsmode off` | 只提示迁移方法。当前版本不拦截全部回复。 |

显式关键词直接触发，不需要 Planner 决策。若只想用命令，设 `components.action_enabled = false`。若希望保留 Planner 调用、关闭显式触发，只需设 `vits.keyword_trigger_enabled = false`。

## 配置速查

插件版本为 **3.3.0**，配置结构仍为 **3.2.0**。升级时保留原有 `plugin.config_version` 和自定义设置。修改关键词后重新加载插件或重启 MaiBot，让宿主重新注册匹配规则。

| 配置项 | 默认值 | 作用 |
| --- | --- | --- |
| `plugin.enabled` | `true` | 插件总开关。 |
| `components.command_enabled` | `true` | 控制 `/vits`。 |
| `components.action_enabled` | `true` | 控制语音 Action 和显式关键词。 |
| `components.mode_command_enabled` | `true` | 控制旧版模式提示。 |
| `vits.api_url` | `http://localhost:9880/` | 只有根路径返回 404 才尝试 `/tts`。成功后沿用该地址，重载配置后重新判断。 |
| `vits.ref_audio_path` | 空 | 必填，后端可读取的参考音频路径。 |
| `vits.prompt_text` | 空 | 参考音频的逐字稿；留空时省略此字段。 |
| `vits.default_voice_id` | `"0"` | 作为整数 `speaker_id` 发送。是否支持多音色及可用 ID 取决于后端。 |
| `vits.language` | `"zh"` | 用于 `text_lang` 和 `prompt_lang`，如 `zh`、`ja`、`en`。按后端支持的语言填写。 |
| `vits.timeout` / `vits.retry_count` | `60` / `2` | 每次请求的超时秒数 / 最多尝试次数（含首次）。设为 1 可关闭重试。 |
| `vits.max_text_length` | `500` | 改写前后均按字符截断。 |
| `vits.auto_language_rewrite` | `true` | 先按目标语言改写，关闭后直接朗读原文。语言为 `auto` 时跳过改写。 |
| `vits.language_rewrite_model` | `"utils"` | MaiBot 文本生成任务或模型名。 |
| `vits.block_on_language_rewrite_failure` | `true` | 改写失败时停止；设为 `false` 时使用原文。 |
| `vits.keyword_trigger_enabled` | `true` | 启用显式触发。 |
| `vits.keyword_trigger_phrases` | 见配置文件 | 用中英文逗号或换行分隔；按字面匹配，同位置优先长词。 |
| `vits.keyword_default_text` | 见配置文件 | 只有触发词时的朗读内容；留空则跳过。 |
| `vits.audio_format` | `"wav"` | 本地缓存扩展名，不转码。请让后端输出平台支持的格式。 |
| `cache.expire_minutes` / `cache.max_size_mb` | `30` / `100` | 保留分钟数 / 容量上限。任一设为 0 即停止保存。 |

语音发送成功后，插件在 `tts_audio_cache/` 中保存音频、清理过期文件，并按从旧到新的顺序控制容量。没有定时清理任务；要立即清空请执行 `/vitsclean`。缓存只用于留存，不会复用旧语音代替新请求。

## 常见问题

- **插件加载失败**：检查 `[plugin]` 中的 `config_version`、SDK 版本和依赖安装位置。修改 TOML 后确认没有重复的配置节。
- **HTTP 404 / 405**：核对后端的 POST 地址。明确指定路径时插件不会改发其他地址。服务只支持 GET 时需要更换兼容接口。
- **HTTP 400 / 422**：按后端文档检查参考录音、逐字稿、语言和音色 ID。插件会发送 `text`、`speaker_id`、`text_lang`、`prompt_lang`、`ref_audio_path`、`speed`、`volume`，有逐字稿时还会发送 `prompt_text`。
- **连接失败或超时**：从 MaiBot 所在环境确认地址和端口能访问，模型首次加载较慢时可调高 `timeout`。超时、连接中断、408、429 和 5xx 才会重试。
- **接口成功却没有语音**：检查响应是否直接返回 `audio/*` 或 `application/octet-stream` 的音频字节，以及平台适配器是否支持 `send.custom` 的 `voice` 消息。返回 JSON 下载地址的服务需要改为直接返回音频。
- **日语发音异常或改写失败**：先用日文原句关闭改写测试，再检查 `language = "ja"`、模型和参考音频。需要翻译时，确保 `utils` 指向可用的文本生成任务。

## 开发与反馈

使用 Python 3.12 和 [uv](https://docs.astral.sh/uv/) 在仓库根目录运行：

```bash
uv run --python 3.12 --with maibot-plugin-sdk==2.24.0 --with "aiohttp>=3.12" python -m unittest discover -s tests -v
```

测试在本机启动临时 HTTP 服务，模拟模型改写和消息发送，不需要真实语音模型或聊天账号。

[GitHub 仓库](https://github.com/Shiroha135/GPT-SoVITS-v2-TTS-Plugin) · [提交问题](https://github.com/Shiroha135/GPT-SoVITS-v2-TTS-Plugin/issues) · [AGPL-3.0 许可证](./LICENSE)

反馈时请附上插件、MaiBot 和后端版本、复现步骤及脱敏后的错误信息。请勿上传私聊原文、凭据或私人录音。

## 更新记录

- **3.3.0**：修复自定义关键词注册、参考音频逐字稿和模式提示开关；支持服务端参考路径。音频直接从内存发送，减少文件读写和重复请求。
- **3.2.0**：适配新版 MaiBot 运行时，加入显式关键词、语言改写和根路径 404 兼容。
- **3.1.0**：升级 manifest v2，支持 `send.custom`，补齐配置版本。
- **1.8.13 及更早**：修复旧版 Action、Command 获取插件实例的问题。
