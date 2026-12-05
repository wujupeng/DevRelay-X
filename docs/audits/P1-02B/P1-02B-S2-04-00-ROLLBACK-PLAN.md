# P1-02B-S2-04-00 回滚方案（设计）

- 阶段：S2-04-00
- 性质：设计；未执行任何变更/回滚。

## 1. 通用原则
- 变更前**全量快照**：unit、代码目录、配置、证书/CA、UFW 规则、监听端口、版本 SHA。
- **一次只变更一项**（C1→C2→C3→C4→C5），每项验收通过再进入下一项。
- 避免新旧服务同时占用同一端口（尤其 `.2:8765`、`.3` 的 443/8080/8765 既有服务）。
- 双证书/双 CA 过渡：先分发“旧+新”信任 bundle，再切服务端证书，最后退役旧材料。

## 2. 逐项回滚

### C1 `.2` 常驻化回滚
1. 停止并禁用新 system unit（或关闭 linger，视方案）。
2. 恢复旧 user unit 文件与 `daemon-reload`。
3. 恢复代码/配置所有权与备份目录。
4. `systemctl --user enable --now devrelay-a400-gpu-node.service`。
5. 校验 8765 在会话期恢复监听、health 200。
- 判据：新服务无法在断开 SSH ≥30min 保持监听 / 启动失败 / GPU 不可用。

### C2 TLS/PKI 回滚
1. 恢复旧 `agent.crt/agent.key` 与旧 `trusted-ca.pem`。
2. 恢复客户端 `ca_bundle_file` 指向旧 bundle。
3. reload/重启服务加载旧证书。
4. 校验 `.3→.2` 握手 200、`.17→.3`（若已建）200。
- 判据：新证书链验证失败、SAN/主机不匹配、客户端不信任、服务启动失败。
- 注意：若已吊销旧证书则不可回切，需重新签发。

### C3 `.3` 控制 API 回滚
1. 停止新控制面服务/端口监听。
2. 恢复原 `devrelay-x-api`（仅 `/health@127.0.0.1:8011`）。
3. 移除 `.17` 客户端配置。
4. 确认未占用 FDEC 8765 / hbx 8080 / nginx 443。
- 判据：端口冲突、TLS/鉴权失败、任务 API 异常。

### C4 版本/模型/协议对齐回滚
1. 恢复 `.2` 旧部署包（`51f9f4d`）与 `.3` 旧代码（`36f32c2`）。
2. 恢复 `remote.yaml`（旧 model/endpoint）。
3. 恢复服务启动方式（沿用 C1 前的 user unit 或 C1 后的 system unit，保持一致）。
4. 校验健康与既有行为。
- 判据：健康失败、协议不兼容、模型加载失败、Gate 误判。

### C5 真实推理回滚
- 无生产变更；停止受控测试任务、清理测试 workspace；不自动 commit/push。

## 3. 快照与校验
- 快照内容：`systemctl --user cat`（`.2`）、`/etc/systemd/system` 新 unit、代码目录、`~/.config/devrelay-x/a400`、`ufw status numbered`、`ss -ltn`、`git rev-parse`。
- 回滚后校验：`ss` 端口、health 200/401、`openssl verify`、版本 SHA 与部署记录一致。

## 4. 停机与批准
- C1/C2/C3/C4 均需短维护窗口（reload/重启）；C5 不需停机（受控测试）。
- 每项回滚操作均需项目经理批准与操作记录；不得越过授权自动回滚生产。