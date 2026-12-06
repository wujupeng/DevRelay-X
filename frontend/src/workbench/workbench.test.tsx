import { fireEvent, render, screen, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import WorkbenchView from "./WorkbenchView";
import type { WorkbenchEvent } from "../api/types";

function fixtureEvent(
  id: string,
  seq: number,
  type: string,
  source: string,
  payload: Record<string, unknown> = {},
): WorkbenchEvent {
  return {
    event_id: id,
    seq,
    task_id: "T-1",
    run_id: "RUN-1",
    action_id: (payload.action_id as string) ?? null,
    event_type: type,
    source,
    payload,
    occurred_at: "2026-12-06T00:00:00Z",
    recorded_at: "2026-12-06T00:00:00Z",
    previous_digest: "",
    event_digest: "",
  };
}

const EVENTS: WorkbenchEvent[] = [
  fixtureEvent("e1", 1, "model.started", "AI_GENERATED", { token: "SECRET_TOKEN_VALUE" }),
  fixtureEvent("e2", 2, "model.completed", "AI_GENERATED", { model: "qwen2.5-coder:3b" }),
  fixtureEvent("e3", 3, "action.started", "AI_GENERATED", { tool: "create_file", path: "a.txt" }),
  fixtureEvent("e4", 4, "action.completed", "AI_GENERATED", { tool: "create_file" }),
  fixtureEvent("e5", 5, "file.created", "AI_GENERATED", {
    path: "a.txt",
    operation: "created",
    before_sha256: null,
    after_sha256: "after-sha-aaa",
    action_id: "ACT-1",
    diff_ref: "actions.json",
  }),
  fixtureEvent("e6", 6, "file.modified", "AI_GENERATED", {
    path: "a.txt",
    operation: "modified",
    before_sha256: "after-sha-aaa",
    after_sha256: "after-sha-bbb",
    action_id: "ACT-2",
    diff_ref: "actions.json",
  }),
  fixtureEvent("e7", 7, "test.started", "AUTOMATED_SCRIPT", { stage: "run" }),
  fixtureEvent("e8", 8, "test.completed", "AUTOMATED_SCRIPT", {
    framework: "pytest",
    exit_code: 0,
    passed: true,
    tests_run: 17,
  }),
  fixtureEvent("e8", 8, "test.completed", "AUTOMATED_SCRIPT", {
    framework: "pytest",
    exit_code: 0,
    passed: true,
    tests_run: 17,
  }),
  fixtureEvent("e9", 9, "gate.changed", "AUTOMATED_SCRIPT", { gate_id: "G0_ENVIRONMENT", status: "pass", reason: "ok" }),
  fixtureEvent("e10", 10, "gate.changed", "AUTOMATED_SCRIPT", { gate_id: "G4_TEST", status: "fail", reason: "tests failed" }),
  fixtureEvent("e11", 11, "evidence.created", "AUTOMATED_SCRIPT", { evidence_id: "EV-1", result: "fail" }),
  fixtureEvent("e12", 12, "run.completed", "AUTOMATED_SCRIPT", { state: "failed", gate_decision: "fail" }),
  fixtureEvent("e13", 13, "weird.unknown", "UNKNOWN", { note: "future event" }),
  fixtureEvent("e14", 14, "model.started", "UNKNOWN", { password: "P@ssw0rd" }),
];

function ok(data: unknown) {
  return { ok: true, status: 200, json: async () => data } as unknown as Response;
}

function installFetch() {
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    if (url.includes("/events")) {
      return ok({ events: EVENTS, next_seq: 14 });
    }
    if (url.includes("/api/v1/tasks?")) {
      return ok({ tasks: [{ id: "T-1", title: "Fixture 任务", status: "in_progress", requirement_id: "R-1" }] });
    }
    if (/\/api\/v1\/tasks\/[^/]+$/.test(url)) {
      return ok({ id: "T-1", title: "Fixture 任务", status: "in_progress", requirement_id: "R-1", objective: "fixture objective" });
    }
    if (url.includes("/api/v1/runs?")) {
      return ok({ runs: [{ id: "RUN-1", task_id: "T-1", status: "verifying", runtime_id: "remote_gpu:qwen2.5-coder:3b", model: "qwen2.5-coder:3b" }] });
    }
    if (/\/api\/v1\/runs\/[^/]+$/.test(url)) {
      return ok({ id: "RUN-1", task_id: "T-1", status: "verifying", runtime_id: "remote_gpu:qwen2.5-coder:3b", model: "qwen2.5-coder:3b", failure_reason: "" });
    }
    if (url.length && url.endsWith("/api/v1/tasks")) {
      return ok({ tasks: [{ id: "T-1", title: "Fixture 任务", status: "in_progress", requirement_id: "R-1" }] });
    }
    return ok({});
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

function renderWorkbench() {
  return render(
    <MantineProvider>
      <WorkbenchView baseUrl="http://fixture" initialView="tasks" language="zh-CN" live={false} />
    </MantineProvider>,
  );
}

describe("WorkbenchView (TEST_FIXTURE, isolated)", () => {
  beforeEach(() => installFetch());
  afterEach(() => vi.unstubAllGlobals());

  it("1/2 shows task list and run id from the real API shape", async () => {
    renderWorkbench();
    expect(await screen.findByText("Fixture 任务")).toBeInTheDocument();
    expect(await screen.findByText("RUN-1")).toBeInTheDocument();
    expect((await screen.findAllByText(/Task ID: T-1/)).length).toBeGreaterThan(0);
  });

  it("3 renders real event types in the timeline", async () => {
    renderWorkbench();
    expect((await screen.findAllByText("model.started")).length).toBeGreaterThan(0);
    expect(screen.getAllByText("file.created").length).toBeGreaterThan(0);
  });

  it("6/7 restores history on mount and de-duplicates repeated events", async () => {
    renderWorkbench();
    await screen.findByText("test.completed");
    // duplicate e8 (same event_id) must render once
    expect(screen.getAllByText("test.completed")).toHaveLength(1);
  });

  it("8 shows multiple sources including non-AI", async () => {
    renderWorkbench();
    expect((await screen.findAllByText("AI_GENERATED")).length).toBeGreaterThan(0);
    expect(screen.getAllByText("UNKNOWN").length).toBeGreaterThan(0);
    expect(screen.getAllByText("AUTOMATED_SCRIPT").length).toBeGreaterThan(0);
  });

  it("9/10 shows file before/after SHA and diff (new file before=null)", async () => {
    renderWorkbench();
    await screen.findByText("file.modified");
    expect((await screen.findAllByText(/after-sha-aaa/)).length).toBeGreaterThan(0);
    expect(screen.getAllByText(/null/).length).toBeGreaterThan(0);
    expect(screen.getAllByText(/after-sha-aaa → after-sha-bbb/).length).toBeGreaterThan(0);
  });

  it("11/12 shows test result and G0-G6 gate status", async () => {
    renderWorkbench();
    await screen.findAllByText(/pytest/);
    expect(screen.getAllByText("通过").length).toBeGreaterThan(0);
    expect(screen.getByText("G4_TEST")).toBeInTheDocument();
    expect(screen.getAllByText("fail").length).toBeGreaterThan(0);
  });

  it("13/14/15 handles UNKNOWN source, redacts secrets and unknown event types safely", async () => {
    const { container } = renderWorkbench();
    await screen.findByText("weird.unknown");
    expect(screen.getByText("未知事件类型，已安全显示")).toBeInTheDocument();
    const body = container.textContent ?? "";
    expect(body).not.toContain("SECRET_TOKEN_VALUE");
    expect(body).not.toContain("P@ssw0rd");
    expect(body).toContain("[REDACTED]");
  });

  it("preview is isolated with sandbox and viewport toggle", async () => {
    renderWorkbench();
    await screen.findByText("Fixture 任务");
    fireEvent.click(screen.getByRole("button", { name: "网页预览" }));
    const input = screen.getByLabelText("预览地址");
    fireEvent.change(input, { target: { value: "http://127.0.0.1:8060" } });
    const frame = containerFrame();
    expect(frame.getAttribute("sandbox")).toBe("allow-scripts");
    fireEvent.click(screen.getByRole("button", { name: "手机" }));
    expect(frame.parentElement?.className).toContain("mobile");

    function containerFrame(): HTMLIFrameElement {
      const element = document.querySelector("iframe");
      if (!element) throw new Error("iframe not found");
      return element as HTMLIFrameElement;
    }
  });
});

void within;