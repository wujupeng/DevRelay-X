import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import Editor, { DiffEditor, loader } from "@monaco-editor/react";
import { IconChevronDown, IconChevronRight, IconFile, IconFolder, IconStar, IconStarFilled } from "@tabler/icons-react";
import { invoke, isTauri } from "@tauri-apps/api/core";
import { writeText } from "@tauri-apps/plugin-clipboard-manager";
import type { Language } from "./settings";

loader.config({ paths: { vs: `${window.location.origin}/monaco/vs` } });

type View = "projects" | "editor" | "diff";
export type Project = {
  id: string;
  name: string;
  path: string;
  projectType: string;
  favorite: boolean;
  lastOpenedAt: number;
};
export type ProjectSummary = {
  project: Project;
  available: boolean;
  isGitRepository: boolean;
  branch: string | null;
  changedFiles: number;
  addedFiles: number;
  deletedFiles: number;
  untrackedFiles: number;
};
type DirectoryEntry = { name: string; path: string; kind: string; symlink: boolean };
type DirectoryPage = { entries: DirectoryEntry[]; nextCursor: string | null };
type FileContent = {
  path: string;
  content: string;
  hash: string;
  lineEnding: "lf" | "crlf";
  bom: boolean;
};
type GitChange = { path: string; status: string };
type GitSnapshot = { isGitRepository: boolean; branch: string | null; changes: GitChange[] };
type OpenFile = FileContent & { savedContent: string; dirty: boolean; externalChanged: boolean };

const copy = {
  "zh-CN": {
    projects: "项目",
    open: "打开项目",
    create: "新建项目",
    noProjects: "尚无最近项目。请选择本地 Git 仓库或代码目录。",
    desktopOnly: "请在 DevRelay-X 桌面应用中使用本地项目功能。",
    loading: "正在加载项目…",
    unavailable: "目录不可用，请重新选择。",
    close: "关闭项目",
    openInEditor: "打开资源管理器",
    explorer: "资源管理器",
    search: "搜索文件名",
    newFile: "新建文件",
    newFolder: "新建文件夹",
    refresh: "刷新",
    rename: "重命名",
    delete: "删除",
    copyPath: "复制路径",
    save: "保存",
    saved: "已保存",
    conflict: "文件已在外部修改。请重新加载后再保存。",
    reload: "重新加载",
    unsaved: "未保存",
    empty: "选择一个文件进行编辑，或从项目开始。",
    diff: "Git 变更",
    noChanges: "工作区干净",
    notGit: "此目录不是 Git 仓库根目录",
    openFailed: "无法打开项目",
    saveFailed: "保存失败",
    confirmDelete: "确定删除此文件吗？非空目录不会被递归删除。",
    confirmClose: "仍有未保存的文件。确定关闭项目吗？",
    unsavedClose: "此标签有未保存修改。仍要关闭吗？",
    folderName: "输入新文件夹名称",
    fileName: "输入新文件名称",
    projectName: "输入新项目名称",
    newProjectName: "项目名称",
    noSearch: "没有匹配的文件",
    truncated: "结果过多，已显示前 500 项。",
    loadMore: "加载更多",
    excludedDirectories: "排除目录",
    unsavedDiff: "未保存差异",
    gitDiff: "Git 差异",
    type: "类型",
    branch: "分支",
    lastOpened: "最近打开",
    changed: "变更",
    added: "新增",
    deleted: "删除",
    untracked: "未跟踪",
    name: "名称",
    directory: "目录",
    file: "文件",
    copyDone: "路径已复制",
  },
  "en-US": {
    projects: "Projects",
    open: "Open project",
    create: "Create project",
    noProjects: "No recent projects. Choose a local Git repository or code directory.",
    desktopOnly: "Use local project features in the DevRelay-X desktop app.",
    loading: "Loading projects…",
    unavailable: "Directory is unavailable. Select it again.",
    close: "Close project",
    openInEditor: "Open explorer",
    explorer: "Explorer",
    search: "Search file names",
    newFile: "New file",
    newFolder: "New folder",
    refresh: "Refresh",
    rename: "Rename",
    delete: "Delete",
    copyPath: "Copy path",
    save: "Save",
    saved: "Saved",
    conflict: "File changed externally. Reload before saving.",
    reload: "Reload",
    unsaved: "Unsaved",
    empty: "Select a file to edit, or start with a project.",
    diff: "Git changes",
    noChanges: "Working tree clean",
    notGit: "This directory is not a Git repository root",
    openFailed: "Could not open project",
    saveFailed: "Save failed",
    confirmDelete: "Delete this file? Non-empty directories are never recursively deleted.",
    confirmClose: "There are unsaved files. Close the project anyway?",
    unsavedClose: "This tab has unsaved changes. Close it anyway?",
    folderName: "Enter a new folder name",
    fileName: "Enter a new file name",
    projectName: "Enter a new project name",
    newProjectName: "Project name",
    noSearch: "No matching files",
    truncated: "Too many results; showing the first 500.",
    loadMore: "Load more",
    excludedDirectories: "Excluded folders",
    unsavedDiff: "Unsaved diff",
    gitDiff: "Git diff",
    type: "Type",
    branch: "Branch",
    lastOpened: "Last opened",
    changed: "Changed",
    added: "Added",
    deleted: "Deleted",
    untracked: "Untracked",
    name: "Name",
    directory: "Directory",
    file: "File",
    copyDone: "Path copied",
  },
} satisfies Record<Language, Record<string, string>>;

