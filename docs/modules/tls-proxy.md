# TLS Proxy 模块

> 代码：`src/openbiliclaw/tls_proxy.py`；部署说明：[`docs/https-deployment.md`](../https-deployment.md)。

## 定位

TLS Proxy 是默认关闭的 LAN / self-managed HTTPS 入口。它在 `:8443` 终止 TLS，并把
HTTP/1.1 与 WebSocket 流量转发到本机或 Compose 内网的 FastAPI。它不提供公网网关所需的
ACME、WAF、通用路由、限流或多 upstream 能力。

公网域名部署使用仓库根目录的 `docker-compose.https.yml` Caddy overlay。它是部署层的并列
入口，不调用 `tls_proxy.py`、不读取 `[tls_proxy]`，也不会改变本模块的默认关闭语义：Caddy
自动管理公网证书并通过共享 loopback 转发到 FastAPI；本模块继续负责本地 CA / 自有证书的
LAN 场景。两者不应同时启用。

## 已实现功能

| 能力 | 状态 | 约束 |
|---|---|---|
| 同步启动准备 | ✅ | 证书检查、SSL context、socket bind 全部成功后才启动后台线程 |
| HTTP/1.1 转发 | ✅ | GET/POST/PUT/PATCH/DELETE/OPTIONS/HEAD；请求 chunked body 拒绝；请求体受最大字节上限约束（超限 `413` 并关闭连接）；所有未完整消费请求体即提前拒绝的分支（含 Host/Origin/方法/私钥路径/非法 Content-Length/未知方法 `send_error` 及携带未消费请求体的本地端点）统一返回 `Connection: close` 并关闭连接，防止 Keep-Alive 失步与 HTTP Request Smuggling |
| 转发头与 Host 校验 | ✅ | 剥离客户端伪造的 `X-Forwarded-For`/`X-Real-IP`/`Forwarded`/`X-Forwarded-Proto`/`X-Forwarded-Host`，强制写入真实对端 IP 的 `X-Forwarded-For` 与 `X-Forwarded-Proto: https`；校验 `Host` 命中证书/配置 SAN 且拒绝非回环对端伪造回环 `Host`（`421`） |
| 握手隔离与防冻死 | ✅ | 监听 socket 使用 `do_handshake_on_connect=False`，在工作线程设置握手超时后显式执行 `do_handshake()`，单连接 0 字节挂起不阻塞主 accept 线程 |
| WebSocket | ✅ | 真实 Upgrade 握手后先排空 `rfile`/`HTTPResponse.fp` 预读缓冲，再双向 raw relay 并处理 `SSLSocket.pending()`；隧道结束即关闭连接，不回到 HTTP keep-alive 解析 |
| Origin/Host 防护 | ✅ | HTTPS Web Origin 与 Host host+port 精确匹配；Chrome / Firefox / Safari（`safari-web-extension://`）扩展 scheme |
| Cookie 加固 | ✅ | 保留重复 `Set-Cookie`，TLS 出口补 `Secure` |
| 本地 CA | ✅ | 显式 opt-in 自动生成；证书下载仅公开 `ca.crt` / `ca.crl` |
| 健康检查 | ✅ | `GET/HEAD /healthz` 不依赖 CA/CRL 下载文件且不返回秘密；其他方法 405 并关闭连接 |
| SAN 漂移检测 | ✅ | 现有证书缺配置 SAN 时 fail loudly，从不静默覆盖 |
| Docker profile | ✅ | `docker compose --profile tls`，SAN 与端口由明确环境变量传入 |

公网 Caddy overlay 的 Compose 合并、证书持久化和访问门禁由
[`docs/https-deployment.md`](../https-deployment.md) 记录，不属于本模块公开 API。

## 数据流

```text
TLS client
  → parse Host + Origin / validate SAN Host & reject foreign Web origin
  → terminate TLS (worker thread with handshake timeout)
  → strip spoofed forwarding headers; inject real peer X-Forwarded-For + X-Forwarded-Proto: https; preserve validated HTTPS/extension Origin
  → forward to connectable API host (0.0.0.0→127.0.0.1, ::→::1)
  → strip hop-by-hop response headers / preserve duplicates / Secure cookies
  → TLS client
```

## 公开 API

| API | 说明 |
|---|---|
| `create_tls_proxy_server(...) -> ThreadingHTTPServer` | 同步校验证书、加载 TLS 并绑定 socket；不进入 serving loop |
| `start_tls_proxy(...) -> ThreadingHTTPServer` | 在调用线程执行 `serve_forever()`，适合独立容器入口 |
| `backend_connect_host(api_host) -> str` | 把 wildcard bind host 转成可连接 loopback |
| `ProxyHandler` | HTTP/1.1 / WebSocket handler；通常不由外部直接实例化 |

证书、Origin 和 header helper 以下划线开头，仅供模块实现与测试使用，不是兼容性 API。

## 失败语义

- TLS 配置为 enabled 时，缺少 `cryptography`、cert/key 半残、SAN 不匹配、证书不可解析、
  key 不匹配、SSL 初始化或端口绑定失败都会阻止 `serve-api` 启动。
- 已存在的证书/私钥永不被自动覆盖。
- 没有配置远程 SAN 的自动证书仅承诺 localhost，不承诺远程 IP/hostname 可用。
- 代理错误不会使未启用 TLS 的默认 HTTP 路径发生变化。

## 测试

`tests/test_tls_proxy.py` 覆盖配置 round-trip/CLI、IPv4/IPv6 Origin、证书生成与 SAN 漂移、
同步启动失败、真实 HTTPS GET/POST/HEAD、重复 Secure cookie、私钥拒绝和 WebSocket 双向帧中继。
