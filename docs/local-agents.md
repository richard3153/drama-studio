# 本地编码 Agent：Codex CLI 与 Claude Code

把两个"终端里的编码 Agent"装成本机可用、并和本仓库接上。记录实测到的版本、路径、认证方式，
以及**跑通过 / 卡住**的边界，避免下次重踩。

## 一、已装好的东西（2026-12-27 实测）

| 工具 | 包 | 版本 | 可执行文件 |
|---|---|---|---|
| Codex CLI | `@openai/codex` | `codex-cli 0.180.0` | `C:\Users\xuanc\AppData\Roaming\npm\codex.cmd` |
| Claude Code | `@anthropic-ai/claude-code` | `2.1.358` | `C:\Users\xuanc\AppData\Roaming\npm\claude.cmd` |

安装走国内镜像，已写进用户级全局前缀（**不是** `C:\Program Files\nodejs`，那个目录需要管理员权限；
也不是 Doubao 运行时目录，那个会随沙箱版本失效）：

```powershell
$env:npm_config_prefix="$env:APPDATA\npm"
& "C:\Program Files\nodejs\npm.cmd" i -g @openai/codex @anthropic-ai/claude-code `
    --registry=https://registry.npmmirror.com/
```

`%APPDATA%\npm` 已加入**用户 PATH**。新开的终端直接 `codex` / `claude` 即可；当前已开的终端要
重开一次或先 `$env:Path += ";$env:APPDATA\npm"`。

## 二、仓库侧的接入（已落地）

- `AGENTS.md`：Codex 与其它 Agent 会自动读的仓库说明（环境硬事实、接口速查、改提示词的三条铁律、
  Qwen 通道的硬边界、干活方式）。
- `CLAUDE.md`：Claude Code 读的入口，正文指向 `AGENTS.md`，只补 PowerShell-only、后台跑长任务、
  别在 pwsh 里直出中文查询结果这几条。
- 两个工具都按"当前工作目录"取上下文，**在仓库根目录启动**即可读到上面两份文件：
  ```powershell
  cd D:\WFMJ\drama-studio
  codex        # 或 claude
  ```

## 三、认证：这一步需要账号或 Key

两个 CLI 都**必须**先认证才能干活，本地安装本身不带额度。

### Codex CLI

```powershell
codex login                     # 浏览器 OAuth（ChatGPT 账号）
# 或
$env:OPENAI_API_KEY="sk-..."    # 用 API Key
codex                           # 验证：能进 TUI 就是通了
```

### Claude Code

```powershell
claude auth login               # 浏览器授权（也可在 TUI 里 /login）
claude auth status              # 查看当前登录状态
# 或
$env:ANTHROPIC_API_KEY="sk-ant-..."
```

若要接**Anthropic 兼容的第三方/中转端点**（不少国内服务提供），改这两个环境变量即可，无需改代码：

```powershell
$env:ANTHROPIC_BASE_URL="https://<你的中转地址>"
$env:ANTHROPIC_AUTH_TOKEN="<中转给你的 token>"
$env:ANTHROPIC_MODEL="<模型名>"
```

## 四、想让它跑"纯本地模型"：目前只有一半能通

这是本轮实际试过、结论明确的边界，写下来省下次的时间。

**Codex CLI 0.180 接 Ollama 走不通（两条路都堵）**

1. `codex exec --oss --local-provider=ollama -m <模型>`：CLI 会先 `ollama pull <模型>` 校验名字，
   自己 `ollama create` 出来的本地派生模型（如 `qwen35-8k`）不在它的白名单里，直接报
   `pull model manifest: file does not exist`。
2. 换成自定义 provider（`base_url` 指向 `http://127.0.0.1:11434/v1`）：0.180 已经**只认
   `wire_api = "responses"`**，Ollama 只提供 `/v1/chat/completions`，配置阶段就报
   `` `wire_api = "chat"` is no longer supported ``。

要让 Codex 跑本地模型，得在中间加一层把 Responses API 翻译成 Chat Completions 的代理，
或者等 Ollama 支持 `/v1/responses`。**没装代理，也没改全局 Ollama 配置**——本机 Ollama 还被
`drama-studio` 的文本链路用着，擅自改 `OLLAMA_CONTEXT_LENGTH` 会影响生产。

**Claude Code 接本地模型**需要 `ANTHROPIC_BASE_URL` 指向一个"Anthropic 协议 → Ollama"的代理
（claude-code-router / LiteLLM 一类），同样属于额外部署，本轮未做。

### 本机 Ollama 的实测数据（备查）

- `qwen3:8b` 默认 40960 上下文 → 11GB，**46% 落 CPU**，单次请求 >120 秒超时；8GB 显存的
  4070 Laptop 顶不住。
- 派生一个 8k 上下文的模型可以把它压回纯 GPU：
  ```
  FROM qwen3.5:4b
  PARAMETER num_ctx 8192
  PARAMETER num_predict 2048
  ```
  `ollama create qwen35-8k -f Modelfile`，`/v1/chat/completions` 实测 4.6 秒返回、24 token/1.2 秒。
  （`qwen3.5` 是思考型模型，`max_tokens` 给小了会只剩 thinking、content 为空——给到 128 才稳定出正文。）

## 五、日常怎么用

```powershell
cd D:\WFMJ\drama-studio

# 只读排查（不改文件）
codex exec -s read-only "定位 frame_qc 里画风判定的入口，说明它读哪张表"

# 修一个具体缺陷，改完自己跑验证
claude -p "把 backend/app/services/character_bible.py 的 prop_size_class 补一个 carry 档，并跑 py_compile"

# 长任务（整集出图 / 批量质检）交给流水线跑，Agent 只负责改代码和看日志
```

约定：**Agent 不改 `backend/data/*`（本地产物）、不 `git add -A`、不整集重刷镜头**；
提交前按 `AGENTS.md` 的规则点名 add，并更新 README 的"本轮"小节与 CHANGELOG。