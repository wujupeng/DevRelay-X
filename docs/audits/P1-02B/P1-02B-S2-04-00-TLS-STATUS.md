# P1-02B-S2-04-00 TLS 与 PKI 状态

- 阶段：S2-04-00（S04-03 正规 TLS 与 PKI）
- 性质：**只读**；未生成/替换证书或 CA、未改 TLS、未导出私钥、未输出 Token。
- 时间：2026-12-05（CST）

## 1. 当前证书资产（公共信息）

| 资产 | 位置 | 元数据 | 判定 |
|---|---|---|---|
| `.2` Agent 服务端叶子 | `/home/debian/.config/devrelay-x/a400/pki/agent.crt` | Subject `CN=192.168.2.2`；Issuer `CN=DevRelay A400 temporary test CA`；SAN `IP:192.168.2.2`；EKU `TLS Web Server Authentication`；`notBefore 2026-11-28`，**`notAfter 2026-12-12`** | **临期（约 7 天）** |
| `.2` Agent 私钥 | `.../pki/agent.key` | 权限 `600 debian:debian` | PASS（权限） |
| 临时 CA 证书（`.2`） | `.../pki/trusted-ca.pem` | `CN=DevRelay A400 temporary test CA`，`CA:TRUE`，`notAfter 2026-12-12`，指纹 `66:68:A4:1E:…:A7:CF` | **临期；非正式 CA** |
| 同一临时 CA（`.3`） | `/home/debian/.config/devrelay-x/a400/trusted-ca.pem` | 与 `.2` 字节一致（同一指纹） | 使用中 |
| `.3` 服务端证书 | **不存在** | `.3` 仅信任 CA；控制 API `8011` 为 HTTP loopback | **FAIL（无 TLS 服务端）** |
| `.17` 信任 | **未建立** | 无 `~/.config/devrelay-x`；Windows 根存储未安装 DevRelay CA | **HOLD** |
| 临时 CA 私钥 | **未在 debian 可读路径发现** | `.srl` 残留表明曾在 `.2` 签发；私钥位置 **UNKNOWN** | **HOLD/BLOCKER（新 CA 前置）** |

## 2. 信任链现状

```
[DevRelay A400 temporary test CA]  (自签, CA:TRUE, notAfter 2026-12-12)
        │  (签发于 .2)
        ▼
  .2 agent.crt  SAN IP:192.168.2.2 / EKU serverAuth
        ▲
        │ verify(ca_bundle = trusted-ca.pem)
  .3 客户端配置 remote.yaml（当前未运行 adapter）

  .3 控制 API: 无服务端证书 / 无 TLS
  .17: 无 DevRelay 信任配置
```

- `.3→.2` 健康检查在 `.3` 侧使用 `ca_bundle=trusted-ca.pem` 可成功（200），证明链在当前临时 CA 下可用。
- `.17` 对 `.3` 的信任**尚未建立**（`.3` 也尚无服务端证书）。

## 3. SAN / EKU / 链 / 私钥检查

| 检查 | 结果 |
|---|---|
| `.2` SAN 与端点匹配 | **PASS**（SAN 仅 `IP:192.168.2.2`，与 `https://192.168.2.2:8765` 匹配） |
| `.2` EKU | **PASS**（serverAuth） |
| 链验证 | **PASS**（`openssl verify -CAfile trusted-ca.pem agent.crt` = OK） |
| 私钥权限 | PASS（0600 debian） |
| 私钥来源（CA） | **UNKNOWN**（S2-02-01 结论，须盘点） |
| `.3` 服务端证书/私钥 | **缺失** |
| `.17` 信任链配置 | **缺失** |

## 4. 到期与退役

- **硬截止：2026-12-12**（临时 CA 与 `.2` 叶子均到期；距今约 7 天）。
- 临时 CA **未退役**，仍为当前唯一信任根；**未部署正规新 CA**。
- 本阶段未替换、未生成、未修改任何证书/CA/Token。

## 5. S04-03 结论

| 项 | 判定 |
|---|---|
| `.2` 证书有效期 | **HOLD/BLOCKER**（2026-12-12 到期） |
| `.3` 正规服务端证书 | **FAIL**（不存在） |
| `.17` 信任新 CA | **FAIL/HOLD**（未建立） |
| SAN/EKU/链 | **PASS** |
| 私钥权限 | **PASS** |
| 旧临时 CA 到期/退役 | **FAIL**（未退役，临期） |
| CA 私钥来源可控 | **HOLD/UNKNOWN** |

**总体：S04-03 = HOLD（临期 + 无 `.3` 服务端证书 + `.17` 未信任 + CA 私钥来源 UNKNOWN）；证书本身 SAN/EKU/链/权限 PASS。**