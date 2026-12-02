# DevRelay-X 故障与运维手册

## 1. 运维原则

故障处理优先级：

1. 保证安全；
2. 保证状态可解释；
3. 保留 Evidence；
4. 恢复服务；
5. 定位根因；
6. 再进行优化。

禁止：

- 为了让任务显示 PASS 而删除 Evidence；
- 用 Mock 结果替代真实推理；
- 删除失败 Run；
- 绕过 Gate；
- 直接修改状态数据库制造 PASS；
- 在没有证据的情况下宣称“已恢复”。

## 2. 日常巡检

### Control Plane

    drx runtime health

检查 API、runtime、model、数据库、workspace 和 Git。

### Node

    systemctl status devrelay-node.service
    journalctl -u devrelay-node.service -n 200 --no-pager

检查 active、restart count、listening port、authentication 和 Ollama health。

### GPU

    nvidia-smi
    ollama ps

关注 GPU utilization、VRAM、GPU process、模型 GPU 状态和 OOM。

## 3. 故障分类

| 类别 | 典型表现 |
|---|---|
| Control Plane | API 不启动、DB 错误 |
| Workspace | 路径错误、隔离失败 |
| Model Runtime | health/model/inference 失败 |
| Node | 连接失败、401、5xx |
| SSE | stream 中断 |
| GPU | OOM、驱动异常 |
| Ollama | 服务停止、模型不存在 |
| Tool | policy deny、path deny |
| Test | 测试失败 |
| Git | dirty、commit mismatch |
| Gate | BLOCKED / FAIL |
| Evidence | 缺失、绑定失败 |
| Scheduler | 重复执行、依赖卡住 |

## 4. 故障诊断总流程

    用户报告故障
          |
          v
    确认 Run ID / Task ID
          |
          v
    查看 Gate
          |
          v
    查看 Evidence
          |
          v
    判断 Control Plane / Agent / Runtime / Node
          |
          v
    检查日志
          |
          v
    检查网络
          |
          v
    检查模型
          |
          v
    检查 GPU
          |
          v
    恢复
          |
          v
    最小验证
          |
          v
    新 Evidence

## 5. Node 无法连接

检查：

    systemctl status devrelay-node.service
    ss -lntp | grep 8765
    curl -k https://127.0.0.1:8765/health

然后从 Control Plane：

    nc -vz <node-ip> 8765

如果 TCP 不通：

1. 检查服务；
2. 检查监听地址；
3. 检查主机防火墙；
4. 检查网络 ACL；
5. 检查源 IP allowlist。

不要为了快速解决问题直接开放整个 /24。

## 6. 401 Unauthorized

检查：

- Bearer token 是否存在；
- token 是否正确；
- token 是否过期；
- 客户端是否把 token 发送到正确 Node；
- 是否存在多个 Node 配置。

验证目标：

    正确 token -> 200
    错误 token -> 401
    无 token   -> 401

不要在日志中打印完整 token。

## 7. SSE 中断

典型原因：

- Node 进程重启；
- upstream Ollama 断开；
- proxy timeout；
- socket reset；
- client cancellation；
- job 状态与 stream 不一致。

确认 request_id、job_id、model、backend、mock、status 一致。

如果 stream 中断：

1. 保存原始错误；
2. 不转换成 mock；
3. 检查 job 最终状态；
4. 判断是否可安全重试；
5. 产生新的 Evidence。

## 8. Ollama 故障

检查：

    systemctl status ollama
    curl http://127.0.0.1:11434/api/tags
    ollama list
    ollama ps

如果 Ollama 重启，不应因为错误的 systemd dependency chain 把 Node 一起停止。

推荐：

    Node
     |
     +-- health check --> Ollama
     |
     +-- retry/backoff
     |
     +-- job failure/recovery

而不是：

    Node Requires Ollama
          |
          +-- Ollama restart
                  |
                  +-- Node stop

## 9. 重复 Ollama 服务争用端口

典型表现：

- 11434 already in use；
- system Ollama 正常；
- user-scoped Ollama 也启动；
- Node 随 Ollama restart；
- 服务反复重启。

排查：

    ss -lntp | grep 11434
    ps aux | grep -i ollama
    systemctl status ollama
    systemctl --user status ollama

确认 system service 与 systemd --user service 是否同时存在。

修复原则：

1. 保留唯一正式 Ollama 服务实例；
2. 停用重复 user-scoped service；
3. 移除错误的 Node lifecycle dependency；
4. 重启后重新验证。

验收：

    Ollama restart count = 0
    Node restart count = 0
    3 consecutive real inference = PASS
    Agent E2E = PASS
    G0-G6 = PASS

P3-REAL-A400-09 已完成该类故障的真实根因闭环。

## 10. GPU OOM

检查：

    nvidia-smi
    ollama ps

关注模型大小、context length、max tokens、并发任务和其他 GPU process。

