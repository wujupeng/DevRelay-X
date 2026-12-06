import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { EventStream } from "./client";
import { dedupeAndSort, type WorkbenchEvent } from "./types";

class MockEventSource {
  static instances: MockEventSource[] = [];
  url: string;
  onopen: (() => void) | null = null;
  onmessage: ((message: { data: string }) => void) | null = null;
  onerror: (() => void) | null = null;
  closed = false;

  constructor(url: string) {
    this.url = url;
    MockEventSource.instances.push(this);
  }

  close(): void {
    this.closed = true;
  }

  emit(data: string): void {
    this.onmessage?.({ data });
  }

  fail(): void {
    this.onerror?.();
  }
}

function event(id: string, seq: number, type = "model.started"): WorkbenchEvent {
  return {
    event_id: id,
    seq,
    task_id: "T-1",
    run_id: "RUN-1",
    action_id: null,
    event_type: type,
    source: "TEST_FIXTURE",
    payload: {},
    occurred_at: "2026-12-06T00:00:00Z",
    recorded_at: "2026-12-06T00:00:00Z",
    previous_digest: "",
    event_digest: "",
  };
}

describe("EventStream (TEST_FIXTURE)", () => {
  beforeEach(() => {
    MockEventSource.instances = [];
    (globalThis as unknown as { EventSource: unknown }).EventSource = MockEventSource;
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
    delete (globalThis as unknown as { EventSource?: unknown }).EventSource;
  });

  it("receives SSE events and de-duplicates by event_id", () => {
    const received: WorkbenchEvent[] = [];
    const stream = new EventStream("http://fixture", "RUN-1", {
      onEvent: (e) => received.push(e),
    });
    stream.start();
    const source = MockEventSource.instances[0];
    source.emit(JSON.stringify(event("a", 1)));
    source.emit(JSON.stringify(event("b", 2)));
    source.emit(JSON.stringify(event("b", 2)));
    expect(received.map((e) => e.event_id)).toEqual(["a", "b"]);
    expect(stream.getLastSeq()).toBe(2);
    stream.stop();
  });

  it("reconnects with Last-Event-ID cursor (after_seq) after an error", () => {
    const stream = new EventStream("http://fixture", "RUN-1", { onEvent: () => {} });
    stream.start();
    const first = MockEventSource.instances[0];
    first.emit(JSON.stringify(event("a", 5)));
    first.fail();
    vi.advanceTimersByTime(600);
    expect(MockEventSource.instances.length).toBe(2);
    expect(MockEventSource.instances[1].url).toContain("after_seq=5");
    stream.stop();
  });

  it("stable de-duplication + ordering", () => {
    const ordered = dedupeAndSort([event("x", 3), event("x", 3), event("y", 1), event("z", 2)]);
    expect(ordered.map((e) => e.event_id)).toEqual(["y", "z", "x"]);
  });
});