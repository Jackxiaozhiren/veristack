# 一键治理闭环（Docker）

## 最省事：一条命令（任意目录可用）

先启动 Docker Desktop，等 `docker info` 成功，然后：

```bash
/Users/jackson/veristack/deploy/docker/stack.sh up
/Users/jackson/veristack/deploy/docker/stack.sh smoke
# 浏览器打开 http://localhost:8788
```

`stack.sh` 自己会切换到仓库根目录、检查守护进程、等三个容器健康后打印地址；
`down` 停止容器（保留审计卷），`down -v` 连卷一起删，`logs` 看日志，`state` 看统计，
`rebuild` 强制重建镜像。

## 手动命令（必须在仓库根目录，且不要带行内 `#` 注释）

> zsh 交互模式下默认不把 `#` 当注释，`cd /path   # 说明` 会被当成多个参数报
> `cd: too many arguments`。下面的代码块已去掉注释，可整段粘贴。

先启动 Docker Desktop 并等 `docker info` 成功。

```bash
cd /Users/jackson/veristack

# 1) 构建并后台启动（首次约 2 分钟；-d 不会占住终端）
docker compose -f deploy/docker/docker-compose.yml up -d --build

# 2) 等三个容器 healthy
docker compose -f deploy/docker/docker-compose.yml ps

# 3) 打开 http://localhost:8788 ，点右上角 "▶ Run demo scenario"
#    预期：2 次硬拦截、2 条待审批；审批一条、拒绝一条
```

端口与凭据：

| 服务 | 地址 | 说明 |
| --- | --- | --- |
| console | http://localhost:8788 | 事件流 / 证据回放 / 审批台 |
| gateway | http://localhost:8787 | JSON-RPC `/mcp`、`/healthz`、`/api/state` |
| postgres | `localhost:55432` | 库 `warehouse`，schema `analytics` |
| 只读扫描账号 | `veristack_ro / veristack_ro` | 仅 SELECT |

从宿主机扫描种子仓库（DuckDB postgres 扩展已在镜像内预装）：

```bash
uv run veristack scan \
  --source "postgresql://veristack_ro:veristack_ro@localhost:55432/warehouse" \
  --table orders_dirty --schema analytics --workspace /tmp/pg --min-score 80
# 78.6 < 80 → 退出码 3（被拒）；去掉 --min-score 80 则通过并列出 5 个 HIGH finding
```

经网关扫描（可审计路径，证据进入同一账本，随后写操作按同一键门禁）：

```bash
curl -s http://127.0.0.1:8787/mcp -H 'content-type: application/json' -d '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"scan_source","arguments":{"connection_ref":"VERISTACK_PG_DSN","table":"orders_dirty","schema":"analytics"}}}'
```

`VERISTACK_PG_DSN` 已在 compose 的 gateway 环境里定义；Agent 只传别名，永远看不到 DSN。

从网关容器内部扫描（容器网络里主机名是 `postgres`）：

```bash
docker compose -f deploy/docker/docker-compose.yml exec gateway \
  veristack scan --source "postgresql://veristack_ro:veristack_ro@postgres:5432/warehouse" \
  --table analytics.orders --workspace /tmp/pg
```

校验账本、停止：

```bash
docker compose -f deploy/docker/docker-compose.yml exec gateway \
  veristack gateway verify --project /data --state-dir /data/gateway
docker compose -f deploy/docker/docker-compose.yml down        # 保留数据卷
docker compose -f deploy/docker/docker-compose.yml down -v     # 连数据卷一起删
```

## 不用 Docker 的本地路径

```bash
cd /Users/jackson/veristack
make gateway-demo        # 18 事件：2 拦截 + 2 待审批，全部走真实 proxy
make gateway-verify      # 校验同一条账本链
uv run veristack gateway serve --project . --policy veristack.policy.yaml --port 8787
uv run veristack console --gateway-url http://127.0.0.1:8787 --port 8788   # 另一个终端
```

`make gateway-demo` 会重置 `.veristack/gateway`，确保 `make gateway-verify` 校验的是刚跑出的那条链。
