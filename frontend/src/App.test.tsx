import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App";

vi.mock("@tauri-apps/api/core", () => ({
  invoke: vi.fn(),
  isTauri: () => false,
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
  });

  it("shows feature areas as unavailable instead of fabricated data", async () => {
    renderWorkbench();

    expect(await screen.findByText(/项目发现与安全工作区浏览/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "任务" }));
    expect(screen.getByRole("heading", { name: "任务" })).toBeInTheDocument();
    expect(within(screen.getByRole("main")).getByText(/Agent 会话和任务执行尚未接入/)).toBeInTheDocument();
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
