# P1-02B-S2-04-00 节点清单与版本一致性

- 阶段：S2-04-00（S04-01 三机版本一致性 / S04-02 Agent 常驻能力）
- 性质：**只读**。未修改 `.2/.3` 服务、用户、组、systemd、linger、TLS、Token、防火墙、路由、Ollama；未部署；未推理；未 commit/push。
- 时间：2026-12-05（CST）

## 1. GitHub 与 `.17` 源码基线

| 项 | 值 |
|---|---|
| `origin/main` | `00d5ef20d29e109989d69111c1985f808a785ff4` |
| `origin/fix/p1-02-static-quality` | `09fab9d7700a309d9256f29ea70a41a8116dc55e` |
| `origin/fix/p1-02b-s1-completion-protocol` | `79a0770dcddb7c39d0c0e8a89183a38a0ba1644f` |
| `.17` 当前分支 | `feature/p1-02b-v01-controlled-practice`（本地，未推送）|
| `.17` HEAD | `79a0770dcddb7c39d0c0e8a89183a38a0ba1644f`（含 S1+HARDEN）|
| `.17` 工作区 | clean |
| `.17` 实际 IPv4 | `192.168.168.207/24`（本地连接*11）、`192.168.1.92/24`（LAN）|
| `.17`→`.2/.3` 路由 | 网关 `192.168.168.1`（本地连接*11），源地址 `192.168.168.207` |
| `.17` 实客户端配置 | **无** `~/.config/devrelay-x`；仅示例 yaml |

> 注意：GitHub 存在 `79a0770` 不代表 `.2/.3` 已部署。生产节点均未部署该提交（见下）。

## 2. `.3` 控制节点

| 项 | 值 | 判定 |
|---|---|---|
| OS/内核 | Debian 13 (trixie)，`6.12.101+deb13-amd64` | PASS |
| 部署目录 | `/home/debian/DevRelay-X` | — |
| 运行分支/HEAD | `main` / `36f32c2967b76201c51b219424a44a85c8f79e9c` | **FAIL（非基线）** |
| `drx/runtime/remote_gpu.py`（RemoteGpuRuntimeAdapter） | **不存在** | **FAIL** |
| 控制 API（`drx/api.py`） | 仅 `@app.get("/")`、`@app.get("/health")` | **FAIL（无任务控制面）** |
| 监听 | `127.0.0.1:8011`（uvicorn pid 1175，仅 loopback） | HOLD（`.17` 不可达） |
| 预期模型（remote.yaml） | `qwen2.5-coder:1.5b`，endpoint `https://192.168.2.2:8765`，expected Node-002 | **FAIL（与 `.2` 3b 不一致）** |
| 其它监听 | `0.0.0.0:443` nginx；`*:8080` hbx-control（control-server）；`*:8765` fdec（preview-server，node） | HOLD（端口占用/非 DevRelay） |
| 证书 | 仅 `trusted-ca.pem`（信任根），**无服务端证书/私钥** | HOLD |
| S1 completion protocol v2 | **未部署** | **FAIL** |
| 是否含 `79a0770` | `git cat-file` 不存在 | **FAIL** |

## 3. `.2` GPU 推理节点

| 项 | 值 | 判定 |
|---|---|---|
| OS/内核 | Debian 13 (trixie)，`6.12.118+deb13-amd64` | PASS |
| Agent unit | **user unit** `~/.config/systemd/user/devrelay-a400-gpu-node.service`（enabled；active(running)，MainPID 随会话变化） | **FAIL（依赖会话）** |
| 运行用户 | `debian`（groups 含 `27(sudo)`、`1003(docker)`、`44(video)`） | **HOLD（权限过大）** |
| `Linger` | **`no`** | **FAIL** |
| 运行代码目录 | `/home/debian/.local/src/devrelay-x-51f9f4d`（**非 git 部署包**） | — |
| 运行 Commit | `51f9f4d9c775269fe4fa91cf14bfee8f16c2502f`（`DRX_GPU_NODE_COMMIT_SHA`） | **FAIL（非基线，无 v2）** |
| Ollama | active，`0.40.19`，监听 `127.0.0.1:11434` | PASS |
| 模型 | 仅 `qwen2.5-coder:3b`（1.9GB） | PASS（但与 `.3` 配置 1.5b 不一致） |
| GPU | `RTX A400`，驱动 `550.163.01`，4094 MiB，17 MiB used，0% util，37℃ | PASS |
| Agent 监听 | `192.168.2.2:8765`（会话存活时） | HOLD（非 loopback，依赖会话） |
| GPU 设备权限 | `/dev/nvidia0,nvidiactl,nvidia-uvm…` 为 `666 root:root` | HOLD（任意本地用户可用） |
| `allowed_sources` | `192.168.2.3/32`、**`192.168.2.17/32`** | FAIL（`.17` 实际源 192.168.168.207 不匹配） |
| TLS 证书 | CN=192.168.2.2，issuer 临时 CA，SAN IP:192.168.2.2，EKU serverAuth，`notAfter 2026-12-12` | HOLD/BLOCKER（临期） |
| 私钥权限 | `agent.key` 600 debian:debian | PASS（但临时 CA 私钥 UNKNOWN） |

## 4. 三机版本矩阵

| 节点 | 运行/工作版本 | 含 S1/HARDEN | 是否部署 79a0770 | 说明 |
|---|---|---|---|---|
| `.17` | `feature/p1-02b-v01-controlled-practice@79a0770` | 是 | 否（仅开发工作区） | 源仓库 |
| `.3` | `main@36f32c2`（运行）；Gate-A 目录 `09fab9d`（未运行） | 否 | 否 | 无 adapter、无控制面 |
| `.2` | 非 git 部署包 `51f9f4d` | 否 | 否 | 无 protocol_version |

## 5. S04-01/02 结论

| 检查项 | 判定 |
|---|---|
| `.17` 分支/HEAD/工作区 | PASS |
| `.3` 运行版本 = 基线 | **FAIL**（36f32c2） |
| `.2` 运行版本 = 基线 | **FAIL**（51f9f4d，非 git） |
| S1 completion protocol 已部署 | **FAIL（.2/.3 均无）** |
| `protocol_version` 在 health/capabilities 一致 | **FAIL**（`.2` capabilities 无该字段） |
| `.3/.2` 模型一致 | **FAIL**（1.5b vs 3b） |
| Agent 常驻（脱离 SSH） | **FAIL**（user unit + `Linger=no`，journal 随会话 Started/Stopped） |
| Agent 运行用户最小权限 | **FAIL/HOLD**（debian 含 sudo/docker） |
| GPU 访问 | PASS（可用；设备 666 为安全瑕疵） |
| Agent 监听/端口 | `192.168.2.2:8765`，会话期（HOLD） |

**总体：S04-01 FAIL（版本/协议/模型不一致）、S04-02 FAIL（非常驻/权限过大）。**