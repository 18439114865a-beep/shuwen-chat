# 树问（Shuwen）· 树状分支 AI 对话 & Codex 桥接工具

一个**零第三方依赖、单文件前端 + 轻量本地桥接服务**的树状分支对话工具（Branching Chat）：让你在一个对话里随时点击任意历史回答开出新分支追问，不同分支上下文完全隔离；同时支持无缝联动 **OpenAI Codex Desktop / CLI** 与 **[codex-lb](https://github.com/Soju06/codex-lb)**、**Ollama** 或任意 **OpenAI 兼容 API**。

```text
高数里总提「连续、可导、可微」，能拆成 A、B、C 三个概念讲讲吗？
├── 追问 A：连续到底是什么意思？                    ← 先钻进去把 A 彻底搞懂
│   ├── 左右极限相等就行吗？为什么还要等于该点函数值？
│   └── 可去间断点和跳跃间断点怎么一眼区分？
├── 懂了，回去追问 B：那「可导」和连续差在哪？       ← 回到原回答开 B 分支，上下文不被 A 的细节干扰
│   ├── 为什么 |x| 在 x=0 处连续却不可导？
│   └── 几何上是不是就是「图像没有尖点」？
└── 再回去追问 C：最后「可微」又是什么意思？         ← 再回到原回答开 C 分支，A/B/C 各自成枝、随时翻看
    └── 一元函数可导就等价于可微，为什么还要多造一个词？
```

---

## 核心特性

- **树状分支追问**：点击任意历史回答即可开枝追问，每个分支拥有独立上下文与独立草稿，互不污染。
- **开箱即用 & 零依赖**：前端为离线单文件 [shuwen.html](shuwen.html)（内置 Markdown、KaTeX 数学公式渲染、搜索、本地自动保存、JSON / Markdown 导入导出）；本地服务 [server.py](server.py) 仅使用 Python 3 标准库，无需 `pip install`。
- **通用 OpenAI 兼容**：支持 OpenAI、DeepSeek、OpenRouter、One-API / New-API、Ollama、LM Studio、vLLM 以及 `codex-lb`，并支持顶栏快速切换模型、推理强度（`reasoning_effort`）和 Fast 加速档（`service_tier: "priority"`）。
- **深度联动 OpenAI Codex**（可选）：
  - **一键从 Codex 历史导入**：直接读取本机 `~/.codex/sessions/`，自动过滤系统指令与中间播报噪音，把任意 Codex 对话导入成树继续分支追问。
  - **Codex 全局 Skill**：在任意 Codex 对话中说一句「用树问打开」或「把这几种解法生成树问节点打开」，自动构造树节点并弹出浏览器页面。
- **语音转文字输入**：输入框内置「语音输入」按钮，支持双引擎识别——优先调用接口 `/v1/audio/transcriptions`（浏览器本地编码为 16kHz WAV，自动适配 `gpt-4o-transcribe` / `whisper-1`，完美兼容 `codex-lb` 与 OpenAI API），无接口或接口不支持时自动回退至浏览器原生语音识别（Web Speech API）。
- **纯离线也能用**：内置「手动记录」模式，无需 API Key 也可整理任意对话树。

---

## 快速开始（按需任选一种模式）

### 模式 1：纯单文件使用（无需 Python / 无需 `codex-lb`）
适合直接连接支持浏览器跨域的 OpenAI 兼容 API（如 OpenRouter、DeepSeek、多数 API 网关等）：
1. 直接双击浏览器打开 `shuwen.html`。
2. 点击右上角 **模型设置**，填写 `接口地址`、`模型名称`、`API 密钥`（密钥仅存在当前页面内存，刷新清除）。
3. 开始树状追问。

### 模式 2：本地服务 + 任意 OpenAI API / Ollama / `codex-lb`（推荐）
适合需要绕开浏览器 CORS 限制，或需要「导入 Codex 对话 / Skill 联动」的场景（要求 Python 3.10+）：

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

### 模式 3：安装 Codex 全局 Skill（在 Codex 对话里一句话唤起树问）

- **Windows (PowerShell)**：
  ```powershell
  powershell -ExecutionPolicy Bypass -File scripts/install-codex-skill.ps1
  ```
- **macOS / Linux**：
  ```bash
  bash scripts/install-codex-skill.sh
  ```

安装完成后重启或新开一个 Codex 对话，即可在对话中直接说：
- 「**用树问打开继续追问**」→ 自动把当前 Codex 对话清洗并导入树问打开；
- 「**把刚才的几种解法生成树问节点打开**」→ Codex 直接按父子分支组织好节点并弹出浏览器。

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
