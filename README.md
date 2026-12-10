# quota-pilot

> **Track, burn, and never waste your free LLM quota again.** A local ledger + OpenAI-compatible proxy for Alibaba Bailian (百炼) and DeepSeek free tiers.

![PyPI](https://img.shields.io/badge/pypi-quota--pilot--cli-blue?style=flat-square)
![Python](https://img.shields.io/badge/python-%E2%89%A53.11-3776AB?style=flat-square)
![License](https://img.shields.io/badge/license-MIT-green?style=flat-square)
![Tests](https://img.shields.io/badge/tests-114%20passed-brightgreen?style=flat-square)
[![hchengrui9-del/quota-pilot MCP server](https://glama.ai/mcp/servers/hchengrui9-del/quota-pilot/badges/score.svg)](https://glama.ai/mcp/servers/hchengrui9-del/quota-pilot)
[![quota-pilot 额度管家 — listed on Serverdex](https://serverdex.io/brand/badge.svg)](https://serverdex.io/server/io-github-hchengrui9-del-quota-pilot?utm_source=badge)
[![quota-pilot Credit Manager MCP server](https://mcprush.com/badge/quota-pilot-credit-manager-mcp/card.svg)](https://mcprush.com/to/quota-pilot-credit-manager-mcp?ref=badge)

mcp-name: io.github.hchengrui9-del/quota-pilot

## 在 Glama 上试用

quota-pilot 已收录于 [Glama MCP 目录](https://glama.ai/mcp/servers/hchengrui9-del/quota-pilot)：可以先浏览它的工具清单和质量评分，或用 [MCP Inspector](https://glama.ai/mcp/inspector) 在线试用，再决定是否安装。

## 痛点

国内云厂商（阿里云百炼、DeepSeek）经常送免费额度：新模型上线送 100 万 token、试用期 30 天、
语音合成按 token/字符/秒计费、有的额度到期直接清零、有的按月刷新。

于是大家都会遇到这几件事：

- **不知道还剩多少**：控制台要点进模型详情、一个个翻，几十个模型根本记不住。
- **不知道先烧哪个**：手上 6 个模型各有 100 万 token，其中 3 个 12 月 19 日到期、1 个 2027 年才到期。
  结果总是最贵的那个先用完、最早过期的那个白放过期。
- **用的时候忘了走哪个模型**：同一个聊天任务，qwen-plus 免费、qwen-max 也免费，随手写死一个，
  免费额度就浪费在错误的模型上。
- **额度用完才在报错里发现**：`AllocationQuota.FreeTierOnly` 这种错误码对新手极其不友好。

quota-pilot 把这件事收敛成三样东西：**一个本地 SQLite 台账 + 一个 CLI + 一个透明代理**。
你平时怎么调 OpenAI SDK，把 base_url 换成 `http://127.0.0.1:8787/v1` 就行，
每条请求的 token 用量自动落账，`quota-pilot recommend --task chat` 告诉你今天该烧哪个模型。

## 特性

- **本地台账**：SQLite 单文件（默认 `~/.quota-pilot/ledger.db`），grant（额度授予）+ usage_event（用量）+ model_state（耗尽标记）。
- **YAML 导入**：把控制台里看到的额度写成 YAML，一条命令 `quota-pilot init grants.yaml` 全导进去，重复导入自动去重。
- **先烧最早到期的**：`recommend` 按「剩余天数升序 → 剩余额度降序」排序，过期的、耗尽的、没额度的自动排除；全都免费无望时给出最便宜的付费选项。
- **透明代理记账**：OpenAI 兼容接口通用转发（chat/embeddings/audio/images…），流式响应解析 SSE 里最后一个 `usage` 块，非流式直接读 body。
- **没有 usage 也能记**：上游不给 `usage` 时按接口自己计量——TTS 剥离 SSML 后按字符数、ASR 解析 wav/mp3 按音频秒、图像生成按实际出图张数（以响应 `data` 为准，缺了按请求 `n`）；估算出来的事件单独标记 `estimated`，`status` 里精确值和估算值分两列，不静默记 0。
- **和控制台对账**：`quota-pilot reconcile` 把控制台看到的已用量录进来（CSV 或交互），打印漂移报告，`--apply` 以控制台为准修正台账并留一条 reconcile 事件；`status` 逐模型标注来源 `ledger` / `probed@时间` / `reconciled@时间`。
- **耗尽即标记**：上游返回 `AllocationQuota.FreeTierOnly` 或等价错误时，把模型标为 exhausted，并在响应头带上 `X-QuotaPilot-Exhausted: <model>`。
- **只绑 127.0.0.1**：代理默认只监听本机，key 只从环境变量读，日志里 `Authorization` 永远脱敏，绝不落盘。
- **MCP Server**：`quota-pilot mcp` 走 stdio，Claude Desktop / Cursor 里直接问「我哪个模型快过期了」。
- **免费额度雷达卡**：`quota-pilot radar` 用 12 字段卡片记录「哪家在送额度、怎么领、有没有坑」，到期分组提醒、过期自动标记、验证结果留档；数据全靠人录，工具不抓取、不自动领取。

## 演示

`status` 一眼看清每个模型还剩多少、哪天过期；`recommend` 直接告诉你今天该先烧哪个：

![quota-pilot status / recommend 演示](docs/demo.png)

（图为 `examples/bailian-grants.example.yaml` 示例数据的真实运行输出。）

## 三步快速开始

```bash
# 1. 安装
pip install quota-pilot-cli
# 从源码装：pip install --break-system-packages -e .
# 也可以不装，直接 python3 -m quota_pilot ...（仓库根目录，PYTHONPATH=src）

# 2. 按控制台看到的额度写一份 grants.yaml（照抄 examples/bailian-grants.example.yaml 改数字）
quota-pilot init examples/bailian-grants.example.yaml

# 3. 看状态、看快过期的、问该烧哪个
quota-pilot status
quota-pilot expiring --days 14
quota-pilot recommend --task chat
```

`grants.yaml` 的结构（字段名照抄即可，日期支持 `2027-02-04` 或完整 ISO 时间）：

```yaml
providers:
  bailian:
    display_name: 阿里云百炼
    models:
      qwen-plus:
        unit: tokens
        tasks: [chat]
        grants:
          - amount: 1000000
            granted_at: 2026-12-04
            expires_at: 2027-02-04
            note: 新用户 100 万 token
          - amount: 500000
            expires_at: 2026-12-19       # 快照：这一批快到期
        used: 0                           # 可选：已经用掉多少
      qwen-image-3.0-pro:
        unit: images
        tasks: [image]
        exhausted: true                   # 可选：控制台已显示耗尽

pricing:                                  # 付费兜底价格（单位：元 / 1K tokens）
  - provider: deepseek
    model: deepseek-chat
    tasks: [chat, code]
    input_per_1k: 0.002
    output_per_1k: 0.008
    currency: CNY
```

## CLI

| 命令 | 作用 |
| --- | --- |
| `quota-pilot init grants.yaml [--replace]` | 导入 YAML（默认去重，`--replace` 清空重来） |
| `quota-pilot status [--json]` | 全部模型的额度/已用/剩余/到期日/状态 |
| `quota-pilot expiring --days 14 [--json]` | 列出 N 天内到期的额度 |
| `quota-pilot recommend --task chat [--json]` | 该任务先烧哪个模型（chat/code/vision/embedding/tts/image） |
| `quota-pilot record --provider bailian --model qwen-plus --tokens 12345` | 手工补记一笔用量 |
| `quota-pilot reconcile --from-file console.csv [--apply]` | 用控制台数字对账（CSV 见 `examples/console-usage.example.csv`，`--apply` 才写回台账） |
| `quota-pilot balance --provider deepseek` | 查上游账户余额（DeepSeek 有官方接口，百炼没有） |
| `quota-pilot proxy --port 8787` | 启动 OpenAI 兼容记账代理 |
| `quota-pilot probe [--models qwen-plus,...] [--yes]` | 探活（默认关闭，加 `--yes` 才真发请求） |
| `quota-pilot mcp [--read-only]` | 以 stdio 启动 MCP server |
| `quota-pilot radar add --from-file card.yaml [--yes]` | 建雷达卡（先打印 12 字段全文，`--yes` 才入库） |
| `quota-pilot radar list [--json]` | 雷达看板：即将到期（≤7 天）/ 今日新上 / 已过期 |
| `quota-pilot radar verify <id> --result 真能领` | 记录验证结果并推进 `verified_at` |
| `quota-pilot radar claim <id> [--link-model provider/model]` | 标已领，并关联台账模型（`status` 显示 `(雷达:卡名)`） |
| `quota-pilot radar export [-o radar.yaml]` | 导出 YAML（字段齐全、按到期日排序、不含凭据） |

每个子命令都支持 `--db /path/to/ledger.db` 覆盖默认台账位置。注意它是**子命令级**选项：`quota-pilot status --db X`，不是 `quota-pilot --db X status`。

## 雷达：免费额度雷达卡

免费额度散在几十个站上，靠脑子记永远漏。`radar` 把「哪家现在能白嫖、怎么领、有没有坑」记成本地卡片：12 个字段一项不少，缺的写 `待验证` / `未知`，不猜不编。

**纪律**：`radar` 不联网抓取、不自动领取、不代签协议。卡片里的每个字都来自人工录入（或核实后录入）——工具只负责提醒和留档。

| 字段 | 含义 |
| --- | --- |
| `name` | 名称（必填） |
| `category` | 类别：`api_quota` / `云算力` / `会员体验` / `其他` |
| `free_content` | 免费内容（多少 token / 几天 / 多少次） |
| `claim_method` | 领取方式（注册 / 插件 / 脚本 / API 直领） |
| `region` | 地区限制（中国大陆能不能用） |
| `kyc` | 绑卡要求（绑卡 / 实名 / KYC / 无） |
| `expires_at` | 到期时间 |
| `claim_status` | 领取状态：`未领` / `已领` / `已过期` / `已失效` |
| `verify_result` | 验证结果：`真能领` / `已失效` / `待验证` |
| `verified_at` | 最后验证时间 |
| `url` | 原帖或官网链接 |
| `notes` | 备注（坑和注意事项） |

```bash
# 建卡：先打印 12 字段全文，确认无误再加 --yes 入库
quota-pilot radar add --from-file examples/radar-card.example.yaml
quota-pilot radar add --from-file examples/radar-card.example.yaml --yes

# 看板：即将到期（≤7 天）/ 今日新上 / 已过期 三组，过期卡自动标 已过期（不删）
quota-pilot radar list
quota-pilot radar list --json

# 验证：真能领 / 已失效 / 待验证，顺手推进 verified_at
quota-pilot radar verify 1 --result 真能领

# 领取：标已领，并关联到台账模型（status 里显示 (雷达:卡名)）
quota-pilot radar claim 1 --link-model bailian/qwen-plus

# 导出：字段齐全、按到期日排序，不含任何凭据
quota-pilot radar export -o radar.yaml
```

MCP 侧新增只读工具 `radar_list`（即将到期优先），`--read-only` 下照常可用。

## 代理用法

```bash
export DASHSCOPE_API_KEY=sk-xxx          # 百炼
export DEEPSEEK_API_KEY=sk-yyy          # 可选
quota-pilot proxy --port 8787
```

启动时会打印本次运行的 proxy token（`qp-…`；想要固定 token 可加 `--token` 或设 `QUOTA_PILOT_PROXY_TOKEN`）。
然后把 OpenAI SDK 的 base_url 指过来，api_key 填这个 token，其余代码一行不改：

```python
from openai import OpenAI

client = OpenAI(base_url="http://127.0.0.1:8787/v1", api_key="<启动时打印的 proxy token>")
resp = client.chat.completions.create(
    model="qwen-plus",
    messages=[{"role": "user", "content": "你好"}],
)
print(resp.choices[0].message.content)
```

- 路由规则：`deepseek-*` / `ds-*` 走 DeepSeek，其余（`qwen-*`、`sambert-*`、`wanx-*`…）走百炼；
  也可以用 `QUOTA_PILOT_ROUTE="prefix=provider,other=provider"` 覆盖。
- 上游地址覆盖：`QUOTA_PILOT_UPSTREAM_BAILIAN` / `QUOTA_PILOT_UPSTREAM_DEEPSEEK`（测试或自建网关用）。
- 请求必须带 proxy token（SDK 的 `api_key` 即 `Authorization: Bearer <token>`，或 `X-QuotaPilot-Token` 头）；token 只在本地校验、永不转发上游，上游 `Authorization` 只用环境变量里的 key 重签。
- 流式（`stream: true`）也记账：解析 SSE 最后一条带 `usage` 的事件；没有就记 0，日志写 `usage_missing`。
- 上游报 `AllocationQuota.FreeTierOnly` 一类错误时，模型被标记 exhausted，响应头带 `X-QuotaPilot-Exhausted: <model>`，
  `recommend` 之后不会再推它。

## MCP 用法

```bash
quota-pilot mcp                # 读写模式（含 record_usage）
quota-pilot mcp --read-only    # 只读模式，不注册 record_usage
```

Claude Desktop / Cursor 配置示例：

```json
{
  "mcpServers": {
    "quota-pilot": {
      "command": "quota-pilot",
      "args": ["mcp"]
    }
  }
}
```

暴露的四个工具：

| 工具 | 参数 | 说明 |
| --- | --- | --- |
| `quota_status` | — | 全部模型的额度快照 |
| `expiring_soon` | `days: int = 14` | N 天内到期的额度 |
| `recommend_model` | `task: str` | 该任务该烧哪个模型 |
| `record_usage` | `provider, model, amount, unit` | 记一笔用量（`--read-only` 时不注册） |

## 为什么百炼的数字是估算的

百炼（DashScope）**没有余额/用量查询 API**：控制台能看到的数字，程序拿不到。所以本工具的立场是「三个来源，各自标注」：

1. **`ledger`**：YAML 里写的授予额度 + 代理/手工记的用量，纯本地推算。控制台侧发生的额外赠送、自动续期、你绕过代理直接调的请求，它都不知道。
2. **`probed@时间`**：`quota-pilot probe` 真发一次最小请求；探到 `AllocationQuota.FreeTierOnly` 就把模型标成 exhausted，探到还活着但台账显示已耗尽，会提示「台账漂移，建议 reconcile」。
3. **`reconciled@时间`**：你从控制台抄数字进来跑一次 `reconcile --apply`，以控制台为准把台账对齐，并留一条可追溯事件。

三个来源里只有第 3 个是权威数字，前两个都是推算。这也是 `status` 逐模型标出 `SOURCE` 列的原因——**看到 `ledger` 就应该知道那是估算值**。
`reconcile` 不删历史事件，只追加一条 `source=reconcile` 的修正，`meta` 里同时记下台账原值和控制台值，事后能查账。

## 已知问题

- **百炼没有余额查询 API**：`balance --provider bailian` 只能报「不支持」，台账里的数字靠 YAML + 代理用量推算，
  控制台如果有赠送额度的自动续期，本地不会感知，需要你重新 `init` 一次 YAML。
- **语音/图像模型的计量单位和 tokens 不同**（`chars` / `seconds` / `images`），代理按接口分别计量后按单位分开记；但 ASR 的 mp3
  时长靠帧头估算、TTS 里 SSML 的停顿标签不计字符数，所以这类数字是**估算**（`estimated=1`，`status` 里单列），要精确就 `reconcile` 对账。
- **模型名到任务类别的映射是前缀启发式**（`qwen-vl` → vision，`sambert` → tts…），新模型可能落不进任何任务类别，
  在 YAML 里显式写 `tasks: [...]` 最稳。
- **流式 usage 依赖上游是否肯给**：OpenAI 协议里 `stream_options.include_usage` 才会带 usage，百炼默认带、部分兼容网关不带，
  不带就记 0（不会瞎估）。
- **单进程 SQLite**：代理多线程记账是安全的（每次操作独立连接 + WAL + busy_timeout），但不要同时跑多个代理进程写同一个 db。
- 台账只是本地推算，**ultimately 以厂商控制台为准**。

## Roadmap

- [ ] 更多 provider adapter：智谱 GLM、Kimi（Moonshot）、硅基流动 SiliconFlow——同一套 `ProviderAdapter` 接口加一个文件即可。
- [ ] 控制台截图 OCR：把控制台「额度详情」页截个图丢进来，自动生成 grants.yaml（省掉手抄）。
- [ ] 桌面通知：额度 3 天内到期 / 某个模型耗尽时弹系统通知（macOS `osascript`、Linux `notify-send`、Windows toast）。
- [ ] `quota-pilot serve --dashboard`：本地 Web 看板 + 到期日历。
- [ ] 代理支持 `model` 自动改写：超额的模型自动降级到同任务类别里第二顺位的免费模型。

## 安全与边界

- 只管理**你自己的账号**的合法额度：不做多账号轮换、不刷额度、不绕过任何付费/风控。
- API key 只从 `DASHSCOPE_API_KEY` / `DEEPSEEK_API_KEY` 读取，**不写入台账、不写入日志、不写入仓库**；日志里的 `Authorization` 一律脱敏为 `Bearer ***`。
- 代理只绑 `127.0.0.1`（构造 `ProxyConfig` 时非回环地址直接报错），不对外暴露；且有三层本地防护：`Host` 白名单（只认 `127.0.0.1`/`localhost`/`[::1]`，挡 DNS rebinding）、每运行随机 token（本机其他程序和网页拿不到 token 就花不了你的额度）、上游请求头白名单（cookie 和客户端自带的 key 类请求头不转发）。
- `probe` 默认关闭，只有你显式调用并加 `--yes` 才会向真实上游发最小请求（`max_tokens=1`）。

## 开发

```bash
git clone <repo> && cd quota-pilot
python3 -m pip install --break-system-packages httpx typer pyyaml mcp pytest
python3 -m pytest -q        # 114 passed
```

测试全部用本地 mock 上游（`tests/conftest.py` 里的 `MockUpstream`），不打真网络，夹具里只有假 key。

## License

MIT，见 [LICENSE](LICENSE)。
