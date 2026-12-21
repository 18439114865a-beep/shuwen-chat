# 树问（Shuwen）· Codex 实时树状导航伴侣

一个**零第三方依赖、极简纯伴侣模式**的 Codex 实时树状导航与引用工具：把读大项目、改代码和回答追问交给左侧 Codex，右侧「树问」专心充当**无对话栏、免 API Key** 的实时树状目录、分支上下文阅读器、一键引用与双向定位面板。

```text
问一个主题（Codex 的分析拆成了 A、B、C 三个分支）
├── 分支 A：A 具体是什么意思？                    ← 右侧实时长出节点并高亮定位
│   ├── 这一步背后的逻辑是什么？                  ← 点选节点回 Codex 追问，回答自动挂为子节点
│   └── 能举个简单例子吗？
├── 分支 B：B 和 A 有什么区别？                   ← 一键点击「引用追问」复制节点坐标回 Codex 对比
│   └── B 通常在什么情况下用？
└── 分支 C：C 又是怎么回事？                      ← 随时搜索、面包屑回跳或让 Codex 反向定位
```

---

## 核心特性

- **极简纯伴侣 UI（无对话栏、免 API Key）**：彻底移除独立模型配置、输入栏与外围代理依赖，把全部空间留给树状目录、全文搜索、可点击面包屑路径、Markdown/LaTeX 内容阅读与底部引用条。
- **零延迟后台自动长树（SSE + 会话日志监听）**：本地服务后台轻量监听 `~/.codex/sessions/**/rollout-*.jsonl`，Codex 正常回答完毕后 1 秒内自动提取本轮问答并挂到右侧当前选中节点（或粘贴的引用节点）下，**0 额外 token、0 额外等待**；顶栏提供「自动长树 · 开/关」一键切换，同时 `append_node_to_shuwen` 支持 `nodes` 数组一次批量拆出多个并行分支。
- **零复制零粘贴追问引用（📌 多选引用篮 + `@树` 暗号）**：
  - **单节点跟随 & 多节点引用篮**：右侧点选节点自动同步，点击树节点/卡片上的 `📌` 可把任意多个节点加入底部「引用篮」；回 Codex 直接敲 **`@树 你的问题`**（无需任何复制粘贴），Codex 调用 `get_active_shuwen_node` 一次拿到当前节点与全部 `pinned_nodes` 上下文，答完后后台自动长出新节点（引用篮保留便于连续追问，随时可一键清空）；
  - 亦保留备用「复制标签」按钮，支持粘贴 `[引用树问节点: 标题 | tree:xxx node:yyy]` 给 `get_shuwen_node_context` 读取。
- **双向定位节点**：右侧支持全文搜索与面包屑秒级跳转；左侧 Codex 调用 `focus_shuwen_node` 可远程定位、滚屏并脉冲高亮目标节点。
- **Codex 历史导入 & 本地备份**：支持一键清洗导入本机 `~/.codex/sessions/` 历史对话，支持整棵树 JSON 导入导出与当前路径 Markdown 导出；前端单文件 [shuwen.html](shuwen.html) 与 Python 标准库本地服务 [server.py](server.py) 均零外部依赖。

---

## 快速开始（免 API Key、无需额外代理）

### 第一步：接入 Codex 原生 MCP 工具 + 全局 Skill（推荐）

1. **安装零依赖 MCP Server**（注册 `[mcp_servers.shuwen]` 到 `~/.codex/config.toml`，为 Codex 提供 `open_tree_in_shuwen`、`append_node_to_shuwen`、`get_active_shuwen_node`、`get_shuwen_node_context`、`focus_shuwen_node`、`import_codex_session_to_shuwen`、`list_codex_sessions` 共 7 个伴侣工具）：
   - **Windows (PowerShell)**：
     ```powershell
     powershell -ExecutionPolicy Bypass -File scripts/install-codex-mcp.ps1
     ```
   - **macOS / Linux**：
     ```bash
     bash scripts/install-codex-mcp.sh
     ```
2. **安装 Codex 全局 Skill**（可选，让 Codex 更精准识别伴侣触发词）：
   - **Windows (PowerShell)**：
     ```powershell
     powershell -ExecutionPolicy Bypass -File scripts/install-codex-skill.ps1
     ```
   - **macOS / Linux**：
     ```bash
     bash scripts/install-codex-skill.sh
     ```

### 第二步：启动本地伴侣服务（或由 MCP 自动拉起）

```bash
python server.py
```

也可以用内置启动脚本：
- **Windows**：`powershell -ExecutionPolicy Bypass -File scripts/start.ps1`（停止：`scripts/stop.ps1`）
- **macOS / Linux**：`bash scripts/start.sh`

安装完成后重启 Codex Desktop / CLI，在任意对话中直接说：
- 「**把刚才改的模块/思路拆成分支，用树问打开**」→ Codex 调用 `open_tree_in_shuwen` 在内置浏览器侧边栏建树；
- 「**针对右侧选中节点追问：……**」→ Codex 调用 `get_active_shuwen_node` 获取上下文，回答后用 `append_node_to_shuwen` 实时挂为子节点；
- 「**帮我定位到刚才讲 X 的节点**」→ Codex 调用 `focus_shuwen_node` 远程滚动并高亮定位。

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

**Q：需要配置 API Key 或 `codex-lb` 吗？**  
不需要。纯伴侣模式下所有大项目阅读、代码改动与追问回答均由 Codex 完成，「树问」仅在本地 `127.0.0.1:2456` 负责实时树状展示、节点引用与双向定位，零外部请求。

**Q：对话数据存在哪里？会上传到第三方吗？**  
所有对话树默认保存在浏览器 `localStorage`（键名 `shuwen.chat.v1`），伴侣暂存文件仅保存在本机 `staged/` 目录，完全本地运行。

---

## 开源协议与致谢

本项目采用 [MIT License](LICENSE) 开源。  
前端单文件内嵌的第三方开源库与格式致谢请见 [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md)。
