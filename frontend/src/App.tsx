import { useEffect, useState, type PointerEvent as ReactPointerEvent } from "react";
import { Badge, Button } from "@mantine/core";
import {
  IconActivity,
  IconAlertCircle,
  IconBook2,
  IconChevronDown,
  IconCode,
  IconDatabase,
  IconFolder,
  IconGitBranch,
  IconLayoutSidebarLeftCollapse,
  IconLayoutSidebarRightCollapse,
  IconMessage,
  IconMoon,
  IconPlayerPlay,
  IconRobot,
  IconSettings,
  IconSun,
  IconTerminal2,
} from "@tabler/icons-react";
import { invoke, isTauri } from "@tauri-apps/api/core";
import {
  loadSettings,
  saveSettings,
  type AppSettings,
  type Language,
  type ThemePreference,
} from "./settings";
import "./App.css";

type ViewId = "projects" | "editor" | "tasks" | "runs" | "runtime" | "evidence" | "settings";
type BackendState = "checking" | "connected" | "unavailable";
type BackendStatus = { state: BackendState; detail: string };

const translations = {
  "zh-CN": {
    appName: "DevRelay-X",
    workspace: "研发工作台",
    projects: "项目",
    editor: "代码编辑器",
    tasks: "任务",
    runs: "运行记录",
    runtime: "运行时",
    evidence: "证据",
    settings: "设置",
    explorer: "资源管理器",
    assistant: "AI 助手",
    terminal: "终端",
    hideExplorer: "隐藏资源管理器",
    showExplorer: "显示资源管理器",
    hideAssistant: "隐藏 AI 助手",
    showAssistant: "显示 AI 助手",
    toggleTheme: "切换主题",
    toggleTerminal: "切换终端面板",
    readyTitle: "为真实研发任务而构建",
    readyDescription: "从隔离工作区开始，逐步连接 DevRelay-X 后端。",
    chooseProject: "尚未选择项目",
    chooseProjectDescription: "项目发现与安全工作区浏览将在后续阶段接入。",
    backend: "后端连接",
    backendConnected: "已连接",
    backendChecking: "检查中",
    backendUnavailable: "不可用",
    backendBrowserOnly: "请在桌面应用中检查本地后端。",
    backendNotStarted: "尚未连接本地后端",
    backendConnectedDetail: "健康检查通过",
    checkBackend: "检查后端连接",
    checking: "检查中…",
    noBackendApi: "当前后端仅提供 /health；项目、任务和运行 API 尚未实现。",
    developing: "开发中",
    noProjectApi: "尚无项目列表 API，未显示模拟项目。",
    noAgentApi: "Agent 会话和任务执行尚未接入，不会显示模拟对话。",
    noRuntimeApi: "运行时清单 API 尚未接入。",
    noEvidenceApi: "证据查询 API 尚未接入。",
    settingsTitle: "工作台设置",
    settingsDescription: "偏好设置保存在本机；此处不保存 API Key 或其他凭据。",
    appearance: "外观",
    theme: "主题",
    themeSystem: "跟随系统",
    themeDark: "深色",
    themeLight: "浅色",
    language: "界面语言",
    chinese: "简体中文",
    english: "English",
    backendUrl: "本地后端地址",
    model: "默认模型",
    projectRoot: "项目根目录",
    workspaceRoot: "默认工作区目录",
    logLevel: "日志级别",
    terminalShell: "终端 Shell",
    notConfigured: "未配置",
    storageError: "设置无法保存或读取",
    browserMode: "浏览器预览模式：桌面 IPC 和本地后端检查不可用。",
    status: "状态",
    noFile: "未打开文件",
    fileApiLater: "安全文件浏览和编辑将在项目 API 完成后开放。",
    backendBadge: "后端",
    branch: "分支",
    noWorkspace: "未连接工作区",
    welcome: "欢迎使用 DevRelay-X Workbench",
    selectSection: "从左侧选择一个工作区区域。",
    help: "帮助与文档",
    preferencesSaved: "偏好已保存",
    healthError: "健康检查失败",
    output: "输出",
  },
  "en-US": {
    appName: "DevRelay-X",
    workspace: "Workbench",
    projects: "Projects",
    editor: "Editor",
    tasks: "Tasks",
    runs: "Run history",
    runtime: "Runtime",
    evidence: "Evidence",
    settings: "Settings",
    explorer: "Explorer",
    assistant: "AI assistant",
    terminal: "Terminal",
    hideExplorer: "Hide explorer",
    showExplorer: "Show explorer",
    hideAssistant: "Hide AI assistant",
    showAssistant: "Show AI assistant",
    toggleTheme: "Toggle theme",
    toggleTerminal: "Toggle terminal panel",
    readyTitle: "Built for real engineering work",
    readyDescription: "Start with an isolated workspace and connect the DevRelay-X backend.",
    chooseProject: "No project selected",
    chooseProjectDescription: "Project discovery and safe workspace browsing will arrive in a later phase.",
    backend: "Backend connection",
    backendConnected: "Connected",
    backendChecking: "Checking",
    backendUnavailable: "Unavailable",
    backendBrowserOnly: "Check the local backend from the desktop app.",
    backendNotStarted: "Local backend is not connected",
    backendConnectedDetail: "Health check passed",
    checkBackend: "Check backend",
    checking: "Checking…",
    noBackendApi: "The backend currently exposes only /health; project, task, and run APIs are not implemented.",
    developing: "In development",
    noProjectApi: "No project-list API yet; no sample projects are shown.",
    noAgentApi: "Agent sessions and task execution are not connected; no sample chat is shown.",
    noRuntimeApi: "Runtime inventory API is not connected yet.",
    noEvidenceApi: "Evidence query API is not connected yet.",
    settingsTitle: "Workbench settings",
    settingsDescription: "Preferences are stored locally. API keys and credentials are not stored here.",
    appearance: "Appearance",
    theme: "Theme",
    themeSystem: "System",
    themeDark: "Dark",
    themeLight: "Light",
    language: "Interface language",
    chinese: "简体中文",
    english: "English",
    backendUrl: "Local backend URL",
    model: "Default model",
    projectRoot: "Project root",
    workspaceRoot: "Default workspace directory",
    logLevel: "Log level",
    terminalShell: "Terminal shell",
    notConfigured: "Not configured",
    storageError: "Settings could not be read or saved",
    browserMode: "Browser preview: desktop IPC and local backend checks are unavailable.",
    status: "Status",
    noFile: "No file open",
    fileApiLater: "Safe file browsing and editing will be enabled after the project API is implemented.",
    backendBadge: "Backend",
    branch: "Branch",
    noWorkspace: "No workspace connected",
    welcome: "Welcome to DevRelay-X Workbench",
    selectSection: "Select a workbench section from the left.",
    help: "Help & documentation",
    preferencesSaved: "Preferences saved",
    healthError: "Health check failed",
    output: "Output",
  },
} satisfies Record<Language, Record<string, string>>;

