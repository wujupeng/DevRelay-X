# P1-02B-S2-04-00 验收矩阵

- 阶段：S2-04-00
- 状态列说明：**当前**（2026-12-05 只读核查）/ **目标**（后续 S2-04-01..05 完成后）。

## 1. 现状与目标总表

| 编号 | 验收项 | 当前 | 目标 | 证据/方法 |
|---|---|---|---|---|
| A1 | `.17` 分支/HEAD/工作区可追溯 | PASS | PASS | `git rev-parse`（79a0770，clean） |
| A2 | `.3` 运行版本 = 交付基线 | FAIL | PASS | 当前 `main@36f32c2`；目标部署 S1+HARDEN |
| A3 | `.2` 运行版本 = 交付基线 | FAIL | PASS | 当前 `51f9f4d`（非 git）；目标按基线重建 |
| A4 | S1 completion v2 已部署 | FAIL | PASS | `.2` capabilities 无 `protocol_version`；`.3` 无 adapter |
| A5 | 模型一致（3b） | FAIL | PASS | `.3=1.5b` vs `.2=3b` |
| B1 | Agent 常驻（脱离 SSH） | FAIL | PASS | user unit + `Linger=no`；断 SSH ≥30min 8765 持续 |
| B2 | Agent 最小权限 | FAIL | PASS | 当前 debian(sudo/docker)；目标专用低权限用户 |
| B3 | GPU 访问可用 | PASS | PASS | RTX A400，4094MiB，驱动 550.163.01 |
| B4 | Ollama 仅 loopback | PASS | PASS | `127.0.0.1:11434` |
| C1 | `.2` 证书未过期 | HOLD | PASS | 当前 `notAfter 2026-12-12`（≈7 天） |
| C2 | 正规 CA（非临时） | FAIL | PASS | 当前临时测试 CA |
| C3 | `.3` 控制面服务端证书 | FAIL | PASS | 当前无服务端证书/HTTP loopback |
| C4 | `.17` 信任 CA | FAIL | PASS | 当前无实配置/未入根存储 |
| C5 | CA 私钥来源可控 | HOLD | PASS | 当前 UNKNOWN（S2-02-01） |
| D1 | `.17→.3` 控制入口可达 | FAIL | PASS | 当前 8011 仅 loopback；443/8765 非 DevRelay |
| D2 | `.3` RemoteGpuRuntimeAdapter | FAIL | PASS | 当前运行代码无 `remote_gpu.py` |
| D3 | `.3→.2` 持续可达 | HOLD/FAIL | PASS | 会话期 200；无会话 Refused |
| D4 | TLS 严格校验 | PASS（临时 CA） | PASS（正规 CA） | `.3` 用 cacert 200；禁 verify=False |
| D5 | Bearer 认证 | PASS | PASS | NOAUTH/BADTOK 401；正确 200 |
| D6 | `.17` 源地址白名单匹配 | FAIL | PASS | 实际 `192.168.168.207` vs 白名单 `192.168.2.17` |
| D7 | `.2` UFW 8765 精确源 | FAIL | PASS | 当前 `/24`；目标 `.3/32` |
| D8 | `.2` 11434 无 LAN 放行 | HOLD | PASS | 当前 3 个 `/24` 放行（loopback 缓解） |
| E1 | 端到端 `.17→.3→.2→Ollama` | FAIL | PASS | 见 CALL-PATH 报告 |
| E2 | done/done_reason/completion_status | FAIL | PASS | 部署版无 v2 字段 |
| E3 | 异常 fail-closed | 设计已定 | PASS | 负向测试（越权/测试失败/证据缺失）在 V0.1 已验证；真实链路待 S2-04-05 |
| F1 | 无未知服务/端口冲突 | HOLD | PASS | `.3` FDEC 8765 / hbx 8080 / nginx 443 为既有服务，需确认不冲突 |
| F2 | 生产未变更（本阶段） | PASS | PASS | 仅只读；未改配置/服务/TLS/Token/UFW/Ollama |

## 2. 阶段性验收（S2-04-01..05）

| 阶段 | 验收标准（摘要） |
|---|---|
| S2-04-01 常驻化/最小权限 | 断 SSH ≥30min，8765 持续 LISTEN；重启自启；服务用户无 sudo/docker；GPU 可用 |
| S2-04-02 PKI/TLS | 正规 CA；`.2/.3` 叶子 SAN/EKU 正确；`.3/.17` 严格验证通过；旧 CA 退役；错误证书/SAN 拒绝 |
| S2-04-03 控制 API/`.17` 接入 | `.17→.3` 任务 API（TLS+Bearer）可用；仅 `.17` 源放行；无/错 Token 401；端口不冲突 |
| S2-04-04 版本/模型/协议对齐 | `.2/.3` 部署基线；`protocol_version=2`；模型 3b 一致；v2 终态字段完整 |
| S2-04-05 真实推理闭环 | 真实 `done_reason=stop`；CodingActions→测试→Diff→Evidence→Gate 依据真实证据判定；异常 fail-closed |

## 3. 本阶段判定

- S04-01：**FAIL**（版本/协议/模型不一致）
- S04-02：**FAIL**（非常驻/权限过大）
- S04-03：**HOLD**（临期、无 `.3` 证书、`.17` 未信任、CA 私钥 UNKNOWN）
- S04-04：**FAIL**（控制面不可达 + 端口被非 DevRelay 服务占用）
- S04-05：**FAIL**（端到端不可用；未执行推理）
- S04-06：**FAIL**（源地址与白名单/UFW 不匹配）
- 整体：**HOLD**（只读审计完成；存在多项阻断，须按 S2-04-01..05 分别授权修复）