# Veristack MCP 配置

统一 MCP Server 只暴露四个确定性工具，所有客户端使用同一条 stdio 命令：

```text
uv run --project /path/to/veristack veristack mcp --project /absolute/workspace
```

`--project` 是允许工具读取的数据根目录；任何越界路径都会被 `PathRefusal` 拒绝。

## 复制到客户端

### Claude Code / Cursor / VS Code（`.mcp.json` 或项目级配置）

```json
{
  "mcpServers": {
    "veristack": {
      "command": "uv",
      "args": [
        "run",
        "--project",
        "/path/to/veristack",
        "veristack",
        "mcp",
        "--project",
        "/absolute/path/to/your/workspace"
      ]
    }
  }
}
```

### Claude Desktop（`claude_desktop_config.json`）

```json
{
  "mcpServers": {
    "veristack": {
      "command": "uv",
      "args": [
        "run",
        "--project",
        "/path/to/veristack",
        "veristack",
        "mcp",
        "--project",
        "/absolute/path/to/your/workspace"
      ]
    }
  }
}
```

## 工具面

| 工具 | 作用 | 写操作 |
| --- | --- | --- |
| `scan_data_quality` | 运行 DataSentry 确定性检测，返回六维评分与质量门禁 | 无 |
| `propose_safe_repair` | 默认只返回提案；只有显式 `confirm=true` 才写副本并保留回滚工件 | 需显式确认 |
| `run_verifiable_analysis` | 在通过门禁的数据上生成 `evidence_graph.json` 与报告 | 仅写工作区产物 |
| `certify_automation_rate` | 共形认证或 `NOT_CERTIFIABLE` 拒绝 | 无 |

安全边界：`AI may propose; deterministic rules validate; conformal bounds gate; humans approve state-changing actions.`

## 30 秒自检

```bash
uv run --project /path/to/veristack veristack demo --out /tmp/veristack-demo
printf '%s\n' \
  '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' \
  | uv run --project /path/to/veristack veristack mcp --project /tmp/veristack-demo
```


## 2.0: put the gateway in front

The unguarded stdio server above trusts the agent with everything the workspace
allows. To enforce policy in code instead, point the client at the gateway:

```json
{
  "mcpServers": {
    "veristack-gateway": {
      "command": "uv",
      "args": [
        "run", "--project", "/path/to/veristack",
        "veristack", "gateway", "serve",
        "--project", "/absolute/path/to/your/workspace",
        "--policy", "/path/to/veristack.policy.yaml",
        "--transport", "stdio"
      ]
    }
  }
}
```

Or run it over HTTP and let the console supervise approvals:

```bash
uv run veristack gateway serve --project /workspace --policy veristack.policy.yaml --port 8787
uv run veristack console --gateway-url http://127.0.0.1:8787 --port 8788
```

`tools/list` through the gateway exposes three additional tools: `apply_repair`,
`publish_decision` and `scan_source`. `propose_safe_repair` is always executed
with `confirm=false` there, so the legacy flag cannot bypass the approval queue.
`scan_source` accepts only a `VERISTACK_*` `connection_ref` (an environment
variable name) or a credential-free URI; the agent never handles a DSN.