async function readBackendStatus(baseUrl: string, browserMessage: string): Promise<BackendStatus> {
  if (!isTauri()) return { state: "unavailable", detail: browserMessage };

  try {
    const result = await invoke<{ connected: boolean; detail: string }>("check_backend", { baseUrl });
    return {
      state: result.connected ? "connected" : "unavailable",
      detail: result.detail,
    };
  } catch (error) {
    return { state: "unavailable", detail: String(error) };
  }
}

const viewIcons = {
  projects: IconFolder,
  editor: IconCode,
  tasks: IconPlayerPlay,
  runs: IconActivity,
  runtime: IconDatabase,
  evidence: IconBook2,
  settings: IconSettings,
};

function clampPanelWidth(value: number, min: number, max: number) {
  return Math.min(max, Math.max(min, value));
}

function App() {
  const [preferenceState, setPreferenceState] = useState(() => loadSettings());
  const { settings, error: storageError } = preferenceState;
  const [activeView, setActiveView] = useState<ViewId>("projects");
  const [leftOpen, setLeftOpen] = useState(true);
  const [assistantOpen, setAssistantOpen] = useState(true);
  const [terminalOpen, setTerminalOpen] = useState(false);
  const [leftWidth, setLeftWidth] = useState(280);
  const [assistantWidth, setAssistantWidth] = useState(340);
  const [backendState, setBackendState] = useState<BackendState>("checking");
  const [backendDetail, setBackendDetail] = useState("");
  const text = translations[settings.language];
  const [systemPrefersDark, setSystemPrefersDark] = useState(
    () => window.matchMedia("(prefers-color-scheme: dark)").matches,
  );
  const activeTheme = settings.theme === "system" ? (systemPrefersDark ? "dark" : "light") : settings.theme;

  useEffect(() => {
    document.documentElement.dataset.theme = activeTheme;
  }, [activeTheme]);

  useEffect(() => {
    const preference = window.matchMedia("(prefers-color-scheme: dark)");
    const updatePreference = (event: MediaQueryListEvent) => setSystemPrefersDark(event.matches);
    setSystemPrefersDark(preference.matches);
    preference.addEventListener("change", updatePreference);
    return () => preference.removeEventListener("change", updatePreference);
  }, []);

  useEffect(() => {
    let current = true;
    const check = async () => {
      setBackendState("checking");
      setBackendDetail("");
      const result = await readBackendStatus(settings.backendUrl, text.backendBrowserOnly);
      if (current) {
        setBackendState(result.state);
        setBackendDetail(result.detail);
      }
    };
    void check();
    return () => {
      current = false;
    };
  }, [settings.backendUrl, text.backendBrowserOnly]);

  const patchSetting = <Key extends keyof AppSettings>(key: Key, value: AppSettings[Key]) => {
    const updated = { ...settings, [key]: value };
    setPreferenceState({ settings: updated, error: saveSettings(updated).error });
  };

  const resizePanel = (event: ReactPointerEvent<HTMLDivElement>, panel: "left" | "assistant") => {
    event.preventDefault();
    const startX = event.clientX;
    const startWidth = panel === "left" ? leftWidth : assistantWidth;
    const move = (pointerEvent: PointerEvent) => {
      const delta = pointerEvent.clientX - startX;
      if (panel === "left") setLeftWidth(clampPanelWidth(startWidth + delta, 220, 420));
      else setAssistantWidth(clampPanelWidth(startWidth - delta, 280, 480));
    };
    const stop = () => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", stop);
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", stop);
  };

  const labels = {
    projects: text.projects,
    editor: text.editor,
    tasks: text.tasks,
    runs: text.runs,
    runtime: text.runtime,
    evidence: text.evidence,
    settings: text.settings,
  } satisfies Record<ViewId, string>;

  const checkBackend = async () => {
    setBackendState("checking");
    setBackendDetail("");
    const result = await readBackendStatus(settings.backendUrl, text.backendBrowserOnly);
    setBackendState(result.state);
    setBackendDetail(result.detail);
  };

  return (
    <div className="workbench" data-theme={activeTheme}>
      <header className="titlebar">
        <div className="brand">
          <div className="brand-mark" aria-hidden="true">
            <span />
            <span />
          </div>
          <span className="brand-name">{text.appName}</span>
          <span className="brand-divider" />
          <span className="brand-context">{text.workspace}</span>
        </div>
        <div className="titlebar-actions">
          <Button
            className="chrome-button"
            variant="subtle"
            size="compact-sm"
            leftSection={<IconLayoutSidebarLeftCollapse size={16} />}
            onClick={() => setLeftOpen((open) => !open)}
            aria-label={leftOpen ? text.hideExplorer : text.showExplorer}
            title={leftOpen ? text.hideExplorer : text.showExplorer}
          />
          <Button
            className="chrome-button"
            variant="subtle"
            size="compact-sm"
            leftSection={<IconLayoutSidebarRightCollapse size={16} />}
            onClick={() => setAssistantOpen((open) => !open)}
            aria-label={assistantOpen ? text.hideAssistant : text.showAssistant}
            title={assistantOpen ? text.hideAssistant : text.showAssistant}
          />
          <Button
            className="chrome-button"
            variant="subtle"
            size="compact-sm"
            leftSection={activeTheme === "dark" ? <IconSun size={16} /> : <IconMoon size={16} />}
            onClick={() => patchSetting("theme", activeTheme === "dark" ? "light" : "dark")}
            aria-label={text.toggleTheme}
            title={text.toggleTheme}
          />
        </div>
      </header>

      <div
        className="workspace-grid"
        style={{
          gridTemplateColumns: [
            "52px",
            ...(leftOpen ? [`${leftWidth}px`, "5px"] : []),
            "minmax(320px, 1fr)",
            ...(assistantOpen ? ["5px", `${assistantWidth}px`] : []),
          ].join(" "),
        }}
      >
        <nav className="activity-rail" aria-label={text.workspace}>
          {(["projects", "editor", "tasks", "runs", "runtime", "evidence"] as ViewId[]).map((view) => {
            const Icon = viewIcons[view];
            return (
              <button
                className={`rail-button ${activeView === view ? "active" : ""}`}
                key={view}
                type="button"
                aria-label={labels[view]}
                title={labels[view]}
                onClick={() => setActiveView(view)}
              >
                <Icon size={20} stroke={1.7} />
              </button>
            );
          })}
          <div className="rail-spacer" />
          <button
            className={`rail-button ${activeView === "settings" ? "active" : ""}`}
            type="button"
            aria-label={labels.settings}
            title={labels.settings}
            onClick={() => setActiveView("settings")}
          >
            <IconSettings size={20} stroke={1.7} />
          </button>
        </nav>

        {leftOpen && (
          <>
            <aside className="explorer-panel">
              <div className="panel-heading">
                <span>{activeView === "settings" ? text.settings : text.explorer}</span>
                <button
                  type="button"
                  className="icon-button"
                  aria-label={text.hideExplorer}
                  onClick={() => setLeftOpen(false)}
                >
                  <IconChevronDown size={16} />
                </button>
              </div>
              <div className="explorer-body">
                <div className="section-label">{labels[activeView].toUpperCase()}</div>
                {activeView === "projects" || activeView === "editor" ? (
                  <div className="empty-explorer">
                    <IconFolder size={28} stroke={1.4} />
                    <strong>{text.chooseProject}</strong>
                    <p>{text.chooseProjectDescription}</p>
                  </div>
                ) : (
                  <div className="explorer-feature">
                    <Badge className="developing-badge" variant="light">
                      {text.developing}
                    </Badge>
                    <p>{labels[activeView]}</p>
                  </div>
                )}
              </div>
              <div className="explorer-bottom">
                <button type="button" className="bottom-link" onClick={() => setActiveView("settings")}>
                  <IconSettings size={16} />
                  {text.settings}
                </button>
              </div>
            </aside>
            <div className="resize-handle" onPointerDown={(event) => resizePanel(event, "left")} role="separator" aria-orientation="vertical" />
          </>
        )}

        <main className="main-content">
          <div className="editor-tabs">
            <div className="tab active">
              <IconCode size={15} />
              <span>{activeView === "settings" ? text.settings : text.chooseProject}</span>
              <span className="tab-unsaved" aria-hidden="true" />
            </div>
            <div className="editor-actions">
              <span className="branch-indicator">
                <IconGitBranch size={14} />
                {text.noWorkspace}
              </span>
              <button
                type="button"
                className={`icon-button ${terminalOpen ? "selected" : ""}`}
                aria-label={text.toggleTerminal}
                title={text.toggleTerminal}
                onClick={() => setTerminalOpen((open) => !open)}
              >
                <IconTerminal2 size={17} />
              </button>
            </div>
          </div>
          {activeView === "settings" ? (
            <SettingsView
              settings={settings}
              text={text}
              storageError={storageError}
              backendState={backendState}
              backendDetail={backendDetail}
              onChange={patchSetting}
              onCheckBackend={checkBackend}
            />
          ) : activeView === "projects" || activeView === "editor" ? (
            <WelcomeView
              text={text}
              backendState={backendState}
              backendDetail={backendDetail}
              onSettings={() => setActiveView("settings")}
            />
          ) : (
            <FeaturePlaceholder view={activeView} label={labels[activeView]} text={text} />
          )}
        </main>

        {assistantOpen && (
          <>
            <div className="resize-handle" onPointerDown={(event) => resizePanel(event, "assistant")} role="separator" aria-orientation="vertical" />
            <aside className="assistant-panel">
              <div className="panel-heading">
                <span>
                  <IconRobot size={16} />
                  {text.assistant}
                </span>
                <button
                  type="button"
                  className="icon-button"
                  aria-label={text.hideAssistant}
                  onClick={() => setAssistantOpen(false)}
                >
                  <IconChevronDown size={16} />
                </button>
              </div>
              <div className="assistant-empty">
                <div className="assistant-icon"><IconMessage size={22} /></div>
                <strong>{text.noAgentApi}</strong>
                <Badge className="developing-badge" variant="light">{text.developing}</Badge>
              </div>
              <div className="chat-input-placeholder" aria-disabled="true">
                <span>{text.noAgentApi}</span>
                <Button size="compact-sm" disabled aria-label={text.assistant}>
                  <IconPlayerPlay size={16} />
                </Button>
              </div>
            </aside>
          </>
        )}
      </div>

      {terminalOpen && (
        <section className="terminal-panel">
          <div className="terminal-heading">
            <div>
              <button type="button" className="terminal-tab selected">{text.terminal}</button>
              <button type="button" className="terminal-tab">{text.output}</button>
            </div>
            <button type="button" className="icon-button" onClick={() => setTerminalOpen(false)} aria-label={text.toggleTerminal}>
              <IconChevronDown size={16} />
            </button>
          </div>
          <div className="terminal-empty">
            <IconTerminal2 size={18} />
            <span>{text.noBackendApi}</span>
          </div>
        </section>
      )}

      <footer className="statusbar">
        <div className="status-group">
          <span className="status-item">
            <IconGitBranch size={13} />
            {text.noWorkspace}
          </span>
          <span className={`status-item backend-status ${backendState}`}>
            {backendState === "connected" ? <IconActivity size={13} /> : <IconAlertCircle size={13} />}
            {text.backend}: {backendState === "connected" ? text.backendConnected : backendState === "checking" ? text.backendChecking : text.backendUnavailable}
          </span>
        </div>
        <span className="status-detail" title={backendDetail || backendState}>{backendDetail || text.status}</span>
      </footer>
    </div>
  );
}

