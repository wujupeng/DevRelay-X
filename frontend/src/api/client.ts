import {
  dedupeAndSort,
  type EventPage,
  type RunDetail,
  type RunSummary,
  type TaskDetail,
  type TaskSummary,
  type WorkbenchEvent,
} from "./types";

export function normalizeBase(url: string): string {
  const value = (url || "http://127.0.0.1:8000").trim();
  return value.replace(/\/+$/, "");
}

async function getJSON<T>(url: string): Promise<T> {
  const response = await fetch(url, { headers: { Accept: "application/json" } });
  if (!response.ok) throw new Error(`HTTP ${response.status} for ${url}`);
  return (await response.json()) as T;
}

export async function fetchTasks(base: string): Promise<TaskSummary[]> {
  const body = await getJSON<{ tasks: TaskSummary[] }>(`${normalizeBase(base)}/api/v1/tasks`);
  return body.tasks ?? [];
}

export async function fetchTask(base: string, taskId: string): Promise<TaskDetail> {
  return getJSON<TaskDetail>(`${normalizeBase(base)}/api/v1/tasks/${encodeURIComponent(taskId)}`);
}

export async function fetchRuns(base: string, taskId?: string): Promise<RunSummary[]> {
  const query = taskId ? `?task_id=${encodeURIComponent(taskId)}` : "";
  const body = await getJSON<{ runs: RunSummary[] }>(`${normalizeBase(base)}/api/v1/runs${query}`);
  return body.runs ?? [];
}

export async function fetchRun(base: string, runId: string): Promise<RunDetail> {
  return getJSON<RunDetail>(`${normalizeBase(base)}/api/v1/runs/${encodeURIComponent(runId)}`);
}

export async function fetchRunEvents(
  base: string,
  runId: string,
  afterSeq = 0,
  limit = 500,
): Promise<EventPage> {
  const body = await getJSON<EventPage>(
    `${normalizeBase(base)}/api/v1/runs/${encodeURIComponent(runId)}/events?after_seq=${afterSeq}&limit=${limit}`,
  );
  return { events: dedupeAndSort(body.events ?? []), next_seq: body.next_seq ?? afterSeq };
}

export interface EventStreamHandlers {
  onEvent: (event: WorkbenchEvent) => void;
  onStatus?: (status: "connecting" | "open" | "error" | "closed") => void;
}

/**
 * Real event stream: SSE when available, cursor polling fallback.
 * Maintains its own cursor (last seq) and de-duplicates by event_id.
 */
export class EventStream {
  private lastSeq: number;
  private source: EventSource | null = null;
  private stopped = false;
  private pollTimer: ReturnType<typeof setInterval> | null = null;
  private readonly seen = new Set<string>();

  constructor(
    private readonly base: string,
    private readonly runId: string,
    private readonly handlers: EventStreamHandlers,
    initialSeq = 0,
  ) {
    this.lastSeq = initialSeq;
  }

  start(): void {
    this.stopped = false;
    if (typeof EventSource !== "undefined") {
      this.openSSE();
    } else {
      this.startPolling();
    }
  }

  getLastSeq(): number {
    return this.lastSeq;
  }

  private openSSE(): void {
    if (this.stopped) return;
    this.handlers.onStatus?.("connecting");
    const url =
      `${normalizeBase(this.base)}/api/v1/events/stream` +
      `?run_id=${encodeURIComponent(this.runId)}&after_seq=${this.lastSeq}`;
    const source = new EventSource(url);
    this.source = source;
    source.onopen = () => this.handlers.onStatus?.("open");
    source.onmessage = (message: MessageEvent<string>) => this.ingest(message.data);
    source.onerror = () => {
      this.handlers.onStatus?.("error");
      source.close();
      if (this.source === source) this.source = null;
      // Manual reconnect with the same Last-Event-ID semantics (after_seq=lastSeq).
      if (!this.stopped) {
        setTimeout(() => this.openSSE(), 500);
      }
    };
  }

  private startPolling(): void {
    this.handlers.onStatus?.("open");
    const tick = async (): Promise<void> => {
      if (this.stopped) return;
      try {
        const page = await fetchRunEvents(this.base, this.runId, this.lastSeq);
        for (const event of page.events) this.emit(event);
      } catch {
        this.handlers.onStatus?.("error");
      }
    };
    void tick();
    this.pollTimer = setInterval(tick, 1000);
  }

  private ingest(raw: string): void {
    try {
      this.emit(JSON.parse(raw) as WorkbenchEvent);
    } catch {
      /* malformed SSE frame ignored, never crashes the UI */
    }
  }

  private emit(event: WorkbenchEvent): void {
    if (!event || typeof event.event_id !== "string") return;
    if (this.seen.has(event.event_id)) return;
    this.seen.add(event.event_id);
    if (typeof event.seq === "number" && event.seq > this.lastSeq) this.lastSeq = event.seq;
    this.handlers.onEvent(event);
  }

  stop(): void {
    this.stopped = true;
    this.source?.close();
    this.source = null;
    if (this.pollTimer) clearInterval(this.pollTimer);
    this.pollTimer = null;
    this.handlers.onStatus?.("closed");
  }
}