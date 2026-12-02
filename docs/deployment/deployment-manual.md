# DevRelay-X 部署手册

## 1. 文档目的

本文用于指导 DevRelay-X 从开发环境部署到可运行的企业内网研发环境。

部署目标：

- Control Plane 可运行；
- Local Coding Agent 可运行；
- 本地 Runtime 可用；
- 可选 Remote GPU Node 可用；
- Ollama 保持受控网络边界；
- Evidence 和 Gate Engine 正常工作；
- 服务可以独立于人工登录会话运行。

## 2. 推荐部署拓扑

    企业研发网络
           |
           v
    +----------------+
    | DevRelay-X     |
    | Control Plane  |
    | + Agent        |
    +-------+--------+
            |
      HTTPS / authenticated
            |
            v
    +----------------+
    | Remote Node    |
    | GPU Runtime    |
    +-------+--------+
            |
       localhost only
            |
            v
       Ollama:11434
            |
            v
        RTX GPU

不要采用 Client → LAN → GPU:11434 这种直接暴露 Ollama 的架构，除非经过专门安全设计和验收。

## 3. 主机角色

| 角色 | 作用 |
|---|---|
| Control Plane | Project/Task/Run/Evidence/Gate |
| Coding Agent | 受控代码执行 |
| Local Runtime | 本机模型推理 |
| Remote Node | 远程 GPU 受控入口 |
| Ollama | GPU 主机本地模型后端 |
| Git Repository | 源码与版本管理 |

## 4. 基础环境

### Control Plane

建议：

- Python 3.12+
- Git
- SQLite
- Linux / Windows / macOS 均可作为开发环境，具体能力以实际测试矩阵为准。

### GPU Node

建议：

- Linux；
- NVIDIA 驱动；
- 可工作的 CUDA 用户态库；
- Ollama；
- 目标模型；
- Node Agent；
- systemd 或等价服务管理。

## 5. 安装代码

Linux：

    git clone https://github.com/wujupeng/DevRelay-X.git
    cd DevRelay-X
    python3.12 -m venv .venv
    source .venv/bin/activate
    python -m pip install --upgrade pip
    python -m pip install -e ".[dev]"

Windows PowerShell：

    git clone https://github.com/wujupeng/DevRelay-X.git
    cd DevRelay-X
    py -3.12 -m venv .venv
    .\.venv\Scripts\Activate.ps1
    python -m pip install --upgrade pip
    python -m pip install -e ".[dev]"

## 6. 初始化配置

    drx init

配置文件通常位于 ~/.devrelay-x/。

不要把 API token、Bearer token、HMAC secret、私钥和管理员凭据写入 Git。

## 7. 本地 Runtime

    drx runtime health
    drx runtime models

必须确认返回的是实际配置模型，而不是 Mock。

## 8. 创建任务

    drx task create DRX-DEPLOY-001 \
      --project-id demo \
      --project-name Demo \
      --repository /srv/project/demo \
      --title "Deployment smoke test" \
      --objective "Verify deployment path" \
      --acceptance-criterion "Configured tests pass"

然后：

    drx task show DRX-DEPLOY-001

## 9. Agent 启动

    drx agent run DRX-DEPLOY-001

运行完成后：

    drx run show <run-id>
    drx run evidence <run-id>
    drx gate show <run-id>

## 10. Remote GPU Node

### 10.1 Node 原则

Node 应：

- 独立服务运行；
- 不依赖人工 RDP/MSTSC 会话；
- 使用认证；
- 提供 HTTPS；
- 提供 SSE；
- 管理任务生命周期；
- 对 Ollama 做本机 loopback 调用。

### 10.2 Ollama

推荐：

    127.0.0.1:11434

检查：

    curl http://127.0.0.1:11434/api/tags
    ollama list
    ollama ps

不要把 0.0.0.0:11434 作为默认生产部署。

### 10.3 Node Agent

Node Agent 可监听独立端口，例如 8765，但实际允许来源必须由应用认证 + 主机防火墙双重约束。

生产目标：

    Control Plane IP -> Node:8765 ALLOW
    其他来源          -> Node:8765 DENY
    Control Plane     -> Node:11434 DENY
    其他来源          -> Node:11434 DENY

### 10.4 Windows GPU

Windows GPU 节点的 RDP/MSTSC 仅用于人工管理。

**不得把 RDP 会话作为推理通道。**

关闭 RDP 会话后，Node 和推理任务仍应可以继续运行。

### 10.5 Linux GPU

建议使用 systemd：

    sudo systemctl enable --now devrelay-node.service
    sudo systemctl status devrelay-node.service

Node 不应通过错误的 Requires=ollama.service / After=ollama.service 形成不必要的生命周期绑定。

如果 Node 只需要访问 Ollama，而不是控制 Ollama 生命周期，应使用健康检查和重试机制，而不是把两个独立服务绑定成同一故障域。

## 11. A400 3B 模型验证

目标模型示例：

    qwen2.5-coder:3b

必须验证：

    mock=false
    backend=ollama
    model=qwen2.5-coder:3b
    status=completed

GPU 证据应来自：

    nvidia-smi
    ollama ps

不能用“请求成功”代替“GPU 真推理”。

## 12. HTTPS / Bearer / SSE

Node 远程推理应经过：

    HTTPS
      +
    Bearer authentication
      +
    SSE streaming

错误 token 应返回 401；正确 token 应返回 200。SSE 最终必须与 request/job/model/backend/mock identity 对齐。

## 13. 部署验收

基础：

    python -m pytest -q
    ruff check .
    mypy drx

Runtime：

- health PASS；
- capabilities PASS；
- models PASS；
- metrics PASS；
- inference PASS；
- SSE PASS；
- cancellation PASS。

Governance：

- G0–G6 全部有可信证据。

Security：

- Ollama loopback；
- Node authenticated；
- 未授权来源拒绝；
- 敏感路径拒绝；
- unknown tool action 拒绝；
- remote fallback 不静默。

## 14. 发布前检查

    [ ] Git working tree clean
    [ ] Tests PASS
    [ ] Ruff PASS
    [ ] Mypy PASS
    [ ] Governance regression PASS
    [ ] Remote GPU real inference PASS
    [ ] Agent E2E PASS
    [ ] G0-G6 PASS
    [ ] Evidence complete
    [ ] No secret in repository
    [ ] No unauthorized LAN exposure
    [ ] Rollback plan ready
    [ ] Release tag prepared

## 15. 回滚

出现 Gate regression、authentication failure、data corruption、tool policy bypass、remote fallback bypass 或 repeated service crash 时：

1. 停止发布；
2. 保存 Evidence；
3. 回退到上一个已验证 commit；
4. 恢复服务；
5. 做 smoke test；
6. 重新执行 G0–G6。

原则：

> 先恢复可验证状态，再定位根因。

## 16. 安全提醒

管理员密码、API token、Bearer token、SSH 私钥等一旦出现在聊天记录、日志或工单中，应视为可能泄露并立即轮换。

## 17. A400 当前验收基线

P3-REAL-A400-09 已验证：

- 3 次 HTTPS/SSE 真实推理完成；
- mock=false；
- backend=ollama；
- qwen2.5-coder:3b；
- GPU 峰值约 99%；
- Node/Ollama restart count 均为 0；
- Agent E2E completed；
- G0–G6 全部通过。

该节点可作为后续部署回归基线，但不能把一次验收结果直接等同于所有生产环境均已验证。