type ViewText = typeof translations[Language];

function WelcomeView({
  text,
  backendState,
  backendDetail,
  onSettings,
}: {
  text: ViewText;
  backendState: BackendState;
  backendDetail: string;
  onSettings: () => void;
}) {
  return (
    <section className="welcome-view">
      <div className="welcome-card">
        <div className="welcome-logo">
          <span />
          <span />
        </div>
        <p className="eyebrow">{text.workspace}</p>
        <h1>{text.readyTitle}</h1>
        <p className="welcome-description">{text.readyDescription}</p>
        <div className="welcome-status">
          <div className={`connection-indicator ${backendState}`} />
          <div>
            <strong>{text.backend}</strong>
            <span>{backendDetail || (backendState === "connected" ? text.backendConnectedDetail : text.backendNotStarted)}</span>
          </div>
          <Badge className={`state-badge ${backendState}`} variant="light">
            {backendState === "connected" ? text.backendConnected : backendState === "checking" ? text.backendChecking : text.backendUnavailable}
          </Badge>
        </div>
        <div className="welcome-callout">
          <IconAlertCircle size={17} />
          <span>{text.noBackendApi}</span>
        </div>
        <Button className="settings-button" onClick={onSettings} variant="default" leftSection={<IconSettings size={16} />}>
          {text.settings}
        </Button>
      </div>
    </section>
  );
}

