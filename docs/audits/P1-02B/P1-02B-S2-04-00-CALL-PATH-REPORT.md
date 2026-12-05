# P1-02B-S2-04-00 真实调用路径报告

- 阶段：S2-04-00（S04-05 真实调用路径）
- 目标链路：`.17 → .3 → .2 → Ollama`
- 性质：**只读**；未执行推理任务；未关闭 TLS 校验；未绕过 Bearer；未开启 `.17→.2` 直连；未改 Ollama 监听。
- 时间：2026-12-05（CST）

## 1. 逐段结果

| 段 | 目标 | 实测 | 判定 |
|---|---|---|---|
| `.17 → .3` 控制入口 | 通过 DevRelay 控制 API 提交任务 | `.3` 仅 `127.0.0.1:8011` 的 `/`、`/health`；`.17→.3:8011` **Timeout**；`.3:443/8765` 为 nginx/FDEC preview（非 DevRelay） | **FAIL** |
| `.3` RemoteGpuRuntimeAdapter | `.3` 调 `.2` Agent | 运行代码 `~/DevRelay-X/drx/runtime/remote_gpu.py` **不存在** | **FAIL** |
| `.3 → .2` Agent HTTPS | 严格 TLS + Bearer 健康可达 | 会话期 `.3→.2:8765` OPEN：`HEALTH 200`（`51f9f4d, ONLINE, runtime_available=true, mock_only=false, backend=ollama`）；无会话 Refused | **HOLD（可用但不持续）** |
| TLS 校验 | 使用受信 CA bundle 严格验证 | `.3` 用 `trusted-ca.pem` 成功 200；该 CA 为**临时 CA**（notAfter 2026-12-12） | **HOLD（临期）** |
| Bearer 认证 | 无/错 Token 拒绝 | 实测 `NOAUTH 401`、`BADTOK 401` | **PASS** |
| `.2 → Ollama` | loopback 调用 | Ollama `active`，仅 `127.0.0.1:11434` | **PASS（连通）/未执行推理** |
| 协议版本 | `protocol_version=2` 一致 | `.2`（51f9f4d）health/capabilities **无 `protocol_version`**；`.3` 运行版无 v2 | **FAIL** |
| 模型一致 | `.3` 请求模型 = `.2` 实有模型 | `.3 remote.yaml = qwen2.5-coder:1.5b`；`.2` 仅 `3b` | **FAIL** |
| completion status / done / done_reason | 完整 v2 字段 | 部署版 `51f9f4d` 缺少 v2 语义（历史实测无 done_reason）；本次未推理 | **FAIL/HOLD** |
| 区分真实 vs Mock | 服务端标识 | `.2` health `mock_only=false, backend=ollama`（字段可区分） | **PASS（字段）/端到端未达** |

## 2. 端到端结论

**`.17 → .3 → .2 → Ollama` 真实链路当前 = FAIL。** 断点：
1. `.17→.3` 无 DevRelay 控制 API（8011 仅 loopback；443/8080/8765 为其它服务）。
2. `.3` 运行代码无 `RemoteGpuRuntimeAdapter`。
3. `.2` Agent 非常驻（user unit + `Linger=no`），无会话即 Refused。
4. 协议版本不一致（`.2` 无 `protocol_version`；S1/HARDEN 未部署）。
5. 模型不一致（1.5b vs 3b）。
6. `.2` 白名单/UFW 与 `.17` 实际源 `192.168.168.207` 不匹配（若强行直连会被拒）。

## 3. 未执行项（合规说明）

- **未执行任何真实推理任务**（本阶段禁止）。因此“`.2` 单点真实推理能力”记为 **HOLD（未验证）**，不以单点成功冒充端到端成功。
- 未关闭 TLS 校验、未绕过 Bearer、未开放 `.2:11434`、未建立 `.17→.2` 直连。

## 4. S04-05 判定

| 项 | 判定 |
|---|---|
| `.17→.3` 控制入口 | **FAIL** |
| `.3` adapter | **FAIL** |
| `.3→.2` HTTPS（会话期） | **PASS/N/A→HOLD（不持续）** |
| TLS 严格校验 | **PASS（当前临时 CA）/HOLD（临期）** |
| Bearer 401 | **PASS** |
| 协议 v2 一致 | **FAIL** |
| 模型一致 | **FAIL** |
| 端到端真实链路 | **FAIL** |

**结论：现状不能构成可用真实链路；必须先完成 S2-04-01/02/03/04，方可进行 S2-04-05 真实推理闭环验收。**