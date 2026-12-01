# P3-REAL-A400-06 — Copilot Free CLI 执行计划

状态：READY FOR LOCAL EXECUTION  
目标仓库：wujupeng/DevRelay-X  
基线：main  
执行分支：copilot/p3-real-a400-06  
对应任务：[Issue #1](https://github.com/wujupeng/DevRelay-X/issues/1)

## 1. 执行模式

使用 GitHub Copilot CLI（Copilot Free）在用户本地 Windows 开发机运行代码 Agent，而不是 GitHub 托管的 Copilot cloud agent。CLI 可在本地仓库目录中读取、编辑、运行测试和执行 Git 操作；用户可以审阅和批准操作。Free 计划额度有限，按阶段推进。

Copilot 必须实际完成仓库内代码、测试、文档和部署/诊断脚本工作，完成后提交到独立分支并推送，创建 Pull Request 供项目经理验收。不得直接推送 main，不得自动合并。

节点边界：
- .17：Windows 本地开发机，Copilot CLI 的主要执行环境。
- .3：Debian DevRelay-X 主控节点。
- .2：Debian RTX A400 GPU 节点。
- CLI 在 .17 本地运行，不代表它已经获得 .2/.3 的 SSH 权限。没有用户实际提供的远程命令输出，不得声称远程操作已完成。
- 超级管理员已授权为真实测试进行必要修改；远程配置变更、服务重启和防火墙操作仍须先展示影响与回滚方式，并由用户明确批准执行。

## 2. Windows 11 安装 Copilot CLI

在 PowerShell 执行：

~~~powershell
winget install GitHub.Copilot
~~~

安装后：

~~~powershell
copilot --version
copilot
~~~

首次启动后在 CLI 中输入：

~~~text
/login
~~~

按 GitHub 登录流程完成认证。不要把密码、PAT、Copilot Token 写入仓库、Prompt、命令记录或日志。

如已安装 Node.js 22+，也可使用：

~~~powershell
npm install -g @github/copilot
~~~

官方文档：
- https://docs.github.com/en/copilot/how-tos/copilot-cli/set-up-copilot-cli/install-copilot-cli
- https://docs.github.com/en/copilot/get-started/cli-quickstart
- https://docs.github.com/en/copilot/how-tos/copilot-cli/use-copilot-cli/overview

## 3. 准备本地工作区

在 PowerShell 进入本地仓库目录：

~~~powershell
cd <本地 DevRelay-X 仓库目录>
git status --short --branch
git fetch origin
git switch main
git pull --ff-only origin main
git status --short --branch
git switch -c copilot/p3-real-a400-06
~~~

开始前工作区必须干净。如有用户改动，停止并保留，不得覆盖。启动 Copilot CLI 时，当前目录必须是 DevRelay-X 仓库根目录。

## 4. Copilot CLI 总任务提示词

将以下任务完整交给 Copilot CLI。先进入 Plan 模式分析，再按阶段持续实施；不要只输出计划。

~~~text
你是 DevRelay-X 仓库的实施工程师。请实际完成 GitHub Issue #1：P3-REAL-A400-06。读取仓库现有 AGENTS.md、README、架构文档、Issue #1 和本执行计划，以当前代码为唯一事实来源。不要根据旧对话猜测仓库状态。

1. 检查 git status、分支、commit graph、当前 main HEAD；核实 commit 534f0861085968d01897641534c359b362fc63df 是否存在、可达以及与当前代码的差异。禁止盲目 cherry-pick、覆盖实现或丢弃用户改动。
2. 在隔离分支 copilot/p3-real-a400-06 中工作。先完成仓库可独立完成的 Adapter、配置校验、测试、部署/诊断脚本、Evidence 采集和验收文档。不得直接修改 main。
3. Adapter 使用 POST /api/v1/inference 提交任务取得 job_id，再 GET /api/v1/jobs/{job_id}/stream 消费 SSE。保持 TLS 校验、Bearer 认证、request/job ID 校验、超时、取消、断流处理和失败终态识别。真实推理禁止 Mock fallback。
4. 模型目标 qwen2.5-coder:3b；max_output_tokens 目标 4096。核对 Node-002、.3 Runtime 与 Ollama tags。若上下文或硬件不能满足 4096，实测并记录限制，不得静默降级为 512。
5. Ollama 在 .2 必须仅绑定 127.0.0.1:11434。禁止暴露 LAN，禁止设置 0.0.0.0 或 *。添加安全配置检查和诊断，不要把凭据写入代码或日志。
6. 真实远程推理和 GPU 证据只能在确实访问 .2/.3 并执行后记录。你运行在 .17 本地；如果没有用户批准的 SSH 访问能力，不得绕过限制，不得编造远程结果。把需用户执行的远程步骤整理成可复制命令/脚本，写清影响、备份、验证、回滚。
7. 运行相关 pytest、适用测试、Ruff、strict mypy。修复本次改动引入的失败。报告实际命令、退出码、测试数、跳过数。
8. 真实 Agent E2E 验证独立 workspace、真实文件修改、pytest、失败修复闭环、G0-G6 运行时 Evidence 授权、Git commit 与 Evidence/task/run 关联、无越权访问。若无法连接真实 A400 Runtime，明确 NOT RUN/HOLD，不得以 Mock 测试冒充。
9. 维护 P3-REAL-A400-06 验收报告，分列安全、Adapter、模型配置、真实推理、GPU、Agent E2E、G0-G6、Evidence、Git 和未完成阻塞。
10. 所有证据脱敏；不得删除或覆盖用户数据。每个高风险命令先说明影响。
11. 完成后检查 git diff --check、git status 和测试结果；创建清晰 commit。只推送 copilot/p3-real-a400-06 分支，不得推送 main。推送前展示 commit 与 diff 摘要；若 CLI 请求批准，等待用户批准。随后创建指向 main 的 Pull Request，关联 Issue #1。PR 必须诚实区分已完成、未执行、HOLD；不得在 A-E 证据不完整时宣称 PASS。
12. 最后给出 PR URL、分支名、commit SHA、变更文件、测试报告、真实远程证据和剩余 HOLD 项。

请开始执行，不要只回复实施计划。
~~~

## 5. 阶段顺序与完成定义

### P0 — 仓库事实核验
核验 main HEAD、工作区、Adapter commit 可达性、实际 Node API 路由、配置来源。交付事实清单和差异，不做破坏性修改。

### P1 — Adapter 代码与本地质量门禁
修复/整合 POST submit + SSE Adapter；覆盖 TLS、Bearer、request/job ID、取消、超时、失败终态、断流、mock=false。执行 pytest、Ruff、strict mypy。

### P2 — 安全与模型配置
提供 Ollama loopback 安全配置、systemd drop-in 检查、备份/回滚脚本；统一 Node-002 与 .3 Runtime 模型名和 token 参数。真实节点变更由用户执行或在用户明确批准且连接可用时执行，不得假报。

### P3 — 真实推理
必须取得 HTTPS + Bearer + POST + SSE 真实调用证据：request_id、job_id、model_id、inference_backend=ollama、mock=false、终态、输出 token 数、首 token 延迟、总耗时、GPU 利用率/显存采样，以及 .3 无法直连 .2:11434 的证据。

### P4 — Agent E2E
真实 A400 Runtime 执行独立 workspace 开发任务；验证文件修改、pytest、失败修复闭环、G0-G6 运行时 Evidence、Git commit 关联和隔离边界。

### P5 — 推送与 PR
只推送 copilot/p3-real-a400-06；创建 PR 到 main 并关联 Issue #1；不自动合并，不关闭 Issue。只有 A-E 全部有真实 Evidence 才能 PASS，否则保持 HOLD。

## 6. 安全红线

- Ollama 11434 永远不得暴露 LAN。
- 不在仓库、commit、PR、终端输出中存储 Token、密码、私钥或证书私密内容。
- 不得绕过 TLS 校验。
- 不得用 Mock、health 或 tags 代替真实推理。
- G0-G6 PASS 必须由运行时 Evidence 支撑。
- 不得擅自 push main、自动合并、清理用户工作区或执行不可逆操作。
- 没有远程实测证据必须标记 NOT RUN/HOLD。

## 7. 项目经理验收

Copilot 完成后，项目经理按 PR diff、CI/pytest/Ruff/mypy 输出、远程原始脱敏证据、Evidence 和 commit 关联验收。Copilot 的文字总结不是 PASS 证据。
