# 本地编码 Agent：Codex CLI / Claude Code（评估结论：不采用）

**结论先说**：两家都要**付费额度**（订阅或 API 计费），按本项目的口径——
"如果要额度，则卸载它"——**已全部卸载，环境已还原**。下面留档的是实测数据与卡点，
下次有人再想装，先看这一段能省两小时。

## 一、装过什么、现在什么状态

| 工具 | 包 | 实测版本 | 状态 |
|---|---|---|---|
| Codex CLI | `@openai/codex` | `codex-cli 0.180.0` | 已卸载 |
| Claude Code | `@anthropic-ai/claude-code` | `2.1.358` | 已卸载 |

卸载范围（都验过，无残留）：

- `%APPDATA%\npm` 下的全局包与 `codex.cmd` / `claude.cmd`
- 我为安装临时加进**用户 PATH** 的 `%APPDATA%\npm`（已移除，PATH 回到原样）
- 沙箱运行时 node 目录里第一次装出来的那份软链
- `~/.codex/config.toml` 的备份文件（原配置未被改动过）

**没删的**：`ollama` 里的派生模型 `qwen35-8k`（3.3GB）。它不是这两个 CLI 的一部分，
是给本地模型链路做速度验证用的，留着不影响任何东西；不要了可以
`ollama rm qwen35-8k`。

## 二、为什么"必须额度"

- **Codex CLI**：`codex` 无认证时任何请求都被拒；认证只有两条路——ChatGPT 账号 OAuth
  （需 Plus/Pro 订阅）或 `OPENAI_API_KEY`（按 token 计费）。没有免费档。
- **Claude Code**：未登录直接报 `Not logged in · Please run /login`，同样只有 Claude 订阅
  OAuth 或 `ANTHROPIC_API_KEY`（或第三方兼容中转，本质也是买额度）。

两家都**不支持**指向本机 Ollama 就能白嫖（下面的实测边界解释了为什么）。

## 三、实测边界：想跑纯本地模型，两条路都堵

1. `codex exec --oss --local-provider=ollama -m <模型>`：CLI 会先按模型名去 registry 校验，
   自己 `ollama create` 出来的派生模型（如 `qwen35-8k`）不在白名单，报
   `pull model manifest: file does not exist`。
2. 改用自定义 provider（`base_url=http://127.0.0.1:11434/v1`）：0.180 只认
   `wire_api = "responses"`，Ollama 只提供 `/v1/chat/completions`，配置阶段就报
   `` `wire_api = "chat"` is no longer supported ``。

要走通必须在中间加一层 Responses → Chat Completions 的代理。**没有装代理**，也没动全局
`OLLAMA_CONTEXT_LENGTH`（本机 Ollama 还被 `drama-studio` 的文本链路用着，擅自改会影响生产）。

Claude Code 接本地模型同理，需要 `ANTHROPIC_BASE_URL` 指向"Anthropic 协议 → Ollama"的代理
（claude-code-router / LiteLLM 一类），同样属于额外部署。

## 四、顺带测出来的本机显存数据（有复用价值）

- `qwen3:8b` 默认 40960 上下文 → 实占 11GB，**46% 落 CPU**，单次请求 >120 秒超时。
  8GB 显存的 4070 Laptop 顶不住长上下文。
- 把上下文压到 8k 就能拉回纯 GPU：
  ```
  FROM qwen3.5:4b
  PARAMETER num_ctx 8192
  PARAMETER num_predict 2048
  ```
  `ollama create qwen35-8k -f Modelfile` 后，`/v1/chat/completions` 实测 4.6 秒返回、
  24 token / 1.2 秒。
- 坑：`qwen3.5` 是思考型模型，`max_tokens` 给小了（如 32）会**只剩 thinking、content 为空**，
  给到 128 才稳定出正文。凡是接 OpenAI 兼容口的客户端遇到"模型返回空字符串"，先查这个。

## 五、如果哪天要重新装

```powershell
$env:npm_config_prefix="$env:APPDATA\npm"
& "C:\Program Files\nodejs\npm.cmd" i -g @openai/codex @anthropic-ai/claude-code `
    --registry=https://registry.npmmirror.com/
# 之后把 %APPDATA%\npm 加进用户 PATH，并准备好订阅或 API Key
```

登录：`codex login`（浏览器 OAuth）/ `claude auth login`；用 Key 则设
`OPENAI_API_KEY` / `ANTHROPIC_API_KEY`；接第三方兼容端点用
`ANTHROPIC_BASE_URL` + `ANTHROPIC_AUTH_TOKEN` + `ANTHROPIC_MODEL`。

装好后在仓库根目录启动即可——`AGENTS.md` 与 `CLAUDE.md` 是给这类 Agent 的仓库说明，
它们会自己读；这两份文件**与是否装 CLI 无关**，保留即可（对任何编码 Agent 都是有用的上下文）。