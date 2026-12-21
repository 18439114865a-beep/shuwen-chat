# 树问（Shuwen）· 树状分支 AI 对话 & Codex 桥接工具

一个**零第三方依赖、单文件前端 + 轻量本地桥接服务**的树状分支对话工具（Branching Chat）：让你在一个对话里随时点击任意历史回答开出新分支追问，不同分支上下文完全隔离；支持无缝联动 **OpenAI Codex Desktop / CLI**，**强烈建议配合 [codex-lb](https://github.com/Soju06/codex-lb) 使用**（也兼容任意 OpenAI 兼容 API 或本地 Ollama）。

> [!TIP]
> **为什么推荐配合 `codex-lb` 使用？**
> 1. **免额外 API Key**：直接复用你已有的 ChatGPT Plus / Pro 订阅与多账号额度池，开箱即用；
> 2. **完整功能体验**：自动拉取实时模型列表、支持树级 `prompt_cache_key` 粘性前缀缓存降延迟、支持 `gpt-4o-transcribe` 高精度语音转文字与 `Fast` 档位；
> 3. **与 Codex 无缝衔接**：在 Codex 对话中一键转入树问后，继续追问仍走同一套模型与账号池。
>
> 如果没有安装 `codex-lb`，也可以在右上角「模型设置」中填入自己的 OpenAI / DeepSeek / OpenRouter API Key 或连接本地 Ollama 使用。

```text
问一个主题（AI 的回答拆成了 A、B、C 三个部分）
├── 追问 A：A 具体是什么意思？                    ← 先钻进去把 A 彻底搞懂
│   ├── 这一步背后的逻辑是什么？
│   └── 能举个简单例子吗？
├── 懂了，回去追问 B：那 B 和 A 有什么区别？       ← 回到原回答开 B 分支，上下文不被 A 的细节干扰
│   └── B 通常在什么情况下用？
├── 再回去追问 C：C 又是怎么回事？                ← 再开 C 分支，A / B / C 各自成枝、随时切回翻看
└── 回到原点：把 A、B、C 串起来怎么理解？          ← 直接从原回答开总结分支，上下文清爽干净
```

---

## 核心特性

- **树状分支追问**：点击任意历史回答即可开枝追问，每个分支拥有独立上下文与独立草稿，互不污染。
- **开箱即用 & 零依赖**：前端为离线单文件 [shuwen.html](shuwen.html)（内置 Markdown、KaTeX 数学公式渲染、搜索、本地自动保存、JSON / Markdown 导入导出）；本地服务 [server.py](server.py) 仅使用 Python 3 标准库，无需 `pip install`。
- **通用 OpenAI 兼容**：支持 OpenAI、DeepSeek、OpenRouter、One-API / New-API、Ollama、LM Studio、vLLM 以及 `codex-lb`，并支持顶栏快速切换模型、推理强度（`reasoning_effort`）和 Fast 加速档（`service_tier: "priority"`）。
- **Codex 实时伴侣模式（无需独立对话栏、免 API Key）**：
  - 嵌在 Codex 内置浏览器（In-App Browser）侧边栏时自动进入**伴侣模式**（隐藏底部对话输入栏，专注树目录、内容阅读、引用与定位，随时可一键切回独立对话模式）；
  - **实时长树（SSE）**：通过 MCP 工具 `open_tree_in_shuwen` / `append_node_to_shuwen`，Codex 每完成一个阶段或追问，右侧树问免刷新实时长出新节点并闪烁高亮；
  - **双向追问引用**：右侧选中任意节点自动同步给 Codex（直接说「针对右侧选中节点追问」，Codex 通过 `get_active_shuwen_node` 精准获取分支上下文），也支持一键点击 **「引用追问」** 复制节点坐标回 Codex 追问；
  - **反向定位节点**：Codex 可调用 `focus_shuwen_node` 远程展开、滚动并高亮目标节点。
- **深度联动 OpenAI Codex**（可选）：
  - **一键从 Codex 历史导入**：直接读取本机 `~/.codex/sessions/`，自动过滤系统指令与中间播报噪音，把任意 Codex 对话导入成树。
- **图片 / 视频 / 代码附件**：支持 `Ctrl+V` 直接粘贴截图、拖拽或点击「图片/视频」上传多张图片（自动压缩并按 OpenAI `image_url` 发送）、导入 `.mp4` / `.webm` 视频（浏览器本地自动抽取带时间戳关键帧，并可自动转写音轨文字一起提问），也支持直接拖入代码/文本文件（`.py` / `.js` / `.md` / `.json` 等）辅助追问。
- **语音转文字输入**：输入框内置「语音输入」按钮，支持双引擎识别——优先调用接口 `/v1/audio/transcriptions`（浏览器本地编码为 16kHz WAV，自动适配 `gpt-4o-transcribe` / `whisper-1`，完美兼容 `codex-lb` 与 OpenAI API），无接口或接口不支持时自动回退至浏览器原生语音识别（Web Speech API）。
- **纯离线也能用**：内置「手动记录」模式，无需 API Key 也可整理任意对话树。

---

## 快速开始（最推荐配合 `codex-lb`，也支持任意 API）

### 模式 1：配合 `codex-lb` 本地运行（最推荐，开箱即用免 API Key）
先确保本机已运行 **[codex-lb](https://github.com/Soju06/codex-lb)**（默认 `http://127.0.0.1:2455`），然后启动树问本地服务（要求 Python 3.10+）：

```bash
# 1) 配合 codex-lb（默认反代 http://127.0.0.1:2455，本地免 API Key）
python server.py

# 2) 配合本地 Ollama
python server.py --upstream http://127.0.0.1:11434

# 3) 不使用本地反代（在网页「模型设置」中直连任意 HTTPS API，同时保留 Codex 导入与 Skill 功能）
python server.py --upstream none
```

启动后浏览器打开：**http://127.0.0.1:2456**

也可以直接用内置启动脚本：
- **Windows**：`powershell -ExecutionPolicy Bypass -File scripts/start.ps1`（停止：`scripts/stop.ps1`）
- **macOS / Linux**：`bash scripts/start.sh`

### 模式 2：纯单文件使用（无需 Python / 无需 `codex-lb`）
适合直接连接支持浏览器跨域的 OpenAI 兼容 API（如 OpenRouter、DeepSeek、多数 API 网关等）：
1. 直接双击浏览器打开 `shuwen.html`。
2. 点击右上角 **模型设置**，填写 `接口地址`、`模型名称`、`API 密钥`（密钥仅存在当前页面内存，刷新清除）。
3. 开始树状追问。

### 模式 3：接入 Codex 原生 MCP 工具 + 全局 Skill（推荐，一句话免命令直出）

1. **安装零依赖 MCP Server**（注册 `[mcp_servers.shuwen]` 到 `~/.codex/config.toml`，让 Codex 原生拥有 `open_tree_in_shuwen`、`import_codex_session_to_shuwen`、`list_codex_sessions` 三个工具）：
   - **Windows (PowerShell)**：
     ```powershell
     powershell -ExecutionPolicy Bypass -File scripts/install-codex-mcp.ps1
     ```
   - **macOS / Linux**：
     ```bash
     bash scripts/install-codex-mcp.sh
     ```
2. **安装 Codex 全局 Skill**（可选，让 Codex 更精准识别「用树问打开」等触发词）：
   - **Windows (PowerShell)**：
     ```powershell
     powershell -ExecutionPolicy Bypass -File scripts/install-codex-skill.ps1
     ```
   - **macOS / Linux**：
     ```bash
     bash scripts/install-codex-skill.sh
     ```

安装完成后重启 Codex Desktop / CLI，在任意对话中直接说：
- 「**用树问打开继续追问**」→ Codex 直接调用 `import_codex_session_to_shuwen` 导入当前对话，并**自动嵌在 Codex 内置浏览器（In-App Browser）侧边栏打开**（无内置浏览器时自动在外部浏览器打开）；
- 「**把刚才改的模块/思路拆成分支，用树问打开**」→ Codex 直接调用 `open_tree_in_shuwen` 一步建好分支树并直接显示在 Codex 右侧侧边栏（左边 Codex 写代码、右边树问树状追问，全功能无沙箱限制）。

---

## 命令行桥接工具（`codex_bridge.py`）

```bash
# 列出本机最近的 Codex 对话
python codex_bridge.py list

# 把最新一条 Codex 对话转成树问节点并打开浏览器
python codex_bridge.py from-codex --session latest --open

# 把自定义嵌套分支 JSON 推送到树问并打开
python codex_bridge.py from-json my_tree.json --open
```

嵌套分支 JSON 格式示例：

```json
{
  "name": "主题标题",
  "system": "可选系统提示词",
  "nodes": [
    {
      "title": "主问题",
      "query": "原始问题",
      "content": "总体分析（支持 Markdown 与 LaTeX）",
      "selected": true,
      "children": [
        { "title": "分支一", "query": "思路一提问", "content": "思路一解答" },
        { "title": "分支二", "query": "思路二提问", "content": "思路二解答" }
      ]
    }
  ]
}
```

---

## 常见问题

**Q：不使用 `codex-lb` 能用吗？**  
可以。树问本身面向所有 OpenAI 兼容 API（OpenAI / DeepSeek / OpenRouter / Ollama 等），且导入 Codex 历史与 Skill 生成节点也不依赖 `codex-lb`。区别仅在于：ChatGPT Plus/Pro 网页订阅本身不直接提供标准 API Key，不配 `codex-lb` 时在树问里追问需要填你自己的 API Key；配合 `codex-lb` 则可直接复用本地代理出来的 Codex 账号池。

**Q：对话数据存在哪里？会上传到第三方吗？**  
所有对话树默认保存在浏览器 `localStorage`（键名 `shuwen.chat.v1`），Skill 暂存文件仅保存在本机 `staged/` 目录。请求只会发往你在界面中配置的接口地址或本地 `127.0.0.1` 代理。

---

## 开源协议与致谢

本项目采用 [MIT License](LICENSE) 开源。  
前端单文件内嵌的第三方开源库与格式致谢请见 [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md)。
