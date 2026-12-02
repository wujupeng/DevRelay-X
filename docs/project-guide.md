# DevRelay-X 项目详细说明

## 1. 项目定位

DevRelay-X 是一个 **AI 软件交付中继、编排、治理与证据平台**。

它不是单纯的聊天机器人，也不是一个把 LLM API 包装成代码生成接口的 SDK。核心目标，是把“AI 帮我写代码”升级为：

任务定义 → 权限与策略 → 隔离工作区 → 模型推理 → 工具执行 → 测试 → Git 状态 → 证据固化 → G0–G6 验收 → PASS / FAIL / BLOCKED

因此，DevRelay-X 更接近 AI 软件研发的 **Control Plane + Delivery Relay**。

## 2. 解决的问题

传统 AI 编程工具通常把一次任务理解成：

1. 给模型一个 Prompt；
2. 模型生成代码；
3. Agent 修改文件；
4. 跑测试；
5. 告诉用户“完成了”。

这种模式存在工程问题：

- Agent 自己描述“成功”不等于项目真的成功；
- 代码生成、文件修改、测试和 Git 状态可能来自不同上下文；
- 模型失败后容易发生无边界重试；
- 远程 GPU 与本地 Runtime 缺少统一抽象；
- Shell、文件、搜索等工具容易被过度授权；
- 项目状态、证据和最终验收难以追溯；
- “测试通过”不一定意味着最终被接受的代码就是测试时的代码；
- 远程推理失败时如果偷偷 fallback 到 Mock，会形成假成功。

DevRelay-X 将这些问题纳入统一工程控制面。

## 3. 核心设计原则

### 3.1 Agent 不是验收者

Agent 可以分析任务、调用模型、修改工作区、执行允许工具、运行测试和产生执行结果。

Agent **不能自行宣布最终 PASS**。

最终接受状态必须由 Gate Engine 根据持久化 Evidence 计算。

### 3.2 Fail-Closed

Gate 状态：

- true = 已验证通过；
- false = 已验证失败；
- null = 无法验证。

缺失必需证据不能自动转换成 PASS。

### 3.3 权限显式化

工具不是“给 Agent 一个 shell 就全部开放”。

工具能力、路径、敏感文件、高风险操作和策略动作都必须受到控制。

### 3.4 Git 是证据的一部分

最终验收同时关注：

- 初始 Git 状态；
- 最终 Git 状态；
- changed files；
- diff；
- commit；
- workspace identity。

### 3.5 Remote Fallback 必须显式

远程 GPU 不可用时不能静默切换到另一个模型或 Mock，然后把结果报告成真实成功。

## 4. 总体架构

    Control Plane
          |
          +-- Planner / Dependency Graph
          +-- Scheduler / Iteration / Retry
          +-- Context / Memory / Audit
          |
          v
      Coding Agent
          |
          +-- Workspace + Git
          +-- Tool Dispatcher
          +-- Model Runtime Factory
          |
          +--------------------+
          |                    |
          v                    v
    Local Runtime        Remote GPU Runtime
          |                    |
          +----------+---------+
                     v
                Test Runner
                     |
                     v
                  Evidence
                     |
                     v
                 Gate Engine
                G0 ... G6
                     |
             PASS / FAIL / BLOCKED

Control Plane 负责 Project、Task、Run、持久化、Evidence 和 Gate。Agent 负责执行，但不能自我授予 PASS。

## 5. 核心模块

### Control Plane

负责：

- Project；
- Task；
- Run；
- 状态持久化；
- Evidence；
- Gate；
- Audit。

### Local Coding Agent

在受控 workspace 中执行研发任务。工作区与控制仓库隔离。

### Model Runtime

统一模型执行接口，可连接本地 HTTP-compatible runtime 和经过认证的远程 GPU runtime。

### Runtime Factory

根据显式配置创建 runtime，把 Agent 与具体模型后端解耦。

### Planner / Dependency Graph

将复杂研发任务拆解成有依赖关系的子任务。

### Scheduler

负责 bounded concurrency、duplicate execution prevention、任务状态和依赖调度。

### Iteration / Retry

允许测试失败后进入有限次数修复，每次 iteration 都保留执行证据。

### Tool Dispatcher

统一调度 File Read、File Write、File Edit、Bash、Search 等能力，并执行 policy/capability 控制。

### Context / Memory

提供 full context、retrieval context、summarized context、project/workspace scoped memory、conflict detection 和 signature handling。

Memory 不能覆盖安全策略和 Gate。