优先：

1. 降低并发；
2. 降低 context；
3. 降低 max tokens；
4. 确认模型规格；
5. 清理异常进程；
6. 重新做真实推理。

不要把 OOM 改成 Mock。

## 11. Agent E2E 失败

不要重复执行几十次。

先查看：

    drx run show <run-id>
    drx run evidence <run-id>
    drx gate show <run-id>

按照 G0 → G1 → G2 → G3 → G4 → G5 → G6 顺序定位。

- G0 fail：环境问题；
- G1 fail：workspace 隔离问题；
- G2 fail：任务定义/acceptance criterion 问题；
- G3 fail：Agent/runtime/tool 执行问题；
- G4 fail：测试失败；
- G5 fail：Git 状态不符合要求；
- G6 fail：Evidence 不完整或不可信。

## 12. BLOCKED 与 FAIL

### BLOCKED

表示当前无法获得完成验收所需的证据。

例如：

- GPU 节点离线；
- 防火墙权限不可用；
- 必要环境变量缺失；
- 外部依赖不可访问。

处理：补齐环境 → 重新执行 → 重新采集 Evidence。

### FAIL

表示已有证据证明验收条件失败。

处理：定位根因 → 修复 → 新 Run → 重新测试 → 重新 Gate。

## 13. Git 故障

Dirty workspace：

    git status --short
    git diff --stat

先判断修改是否属于当前 Run。不要直接 git reset --hard，除非已确认修改可以丢弃且有必要 Evidence/备份。

Commit mismatch：

    git rev-parse HEAD
    git status --short
    git log -1 --oneline

Gate 中的 commit identity 必须与最终被验收 workspace 一致。

## 14. Tool Policy Denied

如果出现 policy denied、path denied 或 capability denied，不要直接关闭 policy。

确认：

1. 工具是否真的需要；
2. action 是否注册；
3. path 是否在 workspace；
4. 是否触碰敏感文件；
5. 是否有授权。

Denied 是安全机制的一部分，不是普通错误。

## 15. Scheduler 重复执行

如果同一 Task 出现两个 RUNNING：

1. 停止进一步派发；
2. 查 Scheduler state；
3. 查 task lock/idempotency；
4. 查 Run evidence；
5. 判断是否存在重复 worker；
6. 修复后只保留可信 Run。

不要让两个 Agent 同时修改同一 workspace。

## 16. Memory / Context 异常

如果模型使用了错误记忆，检查：

- project scope；
- workspace scope；
- memory signature；
- conflict resolution；
- context strategy。

Memory 可以辅助决策，但不能覆盖 policy、task acceptance 或 Gate。

## 17. 服务重启策略

普通服务：

    status
      -> logs
      -> health
      -> restart
      -> health
      -> smoke test

生产故障不要连续反复 restart。先保存时间、Run ID、request ID、job ID、journal、GPU 状态、Git 状态和 Gate 状态，再恢复。

## 18. 灾备与回滚

保存：

- 可部署 commit；
- 数据库备份；
- runtime configuration；
- Node configuration；
- TLS material；
- token rotation record；
- Evidence export。

回滚：

    Stop
      |
    Backup evidence
      |
    Select last known-good commit
      |
    Deploy
      |
    Health
      |
    Smoke test
      |
    G0-G6
      |
    Resume

## 19. 安全事故

如果管理员密码、API token、Bearer token、SSH key 等秘密被暴露：

1. 停止继续传播；
2. 轮换凭据；
3. 撤销旧 token；
4. 检查访问日志；
5. 检查异常任务；
6. 重新验证 Node；
7. 重新验证 G0-G6。

聊天记录中出现过的管理员凭据也应按泄露处理。

## 20. 运维验收

恢复后至少执行：

    python -m pytest -q
    ruff check .
    mypy drx

然后做最小真实链路：

    HTTPS
      -> Bearer
      -> Node
      -> Ollama
      -> GPU
      -> SSE
      -> completed
      -> Evidence
      -> G0-G6

只有恢复链路重新产生可信 Evidence，才可以关闭故障。

## 21. 运维记录模板

    Incident ID:
    Date:
    Operator:
    Affected component:
    First observed:
    Run ID:
    Request ID:
    Job ID:

    Symptom:

    Initial evidence:

    Root cause:

    Change made:

    Validation:

    Tests:

    GPU evidence:

    G0-G6:

    Rollback required:

    Final status:

    Follow-up:

## 22. 最重要的运维规则

> **不要为了让系统看起来正常而删除故障证据。**

DevRelay-X 的价值之一，就是让系统能够回答：

- 为什么失败？
- 哪一步失败？
- 谁执行的？
- 用的什么模型？
- 改了什么？
- 测了什么？
- Git 最终是什么状态？
- 为什么最终 PASS / FAIL / BLOCKED？

这比单纯让 Agent “继续跑”更重要。
