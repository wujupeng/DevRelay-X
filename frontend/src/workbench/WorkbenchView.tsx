import { useEffect, useMemo, useState } from "react";
import { Badge, Button } from "@mantine/core";
import {
  EventStream,
  fetchRun,
  fetchRunEvents,
  fetchRuns,
  fetchTask,
  fetchTasks,
} from "../api/client";
import {
  dedupeAndSort,
  isKnownSource,
  type RunDetail,
  type RunSummary,
  type TaskDetail,
  type TaskSummary,
  type WorkbenchEvent,
} from "../api/types";
import "./WorkbenchView.css";

type Area = "tasks" | "runs" | "evidence";

const labels = {
  "zh-CN": {
    heading: "任务与执行工作台",
    tasks: "任务",
    runs: "运行记录",
    evidence: "证据",
    timeline: "实时执行时间线",
    files: "文件工作区",
    preview: "网页预览",
    tests: "测试与 Gate",
    noTasks: "无任务数据",
    noRuns: "该任务暂无运行记录",
    noEvents: "暂无真实事件（未连接后端或尚未产生事件）",
    unverified: "UNVERIFIED",
    notConnected: "工作台未连接后端",
    stream: "事件流",
    source: "来源",
    seq: "序号",
    taskId: "Task ID",
    runId: "Run ID",
    createdAt: "创建时间",
    status: "状态",
    phase: "执行阶段",
    model: "模型",
    runtime: "运行时",
    eventTime: "时间",
    eventType: "事件类型",
    detail: "详情",
    loadMore: "加载更早事件",
    noFile: "尚无文件写入事件，无法反推文件来源",
    path: "路径",
    operation: "操作",
    beforeSha: "修改前 SHA256",
    afterSha: "修改后 SHA256",
    actionId: "Action ID",
    diff: "Diff",
    noTest: "尚无测试事件",
    testResult: "测试结果",
    passed: "通过",
    failed: "失败",
    stdout: "stdout / stderr",
    gate: "G0–G6",
    blockedReason: "阻断原因",
    previewUrl: "预览地址",
    pc: "PC",
    mobile: "手机",
    previewEmpty: "输入被开发页面的地址进行隔离预览；预览失败不影响代码与证据。",
    previewIsolated: "隔离预览（sandbox）：不读写工作台数据",
    unknownEvent: "未知事件类型，已安全显示",
    noStdout: "stdout/stderr 未包含在事件中，显示 UNVERIFIED",
  },
  "en-US": {
    heading: "Task & execution workbench",
    tasks: "Tasks",
    runs: "Runs",
    evidence: "Evidence",
    timeline: "Live execution timeline",
    files: "File workspace",
    preview: "Preview",
    tests: "Tests & Gate",
    noTasks: "No tasks",
    noRuns: "No runs for this task",
    noEvents: "No real events yet (backend not connected or nothing produced)",
    unverified: "UNVERIFIED",
    notConnected: "Workbench backend not connected",
    stream: "Event stream",
    source: "Source",
    seq: "Seq",
    taskId: "Task ID",
    runId: "Run ID",
    createdAt: "Created",
    status: "Status",
    phase: "Phase",
    model: "Model",
    runtime: "Runtime",
    eventTime: "Time",
    eventType: "Type",
    detail: "Detail",
    loadMore: "Load earlier events",
    noFile: "No file-write events; file origin cannot be inferred",
    path: "Path",
    operation: "Operation",
    beforeSha: "Before SHA256",
    afterSha: "After SHA256",
    actionId: "Action ID",
    diff: "Diff",
    noTest: "No test events",
    testResult: "Test result",
    passed: "passed",
    failed: "failed",
    stdout: "stdout / stderr",
    gate: "G0–G6",
    blockedReason: "Blocked reason",
    previewUrl: "Preview URL",
    pc: "PC",
    mobile: "Phone",
    previewEmpty: "Enter the developed page URL for isolated preview; preview failure never alters code or evidence.",
    previewIsolated: "Isolated preview (sandbox): cannot read/write workbench data",
    unknownEvent: "Unknown event type, shown safely",
    noStdout: "stdout/stderr not included in events; shown as UNVERIFIED",
  },
} as const;

type Text = (typeof labels)["zh-CN"] | (typeof labels)["en-US"];