### Audit Logger

记录 runtime、planner、scheduler、iteration、tool、policy、memory、context、gate 等控制事件。

## 6. G0–G6 治理模型

| Gate | 含义 | 典型验证 |
|---|---|---|
| G0 | Environment | Python、Git、runtime、依赖 |
| G1 | Workspace | 工作区身份、隔离、路径 |
| G2 | Task | 任务目标、验收标准 |
| G3 | Execution | Agent/model/tool 执行 |
| G4 | Test | 测试与结果 |
| G5 | Git | diff、changed files、commit |
| G6 | Evidence | Evidence 完整性与绑定 |

只有必需 Gate 全部具有可信验证证据，才能得到 PASS。

## 7. 安全边界

当前安全模型包括：

- 默认拒绝未知 policy action；
- workspace-relative path validation；
- 敏感文件保护；
- shell capability 控制；
- Agent 不拥有最终验收权限；
- Git push/merge/deploy 不作为隐式 Agent 能力；
- Remote GPU 使用专用 Node Agent；
- Ollama native API 不需要直接暴露给业务 LAN；
- remote fallback 必须显式；
- iteration 有上限；
- memory/context 不得覆盖 policy/gate。

## 8. Remote GPU 架构

推荐链路：

    DevRelay Control Plane
            |
            v
    RemoteGpuRuntimeAdapter
            |
       HTTPS + Bearer + SSE
            |
            v
      Remote Node Agent
            |
            v
       localhost:11434
            |
            v
          Ollama
            |
            v
         GPU Model

Node Agent 是受控远程推理入口，Ollama 不是业务网络 API。

## 9. RTX A400 4 GB / 3B 模型适配

当前真实验证已经证明：

- HTTPS/Bearer/SSE 链路可用；
- mock=false；
- backend=ollama；
- model=qwen2.5-coder:3b；
- GPU 可以真实执行推理；
- Agent E2E 可以完成；
- G0–G6 可以全部通过。

P3-REAL-A400-09 又解决了重复 user-scoped Ollama 与 system Ollama 争用端口的问题。

性能指标必须来自实际采样，不应从端到端耗时虚构 tokens/s。

## 10. Coding Output Protocol

3B 模型适配支持结构化输出：

    ===FILE: src/example.py===
    print("hello")
    ===ENDFILE===

    ===INSERT: src/example.py===
    # additional code
    ===ENDINSERT===

该协议不能绕过 path validation、workspace boundary、Git evidence、test 和 Gate Engine。

## 11. 一次完整研发任务

    Create Task
        |
        v
    Validate G0-G2
        |
        v
    Create isolated workspace
        |
        v
    Planner / Scheduler
        |
        v
    Agent + Runtime
        |
        v
    Tool execution
        |
        v
    Code changes
        |
        v
    Tests
        |
        +---- FAIL ----> bounded iteration
        |                    |
        |                    v
        |                correction
        |                    |
        |                    v
        +----------------> tests
        |
        v
    Git evidence
        |
        v
    Evidence persistence
        |
        v
    G0-G6
        |
        +---- PASS
        +---- FAIL
        +---- BLOCKED

## 12. 项目适用场景

### 企业研发中心

统一管理 AI coding agent、模型、workspace、测试和交付证据。

### 内网研发环境

模型和代码可以保持在内部网络，减少敏感源代码离开企业边界的需要。

### GPU 共享

通过 Remote GPU Runtime 将闲置 GPU 节点变成受控模型服务。

### 自动化修复

测试失败后自动进入有限 iteration，而不是无限循环。

### 软件交付审计

每个 Run 可以关联 Agent、模型、workspace、工具、测试、Git、Evidence 和 Gate Decision。

## 13. 当前项目状态

DevRelay-X 已完成核心能力建设和真实 A400 推理验证，正在进入最终发布收口阶段。

不能把“代码能力已经具备”与“最终 Release 已冻结”混为一谈。正式发布仍应以完整回归、安全边界回归、PR 合并、Release Gate 和 Release Tag 完成最终闭环。

## 14. 推荐阅读

1. 本文：项目与架构；
2. docs/deployment/deployment-manual.md：部署；
3. docs/operations/operations-manual.md：运行维护；
4. docs/product/product-highlights.md：产品介绍；
5. docs/security-boundary.md：安全边界；
6. docs/evidence-model.md：证据模型；
7. docs/state-machine.md：状态机；
8. docs/remote-gpu-node-acceptance.md：远程 GPU 验收。
