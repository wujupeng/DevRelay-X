export type EventSourceKind =
  | "AI_GENERATED"
  | "AI_ASSISTED"
  | "HUMAN"
  | "AUTOMATED_SCRIPT"
  | "UNKNOWN"
  | "TEST_FIXTURE";

export interface WorkbenchEvent {
  event_id: string;
  seq: number;
  task_id?: string | null;
  run_id?: string | null;
  action_id?: string | null;
  event_type: string;
  source: EventSourceKind | string;
  payload: Record<string, unknown>;
  occurred_at: string;
  recorded_at: string;
  previous_digest: string;
  event_digest: string;
}

export interface TaskSummary {
  id: string;
  title: string;
  status: string;
  requirement_id: string;
}

export interface TaskDetail extends TaskSummary {
  objective?: string;
}

export interface RunSummary {
  id: string;
  task_id: string;
  status: string;
  runtime_id: string;
  model: string;
}

export interface RunDetail extends RunSummary {
  failure_reason?: string;
}

export interface EventPage {
  events: WorkbenchEvent[];
  next_seq: number;
}

export function isKnownSource(value: string): value is EventSourceKind {
  return (
    value === "AI_GENERATED" ||
    value === "AI_ASSISTED" ||
    value === "HUMAN" ||
    value === "AUTOMATED_SCRIPT" ||
    value === "UNKNOWN" ||
    value === "TEST_FIXTURE"
  );
}

/** Stable ordering + de-duplication by event_id, then seq. */
export function dedupeAndSort(events: WorkbenchEvent[]): WorkbenchEvent[] {
  const seen = new Set<string>();
  const out: WorkbenchEvent[] = [];
  for (const event of events) {
    const key = event.event_id || `seq:${event.seq}`;
    if (seen.has(key)) continue;
    seen.add(key);
    out.push(event);
  }
  return out.sort((a, b) => a.seq - b.seq);
}