const SOURCE_PATTERN =
  /(?:^|[_-])(?:authorization|token|password|secret|credential|private[_-]?key)(?:$|[_-])/i;

function redact(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(redact);
  if (value && typeof value === "object") {
    const out: Record<string, unknown> = {};
    for (const [key, item] of Object.entries(value as Record<string, unknown>)) {
      out[key] = SOURCE_PATTERN.test(key) ? "[REDACTED]" : redact(item);
    }
    return out;
  }
  return value;
}

function payloadText(event: WorkbenchEvent): string {
  try {
    return JSON.stringify(redact(event.payload ?? {}), null, 2);
  } catch {
    return "{}";
  }
}

function sourceLabel(value: string): string {
  return isKnownSource(value) ? value : "UNKNOWN";
}

export interface WorkbenchViewProps {
  baseUrl: string;
  initialView?: Area;
  language?: "zh-CN" | "en-US";
  live?: boolean;
}

export function WorkbenchView({
  baseUrl,
  initialView = "tasks",
  language = "zh-CN",
  live = true,
}: WorkbenchViewProps) {
  const text: Text = labels[language];
  const [area, setArea] = useState<Area>(initialView);
  const [tasks, setTasks] = useState<TaskSummary[]>([]);
  const [taskDetail, setTaskDetail] = useState<TaskDetail | null>(null);
  const [selectedTaskId, setSelectedTaskId] = useState<string | null>(null);
  const [runs, setRuns] = useState<RunSummary[]>([]);
  const [runDetail, setRunDetail] = useState<RunDetail | null>(null);
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null);
  const [events, setEvents] = useState<WorkbenchEvent[]>([]);
  const [streamStatus, setStreamStatus] = useState<string>("closed");
  const [error, setError] = useState<string>("");
  const [rightTab, setRightTab] = useState<"files" | "preview">("files");

  useEffect(() => {
    let alive = true;
    setError("");
    (async () => {
      try {
        const list = await fetchTasks(baseUrl);
        if (!alive) return;
        setTasks(list);
        setSelectedTaskId((current) => current ?? list[0]?.id ?? null);
      } catch (caught) {
        if (alive) setError(`${text.notConnected}: ${String(caught)}`);
      }
    })();
    return () => {
      alive = false;
    };
  }, [baseUrl, text.notConnected]);

  useEffect(() => {
    if (!selectedTaskId) return;
    let alive = true;
    void fetchTask(baseUrl, selectedTaskId)
      .then((detail) => alive && setTaskDetail(detail))
      .catch(() => alive && setTaskDetail(null));
    (async () => {
      try {
        const list = await fetchRuns(baseUrl, selectedTaskId);
        if (!alive) return;
        setRuns(list);
        setSelectedRunId(list[0]?.id ?? null);
      } catch {
        if (alive) setRuns([]);
      }
    })();
    return () => {
      alive = false;
    };
  }, [baseUrl, selectedTaskId]);

  useEffect(() => {
    if (!selectedRunId) {
      setRunDetail(null);
      return;
    }
    let alive = true;
    void fetchRun(baseUrl, selectedRunId)
      .then((detail) => alive && setRunDetail(detail))
      .catch(() => alive && setRunDetail(null));
    return () => {
      alive = false;
    };
  }, [baseUrl, selectedRunId]);

  useEffect(() => {
    setEvents([]);
    if (!selectedRunId) return;
    let alive = true;
    void fetchRunEvents(baseUrl, selectedRunId, 0)
      .then((page) => {
        if (alive) setEvents(page.events);
      })
      .catch(() => {
        if (alive) setEvents([]);
      });
    if (!live) return () => {
      alive = false;
    };
    const stream = new EventStream(
      baseUrl,
      selectedRunId,
      {
        onEvent: (event) =>
          setEvents((current) => dedupeAndSort([...current, event])),
        onStatus: (status) => setStreamStatus(status),
      },
      0,
    );
    stream.start();
    return () => {
      alive = false;
      stream.stop();
    };
  }, [baseUrl, selectedRunId, live]);

  const selectedTask = tasks.find((item) => item.id === selectedTaskId) ?? null;
  const selectedRun = runs.find((item) => item.id === selectedRunId) ?? null;

  return (
    <section className="wb" aria-label={text.heading}>
      <header className="wb-head">
        <div>
          <h1>{text.heading}</h1>
          <div className="wb-meta">
            <span>{text.taskId}: {selectedTaskId ?? "—"}</span>
            <span>{text.runId}: {selectedRunId ?? "—"}</span>
            <span>
              {text.phase}: {runDetail?.status ?? selectedRun?.status ?? "—"}
            </span>
          </div>
        </div>
        {error ? (
          <Badge color="red" variant="light">{text.notConnected}</Badge>
        ) : (
          <Badge color={streamStatus === "open" ? "teal" : "gray"} variant="light">
            {text.stream}: {streamStatus}
          </Badge>
        )}
      </header>

      <div className="wb-grid">
        <aside className="wb-tasks" aria-label={text.tasks}>
          <div className="wb-tabs">
            {(["tasks", "runs", "evidence"] as Area[]).map((item) => (
              <button
                key={item}
                type="button"
                className={`wb-tab ${area === item ? "active" : ""}`}
                onClick={() => setArea(item)}
              >
                {text[item]}
              </button>
            ))}
          </div>
          {error && <div className="wb-error" role="alert">{error}</div>}
          {tasks.length === 0 ? (
            <p className="wb-empty">{text.noTasks}</p>
          ) : (
            <ul className="wb-task-list">
              {tasks.map((task) => (
                <li key={task.id}>
                  <button
                    type="button"
                    className={`wb-task ${task.id === selectedTaskId ? "active" : ""}`}
                    onClick={() => setSelectedTaskId(task.id)}
                  >
                    <div className="wb-task-title">{task.title}</div>
                    <div className="wb-task-sub">{task.id}</div>
                    <Badge size="xs" color={statusColor(task.status)} variant="light">
                      {task.status}
                    </Badge>
                  </button>
                </li>
              ))}
            </ul>
          )}
          {selectedTask && (
            <div className="wb-detail">
              <div className="wb-detail-row"><b>{text.status}</b><span>{taskDetail?.status ?? selectedTask.status}</span></div>
              <div className="wb-detail-row"><b>{text.taskId}</b><span>{selectedTask.id}</span></div>
              <div className="wb-detail-row"><b>{text.createdAt}</b><span>{text.unverified}</span></div>
              <div className="wb-detail-row"><b>task.created</b><span>{text.unverified}</span></div>
              <div className="wb-detail-row"><b>task.planned</b><span>{text.unverified}</span></div>
              {taskDetail?.objective && <pre className="wb-objective">{taskDetail.objective}</pre>}
            </div>
          )}
          <div className="wb-runs">
            <h3>{text.runs}</h3>
            {runs.length === 0 ? (
              <p className="wb-empty">{text.noRuns}</p>
            ) : (
              <ul>
                {runs.map((run) => (
                  <li key={run.id}>
                    <button
                      type="button"
                      className={`wb-run ${run.id === selectedRunId ? "active" : ""}`}
                      onClick={() => setSelectedRunId(run.id)}
                    >
                      <span className="wb-run-id">{run.id}</span>
                      <Badge size="xs" color={statusColor(run.status)} variant="light">{run.status}</Badge>
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </aside>

        <EventTimeline events={events} text={text} selectedRun={selectedRun} runDetail={runDetail} />

        <section className="wb-right">
          <div className="wb-tabs">
            <button type="button" className={`wb-tab ${rightTab === "files" ? "active" : ""}`} onClick={() => setRightTab("files")}>{text.files}</button>
            <button type="button" className={`wb-tab ${rightTab === "preview" ? "active" : ""}`} onClick={() => setRightTab("preview")}>{text.preview}</button>
          </div>
          {rightTab === "files" ? <FileWorkspace events={events} text={text} /> : <PreviewPanel text={text} />}
        </section>

        <TestGatePanel events={events} text={text} />
      </div>
    </section>
  );
}

function statusColor(status: string): string {
  if (status === "pass" || status === "completed") return "teal";
  if (status === "fail" || status === "failed") return "red";
  if (status === "blocked") return "orange";
  return "gray";
}

function EventTimeline({
  events,
  text,
  selectedRun,
  runDetail,
}: {
  events: WorkbenchEvent[];
  text: Text;
  selectedRun: RunSummary | null;
  runDetail: RunDetail | null;
}) {
  const [windowSize, setWindowSize] = useState(200);
  const sorted = useMemo(() => dedupeAndSort(events), [events]);
  const visible = sorted.slice(Math.max(0, sorted.length - windowSize));

  return (
    <section className="wb-center" aria-label={text.timeline}>
      <div className="wb-center-head">
        <h2>{text.timeline}</h2>
        {selectedRun && (
          <span className="wb-run-model">{text.model}: {selectedRun.model || runDetail?.model || "—"} · {text.runtime}: {selectedRun.runtime_id || "—"}</span>
        )}
      </div>
      {visible.length === 0 ? (
        <p className="wb-empty">{text.noEvents}</p>
      ) : (
        <ol className="wb-timeline">
          {visible.map((event) => (
            <li key={event.event_id} className="wb-event" data-event-type={event.event_type}>
              <div className="wb-event-top">
                <span className="wb-event-seq">#{event.seq}</span>
                <span className="wb-event-type">{event.event_type}</span>
                <span className={`wb-source source-${sourceLabel(event.source).toLowerCase()}`}>{sourceLabel(event.source)}</span>
                <span className="wb-event-time">{formatTime(event.occurred_at)}</span>
              </div>
              <div className="wb-event-ids">
                <span>{text.taskId}: {event.task_id ?? "—"}</span>
                <span>{text.runId}: {event.run_id ?? "—"}</span>
                {event.action_id ? <span>{text.actionId}: {event.action_id}</span> : null}
              </div>
              <EventBody event={event} text={text} />
            </li>
          ))}
        </ol>
      )}
      {sorted.length > visible.length && (
        <Button variant="subtle" size="compact-sm" onClick={() => setWindowSize((n) => n + 200)}>{text.loadMore}</Button>
      )}
    </section>
  );
}

function EventBody({ event, text }: { event: WorkbenchEvent; text: Text }) {
  const type = event.event_type;
  const payload = event.payload ?? {};
  if (type.startsWith("file.")) {
    return (
      <div className="wb-file-event">
        <div><b>{text.path}</b>: {String(payload.path ?? "—")} · <b>{text.operation}</b>: {String(payload.operation ?? "—")}</div>
        <div className="wb-sha"><b>{text.beforeSha}</b>: {payload.before_sha256 === null || payload.before_sha256 === undefined ? "null" : String(payload.before_sha256)}</div>
        <div className="wb-sha"><b>{text.afterSha}</b>: {String(payload.after_sha256 ?? "—")}</div>
        {payload.action_id ? <div><b>{text.actionId}</b>: {String(payload.action_id)}</div> : null}
      </div>
    );
  }
  if (type.startsWith("test.") || type.startsWith("gate.") || type.startsWith("run.") || type === "evidence.created") {
    return <pre className="wb-payload">{payloadText(event)}</pre>;
  }
  const known = type.startsWith("model.") || type.startsWith("action.");
  return (
    <div>
      {!known && <div className="wb-unknown">{text.unknownEvent}</div>}
      <pre className="wb-payload">{payloadText(event)}</pre>
    </div>
  );
}

function FileWorkspace({ events, text }: { events: WorkbenchEvent[]; text: Text }) {
  const latest = useMemo(() => {
    const map = new Map<string, WorkbenchEvent>();
    for (const event of events) {
      if (!event.event_type.startsWith("file.")) continue;
      const path = String(event.payload?.path ?? "");
      if (!path) continue;
      map.set(path, event);
    }
    return Array.from(map.values());
  }, [events]);
  const hasFileEvidence = events.some((event) => event.event_type === "file.created" || event.event_type === "file.modified");
  if (!hasFileEvidence) {
    return (
      <div className="wb-files">
        <p className="wb-empty">{text.noFile}</p>
        <Badge color="gray" variant="light">{text.unverified}</Badge>
      </div>
    );
  }
  return (
    <div className="wb-files">
      <h3>{text.files}</h3>
      <ul className="wb-file-tree">
        {latest.map((event) => (
          <li key={String(event.payload?.path)} className="wb-file">
            <div className="wb-file-path">{String(event.payload?.path)}</div>
            <div className="wb-file-meta">
              <span>{text.operation}: {String(event.payload?.operation ?? "—")}</span>
              <span>source: {sourceLabel(event.source)}</span>
            </div>
            <div className="wb-sha">{text.beforeSha}: {event.payload?.before_sha256 === null || event.payload?.before_sha256 === undefined ? "null" : String(event.payload?.before_sha256)}</div>
            <div className="wb-sha">{text.afterSha}: {String(event.payload?.after_sha256 ?? "—")}</div>
            <div className="wb-sha">{text.actionId}: {String(event.payload?.action_id ?? "—")} · diff_ref: {String(event.payload?.diff_ref ?? text.unverified)}</div>
            <div className="wb-diff">{text.diff}: {event.payload?.before_sha256 ? `${String(event.payload.before_sha256)} → ${String(event.payload.after_sha256)}` : `null → ${String(event.payload?.after_sha256 ?? "—")}`}</div>
          </li>
        ))}
      </ul>
    </div>
  );
}

function TestGatePanel({ events, text }: { events: WorkbenchEvent[]; text: Text }) {
  const testEvents = events.filter((event) => event.event_type.startsWith("test."));
  const gateEvents = events.filter((event) => event.event_type === "gate.changed");
  const runFailure = events.find((event) => event.event_type === "run.failed" || event.event_type === "run.blocked");
  const started = testEvents.find((event) => event.event_type === "test.started");
  return (
    <footer className="wb-bottom" aria-label={text.tests}>
      <section className="wb-tests">
        <h3>{text.tests}</h3>
        {testEvents.length === 0 ? (
          <p className="wb-empty">{text.noTest}</p>
        ) : (
          <ul>
            {started && <li>{text.eventType}: test.started @ {formatTime(started.occurred_at)}（{text.unverified} progress）</li>}
            {testEvents.filter((event) => event.event_type !== "test.started").map((event) => {
              const payload = event.payload ?? {};
              const passed = Boolean(payload.passed);
              return (
                <li key={event.event_id}>
                  <Badge size="xs" color={passed ? "teal" : "red"} variant="light">{passed ? text.passed : text.failed}</Badge>
                  {" "}{String(payload.framework ?? "—")} · exit={String(payload.exit_code ?? "—")} · tests={String(payload.tests_run ?? "—")}
                </li>
              );
            })}
          </ul>
        )}
        <div className="wb-stdout"><b>{text.stdout}</b>: {text.noStdout}</div>
      </section>
      <section className="wb-gates">
        <h3>{text.gate}</h3>
        {gateEvents.length === 0 ? (
          <Badge color="gray" variant="light">{text.unverified}</Badge>
        ) : (
          <ul>
            {gateEvents.map((event) => (
              <li key={event.event_id}>
                <b>{String(event.payload?.gate_id ?? "—")}</b>{" "}
                <Badge size="xs" color={gateStatusColor(event.payload?.status)} variant="light">{String(event.payload?.status ?? "—")}</Badge>
                {" "}{String(event.payload?.reason ?? "")}
              </li>
            ))}
          </ul>
        )}
        {runFailure && (
          <div className="wb-blocked">
            <b>{text.blockedReason}</b>: {String((runFailure.payload?.failure_reason as string) ?? runFailure.event_type)}
          </div>
        )}
      </section>
    </footer>
  );
}

function gateStatusColor(status: unknown): string {
  if (status === "pass") return "teal";
  if (status === "fail") return "red";
  if (status === "blocked") return "orange";
  return "gray";
}

function PreviewPanel({ text }: { text: Text }) {
  const [url, setUrl] = useState("");
  const [viewport, setViewport] = useState<"pc" | "mobile">("pc");
  return (
    <div className="wb-preview">
      <h3>{text.preview}</h3>
      <input
        aria-label={text.previewUrl}
        value={url}
        onChange={(event) => setUrl(event.currentTarget.value)}
        placeholder="http://127.0.0.1:8060"
        spellCheck={false}
      />
      <div className="wb-viewport-toggle">
        <button type="button" className={`wb-tab ${viewport === "pc" ? "active" : ""}`} onClick={() => setViewport("pc")}>{text.pc}</button>
        <button type="button" className={`wb-tab ${viewport === "mobile" ? "active" : ""}`} onClick={() => setViewport("mobile")}>{text.mobile}</button>
      </div>
      <p className="wb-note">{text.previewIsolated}</p>
      {url ? (
        <div className={`wb-frame ${viewport}`}>
          <iframe title="preview" src={url} sandbox="allow-scripts" />
        </div>
      ) : (
        <p className="wb-empty">{text.previewEmpty}</p>
      )}
    </div>
  );
}

function formatTime(value: string): string {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString();
}

export default WorkbenchView;