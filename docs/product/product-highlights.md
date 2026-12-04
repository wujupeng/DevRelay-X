# DevRelay-X 产品亮点介绍

## 一句话介绍

**DevRelay-X 是面向企业 AI 软件研发的“交付中继 + 编排控制面 + 治理与证据平台”。**

它把 AI 编程从一次性的代码生成，升级为可控制、可追踪、可验证、可审计的软件交付流程。

## 1. 产品亮点总览

| 亮点 | 价值 |
|---|---|
| AI Coding Agent Relay | 统一连接 Agent 与模型 |
| Evidence-Driven Delivery | 用证据而不是聊天结果验收 |
| G0–G6 Gate | 建立可执行的研发质量门 |
| Isolated Workspace | 防止 AI 代码修改污染主环境 |
| Runtime Factory | 本地/远程模型统一抽象 |
| Remote GPU | 企业内网共享 GPU |
| 3B Model Adaptation | 让 4 GB 级 GPU 也能参与编码任务 |
| Tool Governance | 控制文件、Shell、搜索等能力 |
| Planner / Scheduler | 从单 Agent 走向项目级编排 |
| Bounded Iteration | 自动修复但不会无限循环 |
| Memory / Context | 项目级上下文持续复用 |
| Audit | 全链路可追溯 |
| Git Evidence | 代码最终状态可验证 |

## 2. 最大亮点：AI 不再自己给自己打分

传统 Agent：

    Agent:
    “代码已经完成，测试通过。”

DevRelay-X：

    Agent
      |
      v
    Execution
      |
      v
    Test
      |
      v
    Git
      |
      v
    Evidence
      |
      v
    Gate Engine
      |
      +--> PASS
      +--> FAIL
      +--> BLOCKED

因此：

> **“Agent 说完成”与“系统接受完成”是两个不同事件。**

## 3. Evidence First

DevRelay-X 把 Evidence 从“日志附件”提升成核心对象。

一次研发任务可以形成：

    Task
     |
    Run
     |
    Workspace
     |
    Runtime
     |
    Execution
     |
    Test
     |
    Git
     |
    Evidence
     |
    Gate

项目管理者不需要只相信 Agent 的文字总结。

## 4. G0–G6 研发质量门

    G0 Environment
    G1 Workspace
    G2 Task
    G3 Execution
    G4 Test
    G5 Git
    G6 Evidence

它们解决一个关键问题：

> **“测试通过”到底能不能证明这次交付真的完成？**

必须证明环境、workspace、任务、执行、测试、Git 和 Evidence 都可信。

## 5. 企业内网 AI Coding

企业最敏感的通常不是模型，而是源码。

DevRelay-X 可以把模型执行放在企业内部：

    Developer
       |
       v
    DevRelay-X
       |
       v
    Internal Node
       |
       v
    Internal GPU
       |
       v
    Local Ollama

代码可以留在内部网络，减少直接把源码提交给公共模型 API 的依赖。

## 6. 远程 GPU 变成共享研发基础设施

一台闲置 GPU 主机可以通过 Node Agent 变成：

> **受控 AI Coding GPU Node**

Control Plane 只需要使用标准 runtime 能力：

- health；
- capabilities；
- models；
- metrics；
- inference；
- stream；
- cancellation。

这使 GPU 从“某个人电脑上的模型服务”升级为可管理的研发基础设施。

## 7. 4 GB GPU 也能进入 AI Coding

当前真实验证使用：

    RTX A400 4 GB
    qwen2.5-coder:3b

真实链路：

    DevRelay-X
        |
    HTTPS/Bearer/SSE
        |
    Node Agent
        |
    Ollama
        |
    qwen2.5-coder:3b
        |
    RTX A400

P3-REAL-A400-09 已完成连续真实推理和 Agent E2E 验证。

这说明 DevRelay-X 可以把不同等级的内部计算资源纳入统一 Relay。

## 8. Remote GPU 不暴露 Ollama

安全设计：

    Control Plane
         |
         | authenticated HTTPS
         v
      Node Agent :8765
         |
         | localhost
         v
      Ollama :11434

而不是：

    LAN
     |
     +------> Ollama :11434

这样可以把身份认证、请求控制、job lifecycle、SSE、cancellation 和 metrics 集中在 Node Agent 边界。