function FeaturePlaceholder({
  view,
  label,
  text,
}: {
  view: ViewId;
  label: string;
  text: ViewText;
}) {
  const message =
    view === "tasks" || view === "runs"
      ? text.noAgentApi
      : view === "runtime"
        ? text.noRuntimeApi
        : text.noEvidenceApi;

  return (
    <section className="feature-placeholder">
      <div className="placeholder-mark">
        {view === "tasks" || view === "runs" ? <IconRobot size={24} /> : view === "runtime" ? <IconDatabase size={24} /> : <IconBook2 size={24} />}
      </div>
      <Badge className="developing-badge" variant="light">{text.developing}</Badge>
      <h1>{label}</h1>
      <p>{message}</p>
      <span>{text.noBackendApi}</span>
    </section>
  );
}

function SettingsView({
  settings,
  text,
  storageError,
  backendState,
  backendDetail,
  onChange,
  onCheckBackend,
}: {
  settings: AppSettings;
  text: ViewText;
  storageError: string | null;
  backendState: BackendState;
  backendDetail: string;
  onChange: <Key extends keyof AppSettings>(key: Key, value: AppSettings[Key]) => void;
  onCheckBackend: () => void;
}) {
  return (
    <section className="settings-view">
      <div className="settings-header">
        <p className="eyebrow">{text.workspace}</p>
        <h1>{text.settingsTitle}</h1>
        <p>{text.settingsDescription}</p>
      </div>

      {storageError && <div className="settings-error" role="alert">{text.storageError}: {storageError}</div>}

      <div className="settings-section">
        <div className="settings-section-heading">
          <IconSun size={18} />
          <div>
            <h2>{text.appearance}</h2>
            <p>{text.theme} / {text.language}</p>
          </div>
        </div>
        <div className="settings-fields two-columns">
          <label className="field">
            <span>{text.theme}</span>
            <select
              value={settings.theme}
              onChange={(event) => onChange("theme", event.currentTarget.value as ThemePreference)}
            >
              <option value="system">{text.themeSystem}</option>
              <option value="dark">{text.themeDark}</option>
              <option value="light">{text.themeLight}</option>
            </select>
          </label>
          <label className="field">
            <span>{text.language}</span>
            <select
              value={settings.language}
              onChange={(event) => onChange("language", event.currentTarget.value as Language)}
            >
              <option value="zh-CN">{text.chinese}</option>
              <option value="en-US">{text.english}</option>
            </select>
          </label>
        </div>
      </div>

      <div className="settings-section">
        <div className="settings-section-heading">
          <IconDatabase size={18} />
          <div>
            <h2>{text.backend}</h2>
            <p>{backendDetail || (backendState === "connected" ? text.backendConnectedDetail : text.backendNotStarted)}</p>
          </div>
          <Badge className={`state-badge ${backendState}`} variant="light">
            {backendState === "connected" ? text.backendConnected : backendState === "checking" ? text.backendChecking : text.backendUnavailable}
          </Badge>
        </div>
        <div className="settings-fields">
          <label className="field">
            <span>{text.backendUrl}</span>
            <input
              value={settings.backendUrl}
              onChange={(event) => onChange("backendUrl", event.currentTarget.value)}
              spellCheck={false}
              autoComplete="off"
            />
          </label>
          <div className="connection-actions">
            <Button className="settings-button" onClick={onCheckBackend} loading={backendState === "checking"}>
              {backendState === "checking" ? text.checking : text.checkBackend}
            </Button>
            <span>{text.noBackendApi}</span>
          </div>
        </div>
      </div>

      <div className="settings-section">
        <div className="settings-section-heading">
          <IconFolder size={18} />
          <div>
            <h2>{text.projects}</h2>
            <p>{text.noProjectApi}</p>
          </div>
        </div>
        <div className="settings-fields two-columns">
          <label className="field">
            <span>{text.projectRoot}</span>
            <input
              value={settings.projectRoot}
              onChange={(event) => onChange("projectRoot", event.currentTarget.value)}
              placeholder={text.notConfigured}
            />
          </label>
          <label className="field">
            <span>{text.workspaceRoot}</span>
            <input
              value={settings.defaultWorkspace}
              onChange={(event) => onChange("defaultWorkspace", event.currentTarget.value)}
              placeholder={text.notConfigured}
            />
          </label>
        </div>
      </div>

      <div className="settings-section">
        <div className="settings-section-heading">
          <IconCode size={18} />
          <div>
            <h2>{text.editor}</h2>
            <p>{text.fileApiLater}</p>
          </div>
        </div>
        <div className="settings-fields three-columns">
          <label className="field">
            <span>{text.model}</span>
            <input
              value={settings.model}
              onChange={(event) => onChange("model", event.currentTarget.value)}
              placeholder={text.notConfigured}
            />
          </label>
          <label className="field">
            <span>{text.logLevel}</span>
            <select
              value={settings.logLevel}
              onChange={(event) => onChange("logLevel", event.currentTarget.value as AppSettings["logLevel"])}
            >
              <option value="error">error</option>
              <option value="warning">warning</option>
              <option value="info">info</option>
              <option value="debug">debug</option>
            </select>
          </label>
          <label className="field">
            <span>{text.terminalShell}</span>
            <input
              value={settings.terminalShell}
              onChange={(event) => onChange("terminalShell", event.currentTarget.value)}
              placeholder={text.notConfigured}
            />
          </label>
        </div>
      </div>
    </section>
  );
}

export default App;
