import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App";

const tauriMockState = vi.hoisted(() => ({ desktop: false }));
const mockInvoke = vi.hoisted(() => vi.fn());

vi.mock("@tauri-apps/api/core", () => ({
  invoke: mockInvoke,
  isTauri: () => tauriMockState.desktop,
}));

vi.mock("@tauri-apps/plugin-clipboard-manager", () => ({
  writeText: vi.fn(),
}));

vi.mock("@monaco-editor/react", () => ({
  default: ({
    value,
    onChange,
  }: {
    value: string;
    onChange: (value: string) => void;
  }) => (
    <textarea
      aria-label="Code editor"
      value={value}
      onChange={(event) => onChange(event.currentTarget.value)}
    />
  ),
  DiffEditor: () => <div data-testid="monaco-diff-editor" />,
  loader: { config: vi.fn() },
}));

function renderWorkbench() {
  return render(
    <MantineProvider>
      <App />
    </MantineProvider>,
  );
}

describe("workbench shell", () => {
  beforeEach(() => {
    window.localStorage.clear();
    tauriMockState.desktop = false;
    mockInvoke.mockReset();
  });

  it("opens the data-driven workbench without fabricating project data in browser preview", async () => {
    renderWorkbench();

    expect(await screen.findByText(/请在 DevRelay-X 桌面应用中使用本地项目功能/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "任务" }));
    expect(await screen.findByRole("heading", { name: "任务与执行工作台" })).toBeInTheDocument();
    expect((await screen.findAllByText(/工作台未连接后端/)).length).toBeGreaterThan(0);
  });

  it("loads real project files through the native IPC boundary and saves with the read hash", async () => {
    tauriMockState.desktop = true;
    const project = {
      project: {
        id: "project-1",
        name: "sample",
        path: "C:\\work\\sample",
        projectType: "Python",
        favorite: false,
        lastOpenedAt: 1,
      },
      available: true,
      isGitRepository: true,
      branch: "feature/test",
      changedFiles: 0,
      addedFiles: 0,
      deletedFiles: 0,
      untrackedFiles: 0,
    };
    const openedFile = {
      path: "README.md",
      content: "disk content",
      hash: "source-hash",
      lineEnding: "lf",
      bom: false,
    };
    mockInvoke.mockImplementation(async (command: string, args?: { content?: string }) => {
      switch (command) {
        case "check_backend":
          return { connected: true, detail: "health ok" };
        case "list_projects":
          return [project];
        case "get_project_ignored_directories":
          return [".git", "node_modules"];
        case "list_project_directory":
          return { entries: [{ name: "README.md", path: "README.md", kind: "file", symlink: false }], nextCursor: null };
        case "get_project_git_snapshot":
          return { isGitRepository: true, branch: "feature/test", changes: [] };
        case "read_project_file":
          return openedFile;
        case "save_project_file":
          return { ...openedFile, content: args?.content ?? "", hash: "saved-hash" };
        default:
          throw new Error(`Unexpected IPC command: ${command}`);
      }
    });

    renderWorkbench();
    fireEvent.click(await screen.findByRole("button", { name: "打开资源管理器" }));
    fireEvent.click(await screen.findByRole("button", { name: "README.md" }));

    const editor = await screen.findByRole("textbox", { name: "Code editor" });
    expect(editor).toHaveValue("disk content");
    fireEvent.change(editor, { target: { value: "edited on disk" } });
    fireEvent.keyDown(window, { key: "s", ctrlKey: true });

    await waitFor(() => {
      expect(mockInvoke).toHaveBeenCalledWith(
        "save_project_file",
        expect.objectContaining({ expectedHash: "source-hash", content: "edited on disk" }),
      );
    });
  });

  it("persists non-secret language and theme preferences across mounts", async () => {
    const firstRender = renderWorkbench();
    fireEvent.click(
      within(screen.getByRole("navigation", { name: "研发工作台" })).getByRole("button", { name: "设置" }),
    );
    expect(screen.getByRole("heading", { name: "工作台设置" })).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("主题"), { target: { value: "light" } });
    fireEvent.change(screen.getByLabelText("界面语言"), { target: { value: "en-US" } });

    await waitFor(() => {
      expect(JSON.parse(window.localStorage.getItem("devrelayx.workbench.settings.v1") ?? "{}")).toMatchObject({
        theme: "light",
        language: "en-US",
      });
    });

    firstRender.unmount();
    renderWorkbench();
    fireEvent.click(
      within(screen.getByRole("navigation", { name: "Workbench" })).getByRole("button", { name: "Settings" }),
    );
    expect(screen.getByRole("heading", { name: "Workbench settings" })).toBeInTheDocument();
  });
});