## 9. 小模型结构化编程

3B 级模型在复杂代码编辑中容易出现输出边界混乱和修改目标不明确。

DevRelay-X 支持：

    ===FILE: path===
    ...
    ===ENDFILE===

    ===INSERT: path===
    ...
    ===ENDINSERT===

让模型输出可以被 Relay 解析成明确的文件操作。

## 10. 失败不是结束，而是反馈

传统：

    Test failed
        |
        v
    人工处理

DevRelay-X：

    Test failed
        |
        v
    Failure Feedback
        |
        v
    Bounded Iteration
        |
        v
    Correction
        |
        v
    Test
        |
        +--> PASS
        +--> FAIL

每一次修复都有独立证据。

## 11. 项目级 Agent，而不是单次 Prompt

Planner + Dependency Graph + Scheduler 使系统可以从：

    “帮我改一个文件”

升级到：

    Project
      |
      +-- Task A
      |
      +-- Task B
      |      |
      |      +-- depends on A
      |
      +-- Task C
             |
             +-- depends on B

这才是企业软件研发需要的 Agent 编排。

## 12. 工具能力可治理

Agent 可以使用文件读取、文件写入、文件编辑、Bash、Search，但“能调用工具”不等于“能做任何事情”。

例如：

    Read file
       |
       +-- workspace file -> ALLOW
       |
       +-- secret file -> DENY

    Bash
       |
       +-- approved action -> ALLOW
       |
       +-- dangerous action -> DENY

## 13. 全链路可审计

一次任务可以回答：

- 哪个任务？
- 哪个 Run？
- 哪个 Agent？
- 哪个模型？
- 哪个 runtime？
- 哪个 workspace？
- 哪些工具？
- 修改了哪些文件？
- 测了什么？
- Git commit 是什么？
- 为什么 PASS？
- 为什么 FAIL？
- 为什么 BLOCKED？

## 14. 与普通 AI Coding 工具的区别

| 能力 | 普通 AI Coding | DevRelay-X |
|---|---:|---:|
| 代码生成 | ✓ | ✓ |
| Agent 执行 | ✓ | ✓ |
| 工具调用 | ✓ | ✓ |
| 隔离 workspace | 部分 | ✓ |
| Runtime 抽象 | 部分 | ✓ |
| Remote GPU | 部分 | ✓ |
| Planner | 部分 | ✓ |
| Scheduler | 少见 | ✓ |
| Bounded Iteration | 部分 | ✓ |
| Evidence | 弱 | **核心能力** |
| Gate Engine | 少见 | **核心能力** |
| Agent 禁止自宣告 PASS | 少见 | **核心原则** |
| Git 验收 | 部分 | ✓ |
| 审计 | 部分 | ✓ |
| 企业内网模型 | 部分 | ✓ |

## 15. 产品价值

### 对开发人员

减少重复测试、重复检查、手工管理模型、手工切换 GPU 和手工整理证据。

### 对技术负责人

可以看到当前任务、Run、模型、测试、Gate 和风险。

### 对项目经理

最重要的是：

> **不需要相信“AI 说完成了”，而是看系统证据。**

### 对企业

建立：

> **AI Coding → AI Engineering → AI Software Delivery**

的基础设施。

## 16. 产品发展方向

未来可以扩展：

- 多 Agent；
- 多模型路由；
- GPU Pool；
- 企业权限体系；
- SSO；
- 多租户；
- 更强的项目级 Planner；
- CI/CD 集成；
- Jira/禅道/飞书/企业微信；
- 制品管理；
- 自动发布审批；
- 企业级审计；
- 成本与 GPU 使用分析。

## 17. 产品定位总结

DevRelay-X 最核心的价值不是“让 AI 写更多代码”，而是：

> **让 AI 写代码这件事情进入企业软件工程的控制体系。**

从：

    Prompt
      |
      v
    Code

升级为：

    Requirement
        |
        v
    Plan
        |
        v
    Authorized Agent
        |
        v
    Model
        |
        v
    Tools
        |
        v
    Workspace
        |
        v
    Tests
        |
        v
    Git
        |
        v
    Evidence
        |
        v
    Governance Gates
        |
        v
    Accepted Delivery

这就是 DevRelay-X 的产品核心。