function parentPath(path: string) {
  const index = path.lastIndexOf("/");
  return index < 0 ? "" : path.slice(0, index);
}

function languageForPath(path: string) {
  const extension = path.split(".").pop()?.toLowerCase();
  const languages: Record<string, string> = {
    py: "python",
    js: "javascript",
    jsx: "javascript",
    ts: "typescript",
    tsx: "typescript",
    json: "json",
    yml: "yaml",
    yaml: "yaml",
    toml: "ini",
    md: "markdown",
    html: "html",
    css: "css",
    sql: "sql",
    sh: "shell",
    rs: "rust",
    xml: "xml",
  };
  return languages[extension ?? ""] ?? "plaintext";
}

export default function ProjectWorkspace({
  view,
  language,
  editorFontSize,
  onViewChange,
  onProjectStatus,
}: {
  view: View;
  language: Language;
  editorFontSize: number;
  onViewChange: (view: View) => void;
  onProjectStatus: (project: ProjectSummary | null) => void;
}) {
  const text = copy[language];
  const [projects, setProjects] = useState<ProjectSummary[]>([]);
  const [projectId, setProjectId] = useState<string | null>(null);
  const [directories, setDirectories] = useState<Record<string, DirectoryPage>>({});
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  const [selectedPath, setSelectedPath] = useState("");
  const [openFiles, setOpenFiles] = useState<OpenFile[]>([]);
  const [activePath, setActivePath] = useState<string | null>(null);
  const [git, setGit] = useState<GitSnapshot | null>(null);
  const [gitDiff, setGitDiff] = useState("");
  const [diffPath, setDiffPath] = useState<string | null>(null);
  const [showUnsavedDiff, setShowUnsavedDiff] = useState(false);
  const [search, setSearch] = useState("");
  const [searchResults, setSearchResults] = useState<string[] | null>(null);
  const [searchTruncated, setSearchTruncated] = useState(false);
  const [ignoredDirectories, setIgnoredDirectories] = useState<string[]>([]);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [loading, setLoading] = useState(false);

  const currentProject = projects.find((item) => item.project.id === projectId) ?? null;
  const activeFile = openFiles.find((file) => file.path === activePath) ?? null;
  const dirty = openFiles.some((file) => file.dirty);

  const loadProjects = useCallback(async () => {
    if (!isTauri()) return;
    const result = await invoke<ProjectSummary[]>("list_projects");
    setProjects(result);
    setProjectId((current) => current && result.some((item) => item.project.id === current)
      ? current
      : result[0]?.project.id ?? null);
  }, []);

  const refreshGit = useCallback(async (id: string) => {
    const [snapshot, latestProjects] = await Promise.all([
      invoke<GitSnapshot>("get_project_git_snapshot", { projectId: id }),
      invoke<ProjectSummary[]>("list_projects"),
    ]);
    setGit(snapshot);
    setProjects(latestProjects);
  }, []);

  const loadDirectory = useCallback(async (path: string, append = false) => {
    if (!projectId) return;
    const currentPage = directories[path];
    const page = await invoke<DirectoryPage>("list_project_directory", {
      projectId,
      relativePath: path,
      cursor: append ? currentPage?.nextCursor : null,
    });
    setDirectories((current) => ({
      ...current,
      [path]: {
        entries: append ? [...(current[path]?.entries ?? []), ...page.entries] : page.entries,
        nextCursor: page.nextCursor,
      },
    }));
  }, [directories, projectId]);

  useEffect(() => {
    let active = true;
    if (!isTauri()) return;
    void Promise.all([
      invoke<ProjectSummary[]>("list_projects"),
      invoke<string[]>("get_project_ignored_directories"),
    ])
      .then(([result, ignored]) => {
        if (!active) return;
        setProjects(result);
        setProjectId(result[0]?.project.id ?? null);
        setIgnoredDirectories(ignored);
      })
      .catch((cause: unknown) => active && setError(String(cause)));
    return () => { active = false; };
  }, []);

  useEffect(() => {
    onProjectStatus(currentProject);
  }, [currentProject, onProjectStatus]);

  useEffect(() => {
    if (!projectId) {
      setGit(null);
      setDirectories({});
      setExpanded(new Set());
      return;
    }
    let active = true;
    setDirectories({});
    setExpanded(new Set());
    setOpenFiles([]);
    setActivePath(null);
    setSelectedPath("");
    setSearchResults(null);
    setDiffPath(null);
    setGitDiff("");
    void Promise.all([
      invoke<DirectoryPage>("list_project_directory", { projectId, relativePath: "", cursor: null }),
      invoke<GitSnapshot>("get_project_git_snapshot", { projectId }),
    ]).then(([root, snapshot]) => {
      if (!active) return;
      setDirectories({ "": root });
      setGit(snapshot);
    }).catch((cause: unknown) => active && setError(String(cause)));
    return () => { active = false; };
  }, [projectId]);

  const chooseProject = async () => {
    setError("");
    try {
      setLoading(true);
      const selected = await invoke<ProjectSummary | null>("choose_project");
      if (selected) {
        await loadProjects();
        setProjectId(selected.project.id);
        onViewChange("editor");
      }
    } catch (cause) {
      setError(`${text.openFailed}: ${String(cause)}`);
    } finally {
      setLoading(false);
    }
  };

  const createProject = async () => {
    const name = window.prompt(text.projectName)?.trim();
    if (!name) return;
    setError("");
    try {
      setLoading(true);
      const created = await invoke<ProjectSummary | null>("choose_project_parent_and_create", { name });
      if (created) {
        await loadProjects();
        setProjectId(created.project.id);
        onViewChange("editor");
      }
    } catch (cause) {
      setError(`${text.openFailed}: ${String(cause)}`);
    } finally {
      setLoading(false);
    }
  };

  const activateProject = async (id: string) => {
    setError("");
    try {
      const active = await invoke<ProjectSummary>("reopen_project", { projectId: id });
      setProjects((current) => current.map((item) => item.project.id === id ? active : item));
      setProjectId(id);
      onViewChange("editor");
    } catch (cause) {
      setError(`${text.openFailed}: ${String(cause)}`);
      await loadProjects();
    }
  };

  const openFile = async (path: string) => {
    const existing = openFiles.find((file) => file.path === path);
    if (existing) {
      setActivePath(path);
      onViewChange("editor");
      return;
    }
    if (!projectId) return;
    setError("");
    try {
      const file = await invoke<FileContent>("read_project_file", { projectId, relativePath: path });
      setOpenFiles((current) => [...current, { ...file, savedContent: file.content, dirty: false, externalChanged: false }]);
      setActivePath(path);
      setSelectedPath(path);
      onViewChange("editor");
    } catch (cause) {
      setError(String(cause));
    }
  };

  const saveFile = useCallback(async (file: OpenFile | null) => {
    if (!file || !projectId || !file.dirty) return;
    setError("");
    try {
      const saved = await invoke<FileContent>("save_project_file", {
        projectId,
        relativePath: file.path,
        content: file.content,
        expectedHash: file.hash,
        lineEnding: file.lineEnding,
        bom: file.bom,
      });
      setOpenFiles((current) => current.map((item) =>
        item.path === saved.path
          ? { ...saved, savedContent: saved.content, dirty: false, externalChanged: false }
          : item,
      ));
      setNotice(text.saved);
      await refreshGit(projectId);
      window.setTimeout(() => setNotice(""), 1800);
    } catch (cause) {
      setError(`${text.saveFailed}: ${String(cause)}`);
      if (String(cause).includes("外部") || String(cause).toLowerCase().includes("changed")) {
        setOpenFiles((current) => current.map((item) =>
          item.path === file.path ? { ...item, externalChanged: true } : item,
        ));
      }
    }
  }, [projectId, refreshGit, text.saveFailed, text.saved]);

  useEffect(() => {
    const handleKeyDown = (event: KeyboardEvent) => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s") {
        event.preventDefault();
        void saveFile(activeFile);
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [activeFile, saveFile]);

  useEffect(() => {
    if (!projectId || openFiles.length === 0 || !isTauri()) return;
    const timer = window.setInterval(() => {
      for (const file of openFiles) {
        void invoke<FileContent>("read_project_file", { projectId, relativePath: file.path })
          .then((latest) => {
            if (latest.hash !== file.hash) {
              setOpenFiles((current) => current.map((item) =>
                item.path === file.path ? { ...item, externalChanged: true } : item,
              ));
            }
          })
          .catch(() => {
            setOpenFiles((current) => current.map((item) =>
              item.path === file.path ? { ...item, externalChanged: true } : item,
            ));
          });
      }
    }, 2500);
    return () => window.clearInterval(timer);
  }, [openFiles, projectId]);

  const closeFile = (file: OpenFile) => {
    if (file.dirty && !window.confirm(text.unsavedClose)) return;
    setOpenFiles((current) => current.filter((item) => item.path !== file.path));
    setActivePath((current) => current === file.path
      ? openFiles.find((item) => item.path !== file.path)?.path ?? null
      : current);
  };

  const closeProject = () => {
    if (dirty && !window.confirm(text.confirmClose)) return;
    setProjectId(null);
    setOpenFiles([]);
    setActivePath(null);
    onViewChange("projects");
  };

  const reloadFile = async (file: OpenFile) => {
    if (!projectId) return;
    try {
      const latest = await invoke<FileContent>("read_project_file", { projectId, relativePath: file.path });
      setOpenFiles((current) => current.map((item) =>
        item.path === file.path ? { ...latest, savedContent: latest.content, dirty: false, externalChanged: false } : item,
      ));
    } catch (cause) {
      setError(String(cause));
    }
  };

  const refreshExplorer = async () => {
    if (!projectId) return;
    setError("");
    try {
      await loadDirectory("");
      await refreshGit(projectId);
    } catch (cause) {
      setError(String(cause));
    }
  };

  const configureIgnoredDirectories = async () => {
    const value = window.prompt(text.excludedDirectories, ignoredDirectories.join(", "));
    if (value === null) return;
    try {
      const directories = await invoke<string[]>("set_project_ignored_directories", {
        directories: value.split(",").map((name) => name.trim()).filter(Boolean),
      });
      setIgnoredDirectories(directories);
      setDirectories({});
      setExpanded(new Set());
      await loadDirectory("");
    } catch (cause) {
      setError(String(cause));
    }
  };

  const toggleDirectory = async (path: string) => {
    const next = new Set(expanded);
    if (next.has(path)) {
      next.delete(path);
      setExpanded(next);
      return;
    }
    next.add(path);
    setExpanded(next);
    if (!directories[path]) {
      try {
        await loadDirectory(path);
      } catch (cause) {
        setError(String(cause));
      }
    }
    setSelectedPath(path);
  };

  const runSearch = async () => {
    if (!projectId || !search.trim()) {
      setSearchResults(null);
      return;
    }
    try {
      const result = await invoke<{ paths: string[]; truncated: boolean }>("search_project_files", {
        projectId,
        query: search.trim(),
      });
      setSearchResults(result.paths);
      setSearchTruncated(result.truncated);
    } catch (cause) {
      setError(String(cause));
    }
  };

  const createPath = async (kind: "file" | "directory") => {
    if (!projectId) return;
    const initialDirectory = selectedPath && directories[selectedPath]
      ? selectedPath
      : parentPath(selectedPath);
    const name = window.prompt(kind === "file" ? text.fileName : text.folderName)?.trim();
    if (!name) return;
    const path = [initialDirectory, name].filter(Boolean).join("/");
    try {
      await invoke(kind === "file" ? "create_project_file" : "create_project_directory", {
        projectId,
        relativePath: path,
      });
      await loadDirectory(initialDirectory);
      if (kind === "file") await openFile(path);
    } catch (cause) {
      setError(String(cause));
    }
  };

  const renameSelected = async () => {
    if (!projectId || !selectedPath) return;
    const currentName = selectedPath.split("/").pop() ?? selectedPath;
    const newName = window.prompt(text.rename, currentName)?.trim();
    if (!newName || newName === currentName) return;
    try {
      const newPath = await invoke<string>("rename_project_path", {
        projectId,
        relativePath: selectedPath,
        newName,
      });
      setOpenFiles((current) => current.map((file) =>
        file.path === selectedPath ? { ...file, path: newPath } : file,
      ));
      if (activePath === selectedPath) setActivePath(newPath);
      setSelectedPath(newPath);
      await loadDirectory(parentPath(selectedPath));
    } catch (cause) {
      setError(String(cause));
    }
  };

  const deleteSelected = async () => {
    if (!projectId || !selectedPath || !window.confirm(text.confirmDelete)) return;
    try {
      await invoke("delete_project_path", { projectId, relativePath: selectedPath });
      setOpenFiles((current) => current.filter((file) => file.path !== selectedPath));
      if (activePath === selectedPath) setActivePath(null);
      setSelectedPath("");
      await loadDirectory(parentPath(selectedPath));
      await refreshGit(projectId);
    } catch (cause) {
      setError(String(cause));
    }
  };

  const copySelectedPath = async () => {
    if (!currentProject || !selectedPath) return;
    try {
      const absolute = `${currentProject.project.path.replace(/[\\/]+$/, "")}\\${selectedPath.replace(/\//g, "\\")}`;
      await writeText(absolute);
      setNotice(text.copyDone);
      window.setTimeout(() => setNotice(""), 1800);
    } catch (cause) {
      setError(String(cause));
    }
  };

  const showDiff = async (path: string) => {
    if (!projectId) return;
    setDiffPath(path);
    setError("");
    try {
      setGitDiff(await invoke<string>("get_project_git_diff", { projectId, relativePath: path }));
    } catch (cause) {
      setError(String(cause));
    }
  };

  const renderEntry = (entry: DirectoryEntry, depth = 0): ReactNode => {
    const isDirectory = entry.kind === "directory";
    const isExpanded = expanded.has(entry.path);
    return (
      <div key={entry.path}>
        <button
          type="button"
          className={`project-tree-row ${selectedPath === entry.path ? "selected" : ""}`}
          style={{ paddingLeft: 8 + depth * 14 }}
          disabled={entry.symlink || entry.kind === "other"}
          onClick={() => {
            setSelectedPath(entry.path);
            if (isDirectory) void toggleDirectory(entry.path);
            else void openFile(entry.path);
          }}
          title={entry.symlink ? "Symbolic links are not followed" : entry.path}
        >
          {isDirectory
            ? isExpanded ? <IconChevronDown size={14} /> : <IconChevronRight size={14} />
            : <IconFile size={14} />}
          {isDirectory && <IconFolder size={14} />}
          <span>{entry.name}</span>
        </button>
        {isDirectory && isExpanded && (directories[entry.path]?.entries ?? []).map((child) =>
          renderEntry(child, depth + 1),
        )}
        {isDirectory && isExpanded && directories[entry.path]?.nextCursor && (
          <button type="button" className="project-tree-more" onClick={() => void loadDirectory(entry.path, true)}>
            {text.loadMore}
          </button>
        )}
      </div>
    );
  };

  const changeCounts = useMemo(() => ({
    added: git?.changes.filter((change) => change.status.includes("A") || change.status === "??").length ?? 0,
    deleted: git?.changes.filter((change) => change.status.includes("D")).length ?? 0,
  }), [git]);

  if (!isTauri()) {
    return (
      <section className="project-workspace-unavailable">
        <IconFolder size={32} />
        <h1>{text.projects}</h1>
        <p>{text.desktopOnly}</p>
      </section>
    );
  }

  return (
    <section className="project-workspace">
      <aside className="project-workspace-sidebar">
        <div className="project-sidebar-heading">
          <strong>{projectId ? text.explorer : text.projects}</strong>
          <button type="button" onClick={() => void refreshExplorer()} title={text.refresh} aria-label={text.refresh}>↻</button>
        </div>
        {projectId && currentProject && view !== "projects" ? (
          <>
            <div className="project-sidebar-actions">
              <button type="button" onClick={() => void createPath("file")}>{text.newFile}</button>
              <button type="button" onClick={() => void createPath("directory")}>{text.newFolder}</button>
              <button type="button" onClick={() => void chooseProject()}>{text.open}</button>
              <button type="button" onClick={() => void configureIgnoredDirectories()}>{text.excludedDirectories}</button>
            </div>
            <label className="project-search">
              <span className="sr-only">{text.search}</span>
              <input
                value={search}
                placeholder={text.search}
                onChange={(event) => {
                  setSearch(event.currentTarget.value);
                  if (!event.currentTarget.value) setSearchResults(null);
                }}
                onKeyDown={(event) => event.key === "Enter" && void runSearch()}
              />
            </label>
            {searchResults ? (
              <div className="project-tree">
                {searchResults.length === 0 && <p className="project-muted">{text.noSearch}</p>}
                {searchResults.map((path) => (
                  <button type="button" className="project-tree-row" key={path} onClick={() => void openFile(path)}>
                    <IconFile size={14} /><span>{path}</span>
                  </button>
                ))}
                {searchTruncated && <p className="project-muted">{text.truncated}</p>}
              </div>
            ) : (
              <div className="project-tree">
                {(directories[""]?.entries ?? []).map((entry) => renderEntry(entry))}
                {directories[""]?.nextCursor && (
                  <button type="button" className="project-tree-more" onClick={() => void loadDirectory("", true)}>
                    {text.loadMore}
                  </button>
                )}
              </div>
            )}
            <div className="project-sidebar-actions project-file-actions">
              <button type="button" disabled={!selectedPath} onClick={() => void renameSelected()}>{text.rename}</button>
              <button type="button" disabled={!selectedPath} onClick={() => void deleteSelected()}>{text.delete}</button>
              <button type="button" disabled={!selectedPath} onClick={() => void copySelectedPath()}>{text.copyPath}</button>
            </div>
          </>
        ) : (
          <>
            <div className="project-sidebar-actions">
              <button type="button" onClick={() => void chooseProject()} disabled={loading}>{text.open}</button>
              <button type="button" onClick={() => void createProject()} disabled={loading}>{text.create}</button>
            </div>
            <div className="project-list">
              {projects.map((summary) => (
                <div className="project-list-item" key={summary.project.id}>
                  <button
                    type="button"
                    className="project-list-open"
                    onClick={() => void activateProject(summary.project.id)}
                  >
                    <strong>{summary.project.name}</strong>
                    <span title={summary.project.path}>{summary.project.path}</span>
                    <small>
                      {summary.project.projectType} · {text.lastOpened}: {new Date(Number(summary.project.lastOpenedAt)).toLocaleString()}
                      {!summary.available ? ` · ${text.unavailable}` : ""}
                    </small>
                    <small>
                      {text.branch}: {summary.branch ?? "—"} · {text.changed}: {summary.changedFiles} ·
                      {" "}{text.added}: {summary.addedFiles} · {text.deleted}: {summary.deletedFiles} ·
                      {" "}{text.untracked}: {summary.untrackedFiles}
                    </small>
                  </button>
                  <button
                    type="button"
                    className="project-favorite"
                    aria-label={`${summary.project.favorite ? "Unfavorite" : "Favorite"} ${summary.project.name}`}
                    onClick={async () => {
                      try {
                        await invoke("set_project_favorite", {
                          projectId: summary.project.id,
                          favorite: !summary.project.favorite,
                        });
                        await loadProjects();
                      } catch (cause) {
                        setError(String(cause));
                      }
                    }}
                  >
                    {summary.project.favorite ? <IconStarFilled size={15} /> : <IconStar size={15} />}
                  </button>
                </div>
              ))}
              {projects.length === 0 && <p className="project-muted">{text.noProjects}</p>}
            </div>
          </>
        )}
      </aside>

      <div className="project-workspace-main">
        {currentProject && view === "projects" ? (
          <div className="project-detail project-overview">
            <h1>{text.projects}</h1>
            <p>{text.noProjects}</p>
            <div className="project-overview-list">
              {projects.map((summary) => (
                <button
                  type="button"
                  className="project-overview-item"
                  key={summary.project.id}
                  onClick={() => void activateProject(summary.project.id)}
                >
                  <strong>{summary.project.name}</strong>
                  <span>{summary.project.path}</span>
                  <small>
                    {summary.project.projectType} · {text.lastOpened}: {new Date(Number(summary.project.lastOpenedAt)).toLocaleString()}
                  </small>
                  <small>
                    {text.branch}: {summary.branch ?? "—"} · {text.changed}: {summary.changedFiles} ·
                    {" "}{text.added}: {summary.addedFiles} · {text.deleted}: {summary.deletedFiles} ·
                    {" "}{text.untracked}: {summary.untrackedFiles}
                  </small>
                </button>
              ))}
            </div>
            <div className="project-sidebar-actions">
              <button type="button" onClick={() => onViewChange("editor")}>{text.openInEditor}</button>
              <button type="button" onClick={() => void chooseProject()} disabled={loading}>{text.open}</button>
              <button type="button" onClick={() => void createProject()} disabled={loading}>{text.create}</button>
            </div>
          </div>
        ) : currentProject ? (
          <>
            <header className="project-toolbar">
              <div className="project-heading">
                <strong>{currentProject.project.name}</strong>
                <span title={currentProject.project.path}>{currentProject.project.path}</span>
              </div>
              {projectId && (
                <div className="project-toolbar-actions">
                  <span>{git?.branch ? `${text.branch}: ${git.branch}` : git?.isGitRepository ? "HEAD" : text.notGit}</span>
                  <button type="button" onClick={() => onViewChange("projects")}>{text.projects}</button>
                  <button type="button" onClick={closeProject}>{text.close}</button>
                </div>
              )}
            </header>
            {error && <div className="project-message error" role="alert">{error}</div>}
            {notice && <div className="project-message success" role="status">{notice}</div>}
            {currentProject.available ? view === "diff" ? (
              <div className="project-diff-view">
                <div className="project-diff-list">
                  <h2>{text.diff} ({git?.changes.length ?? 0})</h2>
                  <div className="project-diff-counts">+{changeCounts.added} −{changeCounts.deleted}</div>
                  {!git?.isGitRepository && <p className="project-muted">{text.notGit}</p>}
                  {git?.changes.map((change) => (
                    <button
                      type="button"
                      className={`project-tree-row ${diffPath === change.path ? "selected" : ""}`}
                      key={change.path}
                      onClick={() => void showDiff(change.path)}
                    >
                      <span className="project-change-status">{change.status}</span>
                      <span>{change.path}</span>
                    </button>
                  ))}
                  {git?.isGitRepository && git.changes.length === 0 && <p className="project-muted">{text.noChanges}</p>}
                </div>
                <div className="project-diff-content">
                  <div className="project-diff-header">{diffPath ?? text.gitDiff}</div>
                  {diffPath ? <pre>{gitDiff || text.noChanges}</pre> : <p className="project-muted">{text.empty}</p>}
                </div>
              </div>
            ) : (
              <div className="project-editor-area">
                {openFiles.length > 0 && (
                  <div className="project-tabs">
                    {openFiles.map((file) => (
                      <div className={`project-tab ${file.path === activePath ? "active" : ""}`} key={file.path}>
                        <button type="button" onClick={() => setActivePath(file.path)}>
                          {file.path.split("/").pop()} {file.dirty ? "●" : ""}
                        </button>
                        <button type="button" aria-label={`Close ${file.path}`} onClick={() => closeFile(file)}>×</button>
                      </div>
                    ))}
                    <div className="project-tab-actions">
                      <button type="button" disabled={!activeFile?.dirty} onClick={() => void saveFile(activeFile)}>{text.save}</button>
                      <button type="button" disabled={!activeFile} onClick={() => setShowUnsavedDiff((value) => !value)}>{text.unsavedDiff}</button>
                      <button type="button" onClick={() => onViewChange("diff")}>{text.gitDiff}</button>
                    </div>
                  </div>
                )}
                {activeFile ? (
                  <>
                    {activeFile.externalChanged && (
                      <div className="project-message error">
                        {text.conflict}
                        <button type="button" onClick={() => void reloadFile(activeFile)}>{text.reload}</button>
                      </div>
                    )}
                    {showUnsavedDiff ? (
                      <DiffEditor
                        height="100%"
                        language={languageForPath(activeFile.path)}
                        original={activeFile.savedContent}
                        modified={activeFile.content}
                        theme="vs-dark"
                        options={{ readOnly: true, renderSideBySide: true, automaticLayout: true, minimap: { enabled: false } }}
                      />
                    ) : (
                      <Editor
                        height="100%"
                        path={activeFile.path}
                        language={languageForPath(activeFile.path)}
                        value={activeFile.content}
                        theme={document.documentElement.dataset.theme === "light" ? "vs" : "vs-dark"}
                        onChange={(value) => setOpenFiles((current) => current.map((file) =>
                          file.path === activeFile.path
                            ? { ...file, content: value ?? "", dirty: (value ?? "") !== file.savedContent }
                            : file,
                        ))}
                        options={{
                          automaticLayout: true,
                          fontSize: editorFontSize,
                          minimap: { enabled: false },
                          scrollBeyondLastLine: false,
                          wordWrap: "off",
                          tabSize: 4,
                          insertSpaces: true,
                        }}
                      />
                    )}
                  </>
                ) : (
                  <div className="project-editor-empty">{text.empty}</div>
                )}
              </div>
            ) : (
              <div className="project-detail">
                <h1>{currentProject.project.name}</h1>
                <p className="project-message error">{text.unavailable}</p>
              </div>
            )}
          </>
        ) : (
          <div className="project-detail">
            <h1>{text.projects}</h1>
            <p>{projects.length ? text.noProjects : text.noProjects}</p>
            <div className="project-sidebar-actions">
              <button type="button" onClick={() => void chooseProject()} disabled={loading}>{text.open}</button>
              <button type="button" onClick={() => void createProject()} disabled={loading}>{text.create}</button>
            </div>
          </div>
        )}
      </div>
    </section>
  );
}
