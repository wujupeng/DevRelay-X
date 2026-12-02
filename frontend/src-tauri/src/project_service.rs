use std::{
    collections::{BTreeMap, HashSet},
    fs,
    io::{Read, Write},
    path::{Component, Path, PathBuf},
    process::{Command, Stdio},
    sync::Mutex,
    time::{SystemTime, UNIX_EPOCH},
};

use cap_std::{
    ambient_authority,
    fs::{Dir, OpenOptions},
};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use uuid::Uuid;

const MAX_FILE_BYTES: u64 = 1_048_576;
const MAX_GIT_OUTPUT_BYTES: usize = 4_194_304;
const MAX_DIRECTORY_ENTRIES: usize = 500;
const DEFAULT_IGNORED_DIRECTORIES: &[&str] = &[
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    "target",
    "dist",
    "build",
    ".cache",
];

#[derive(Debug, thiserror::Error)]
pub enum ProjectError {
    #[error("{0}")]
    Invalid(String),
    #[error("project registry could not be loaded or saved")]
    Registry,
    #[error("project is no longer available")]
    ProjectUnavailable,
    #[error("file changed outside the editor; reload it before saving")]
    FileConflict,
    #[error("file exceeds the 1 MiB editor limit")]
    FileTooLarge,
    #[error("binary or non-UTF-8 files cannot be opened in the editor")]
    NotText,
    #[error("Git output exceeds the safe display limit")]
    GitOutputTooLarge,
    #[error("Git operation failed: {message}")]
    Git {
        message: String,
        exit_code: Option<i32>,
    },
    #[error(transparent)]
    Io(#[from] std::io::Error),
}

type Result<T> = std::result::Result<T, ProjectError>;

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Project {
    pub id: String,
    pub name: String,
    pub path: String,
    pub project_type: String,
    pub favorite: bool,
    pub last_opened_at: u128,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct ProjectSummary {
    pub project: Project,
    pub available: bool,
    pub is_git_repository: bool,
    pub branch: Option<String>,
    pub changed_files: usize,
    pub added_files: usize,
    pub deleted_files: usize,
    pub untracked_files: usize,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct DirectoryEntry {
    pub name: String,
    pub path: String,
    pub kind: String,
    pub symlink: bool,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct DirectoryPage {
    pub entries: Vec<DirectoryEntry>,
    pub next_cursor: Option<String>,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct FileContent {
    pub path: String,
    pub content: String,
    pub hash: String,
    pub line_ending: String,
    pub bom: bool,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct GitFileChange {
    pub path: String,
    pub status: String,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct GitSnapshot {
    pub is_git_repository: bool,
    pub branch: Option<String>,
    pub changes: Vec<GitFileChange>,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct SearchResults {
    pub paths: Vec<String>,
    pub truncated: bool,
}

#[derive(Deserialize, Serialize)]
struct Registry {
    #[serde(default = "default_ignored_directories")]
    ignored_directories: Vec<String>,
    #[serde(default)]
    projects: Vec<Project>,
}

pub struct ProjectService {
    registry_path: PathBuf,
    registry: Mutex<Registry>,
}

impl ProjectService {
    pub fn new(registry_path: PathBuf) -> Result<Self> {
        let registry = if registry_path.exists() {
            let bytes = fs::read(&registry_path).map_err(|_| ProjectError::Registry)?;
            serde_json::from_slice(&bytes).map_err(|_| ProjectError::Registry)?
        } else {
            Registry {
                ignored_directories: default_ignored_directories(),
                projects: Vec::new(),
            }
        };
        Ok(Self {
            registry_path,
            registry: Mutex::new(registry),
        })
    }

    pub fn list_projects(&self) -> Result<Vec<ProjectSummary>> {
        let mut projects = self.lock()?.projects.clone();
        projects.sort_by(|left, right| {
            right
                .favorite
                .cmp(&left.favorite)
                .then_with(|| right.last_opened_at.cmp(&left.last_opened_at))
        });
        projects
            .into_iter()
            .map(|project| self.project_summary(project))
            .collect()
    }

    pub fn open_project(&self, path: &str) -> Result<ProjectSummary> {
        let selected = PathBuf::from(path);
        let canonical = fs::canonicalize(&selected)
            .map_err(|_| ProjectError::Invalid("所选项目目录不存在或不可访问".to_owned()))?;
        if !canonical.is_dir() {
            return Err(ProjectError::Invalid("所选路径不是目录".to_owned()));
        }
        fs::read_dir(&canonical)
            .map_err(|_| ProjectError::Invalid("没有读取项目目录的权限".to_owned()))?;

        let mut registry = self.lock()?;
        let canonical_path = canonical.to_string_lossy().into_owned();
        let project = if let Some(existing) = registry
            .projects
            .iter_mut()
            .find(|project| project.path == canonical_path)
        {
            existing.last_opened_at = now_millis();
            existing.clone()
        } else {
            let project = Project {
                id: Uuid::new_v4().to_string(),
                name: canonical
                    .file_name()
                    .and_then(|name| name.to_str())
                    .unwrap_or("Project")
                    .to_owned(),
                path: canonical_path,
                project_type: detect_project_type(&canonical),
                favorite: false,
                last_opened_at: now_millis(),
            };
            registry.projects.push(project.clone());
            project
        };
        self.persist(&registry)?;
        drop(registry);
        self.project_summary(project)
    }

    pub fn reopen_project(&self, project_id: &str) -> Result<ProjectSummary> {
        let mut registry = self.lock()?;
        let project = registry
            .projects
            .iter_mut()
            .find(|project| project.id == project_id)
            .ok_or(ProjectError::ProjectUnavailable)?;
        let path = PathBuf::from(&project.path);
        let canonical = fs::canonicalize(&path).map_err(|_| ProjectError::ProjectUnavailable)?;
        if canonical != path || !canonical.is_dir() {
            return Err(ProjectError::ProjectUnavailable);
        }
        fs::read_dir(&canonical).map_err(|_| ProjectError::ProjectUnavailable)?;
        project.last_opened_at = now_millis();
        let project = project.clone();
        self.persist(&registry)?;
        drop(registry);
        self.project_summary(project)
    }

    pub fn create_project(&self, parent_path: &str, name: &str) -> Result<ProjectSummary> {
        validate_name(name)?;
        let parent = fs::canonicalize(parent_path)
            .map_err(|_| ProjectError::Invalid("所选父目录不存在或不可访问".to_owned()))?;
        if !parent.is_dir() {
            return Err(ProjectError::Invalid("所选父路径不是目录".to_owned()));
        }
        let destination = parent.join(name);
        fs::create_dir(&destination).map_err(|error| match error.kind() {
            std::io::ErrorKind::AlreadyExists => {
                ProjectError::Invalid("同名文件或目录已存在".to_owned())
            }
            _ => error.into(),
        })?;
        self.open_project(&destination.to_string_lossy())
    }

    pub fn set_favorite(&self, project_id: &str, favorite: bool) -> Result<()> {
        let mut registry = self.lock()?;
        let project = registry
            .projects
            .iter_mut()
            .find(|project| project.id == project_id)
            .ok_or(ProjectError::ProjectUnavailable)?;
        project.favorite = favorite;
        self.persist(&registry)
    }

    pub fn ignored_directories(&self) -> Result<Vec<String>> {
        Ok(self.lock()?.ignored_directories.clone())
    }

    pub fn set_ignored_directories(&self, directories: Vec<String>) -> Result<Vec<String>> {
        if directories.len() > 64 {
            return Err(ProjectError::Invalid(
                "排除目录数量不能超过 64 个".to_owned(),
            ));
        }
        let mut normalized = Vec::new();
        let mut seen = HashSet::new();
        for directory in directories {
            let directory = directory.trim();
            validate_name(directory)?;
            let key = directory.to_lowercase();
            if seen.insert(key) {
                normalized.push(directory.to_owned());
            }
        }
        if !seen.contains(".git") {
            normalized.push(".git".to_owned());
        }
        normalized.sort_by_key(|name| name.to_lowercase());
        let mut registry = self.lock()?;
        registry.ignored_directories = normalized;
        self.persist(&registry)?;
        Ok(registry.ignored_directories.clone())
    }

    pub fn list_directory(
        &self,
        project_id: &str,
        relative_path: &str,
        cursor: Option<&str>,
    ) -> Result<DirectoryPage> {
        let project = self.project(project_id)?;
        let relative = validate_relative_path(relative_path, true)?;
        let root = self.open_root(&project)?;
        let directory = open_directory(&root, &relative)?;
        let ignored = self.ignored_names()?;
        let cursor = cursor.unwrap_or_default();
        let mut entries = BTreeMap::new();
        for entry in directory.entries()? {
            let entry = entry?;
            let name = entry.file_name().to_string_lossy().into_owned();
            if name.as_str() <= cursor || ignored.contains(&name.to_lowercase()) {
                continue;
            }
            let file_type = entry.file_type()?;
            let symlink = file_type.is_symlink();
            let kind = if symlink {
                "symlink"
            } else if file_type.is_dir() {
                "directory"
            } else if file_type.is_file() {
                "file"
            } else {
                "other"
            };
            let child_path = if relative.as_os_str().is_empty() {
                name.clone()
            } else {
                format!("{}/{}", relative.to_string_lossy().replace('\\', "/"), name)
            };
            entries.insert(
                name.clone(),
                DirectoryEntry {
                    name,
                    path: child_path,
                    kind: kind.to_owned(),
                    symlink,
                },
            );
            if entries.len() > MAX_DIRECTORY_ENTRIES + 1 {
                if let Some(last) = entries.keys().next_back().cloned() {
                    entries.remove(&last);
                }
            }
        }
        let has_more = entries.len() > MAX_DIRECTORY_ENTRIES;
        let mut entries: Vec<_> = entries.into_values().collect();
        entries.truncate(MAX_DIRECTORY_ENTRIES);
        let next_cursor = if has_more {
            entries.last().map(|entry| entry.name.clone())
        } else {
            None
        };
        Ok(DirectoryPage {
            entries,
            next_cursor,
        })
    }

    pub fn search_files(&self, project_id: &str, query: &str) -> Result<SearchResults> {
        let query = query.trim().to_lowercase();
        if query.is_empty() || query.len() > 200 {
            return Err(ProjectError::Invalid("搜索内容无效".to_owned()));
        }
        let project = self.project(project_id)?;
        let root = self.open_root(&project)?;
        let ignored = self.ignored_names()?;
        let mut pending = vec![(root, PathBuf::new(), 0usize)];
        let mut paths = Vec::new();
        let mut visited = 0usize;
        let mut truncated = false;

        while let Some((directory, relative, depth)) = pending.pop() {
            if depth >= 32 {
                truncated = true;
                continue;
            }
            for entry in directory.entries()? {
                let entry = entry?;
                let name = entry.file_name().to_string_lossy().into_owned();
                if ignored.contains(&name.to_lowercase()) {
                    continue;
                }
                visited += 1;
                if visited > 20_000 {
                    truncated = true;
                    pending.clear();
                    break;
                }
                let path = relative.join(&name);
                let file_type = entry.file_type()?;
                if file_type.is_symlink() || (!file_type.is_file() && !file_type.is_dir()) {
                    continue;
                }
                if file_type.is_file() && name.to_lowercase().contains(&query) {
                    paths.push(path.to_string_lossy().replace('\\', "/"));
                    if paths.len() >= 500 {
                        truncated = true;
                        pending.clear();
                        break;
                    }
                } else if file_type.is_dir() {
                    let child = open_directory(&directory, Path::new(&name))?;
                    pending.push((child, path, depth + 1));
                }
            }
        }
        paths.sort();
        Ok(SearchResults { paths, truncated })
    }

    pub fn read_file(&self, project_id: &str, relative_path: &str) -> Result<FileContent> {
        let project = self.project(project_id)?;
        let relative = validate_relative_path(relative_path, false)?;
        reject_protected_path(&relative)?;
        let root = self.open_root(&project)?;
        let (parent, name) = open_parent(&root, &relative)?;
        reject_symlink(&parent, &name)?;
        let file = parent.open(&name)?;
        let metadata = file.metadata()?;
        if !metadata.is_file() {
            return Err(ProjectError::Invalid("所选路径不是普通文件".to_owned()));
        }
        if metadata.len() > MAX_FILE_BYTES {
            return Err(ProjectError::FileTooLarge);
        }
        let mut bytes = Vec::new();
        file.take(MAX_FILE_BYTES + 1).read_to_end(&mut bytes)?;
        if bytes.len() as u64 > MAX_FILE_BYTES {
            return Err(ProjectError::FileTooLarge);
        }
        let hash = hash_bytes(&bytes);
        let bom = bytes.starts_with(&[0xEF, 0xBB, 0xBF]);
        let content_bytes = if bom { &bytes[3..] } else { &bytes[..] };
        if content_bytes.contains(&0) {
            return Err(ProjectError::NotText);
        }
        let line_ending = if content_bytes.windows(2).any(|window| window == b"\r\n") {
            "crlf"
        } else {
            "lf"
        };
        let content = std::str::from_utf8(content_bytes)
            .map_err(|_| ProjectError::NotText)?
            .replace("\r\n", "\n");
        Ok(FileContent {
            path: relative.to_string_lossy().replace('\\', "/"),
            content,
            hash,
            line_ending: line_ending.to_owned(),
            bom,
        })
    }

    pub fn save_file(
        &self,
        project_id: &str,
        relative_path: &str,
        content: &str,
        expected_hash: &str,
        line_ending: &str,
        bom: bool,
    ) -> Result<FileContent> {
        if content.len() > MAX_FILE_BYTES as usize {
            return Err(ProjectError::FileTooLarge);
        }
        if !matches!(line_ending, "lf" | "crlf") {
            return Err(ProjectError::Invalid("换行格式无效".to_owned()));
        }
        let project = self.project(project_id)?;
        let relative = validate_relative_path(relative_path, false)?;
        reject_protected_path(&relative)?;
        let root = self.open_root(&project)?;
        let (parent, name) = open_parent(&root, &relative)?;
        reject_symlink(&parent, &name)?;

        let current = read_bytes(&parent, &name)?;
        if hash_bytes(&current) != expected_hash {
            return Err(ProjectError::FileConflict);
        }

        let normalized = content.replace("\r\n", "\n");
        let output = if line_ending == "crlf" {
            normalized.replace('\n', "\r\n")
        } else {
            normalized
        };
        let mut bytes = Vec::with_capacity(output.len() + usize::from(bom) * 3);
        if bom {
            bytes.extend_from_slice(&[0xEF, 0xBB, 0xBF]);
        }
        bytes.extend_from_slice(output.as_bytes());
        if bytes.len() as u64 > MAX_FILE_BYTES {
            return Err(ProjectError::FileTooLarge);
        }

        let temp_name = format!(".devrelay-save-{}.tmp", Uuid::new_v4());
        let mut options = OpenOptions::new();
        options.write(true).create_new(true);
        let mut temp = parent.open_with(&temp_name, &options)?;
        temp.write_all(&bytes)?;
        temp.sync_all()?;
        drop(temp);

        let latest = read_bytes(&parent, &name)?;
        if hash_bytes(&latest) != expected_hash {
            let _ = parent.remove_file(&temp_name);
            return Err(ProjectError::FileConflict);
        }
        if let Err(error) = parent.rename(&temp_name, &parent, &name) {
            let _ = parent.remove_file(&temp_name);
            return Err(error.into());
        }
        self.read_file(project_id, relative_path)
    }

    pub fn create_file(&self, project_id: &str, relative_path: &str) -> Result<()> {
        let project = self.project(project_id)?;
        let relative = validate_relative_path(relative_path, false)?;
        reject_protected_path(&relative)?;
        let root = self.open_root(&project)?;
        let (parent, name) = open_parent(&root, &relative)?;
        let mut options = OpenOptions::new();
        options.write(true).create_new(true);
        parent.open_with(name, &options)?;
        Ok(())
    }

    pub fn create_directory(&self, project_id: &str, relative_path: &str) -> Result<()> {
        let project = self.project(project_id)?;
        let relative = validate_relative_path(relative_path, false)?;
        reject_protected_path(&relative)?;
        let root = self.open_root(&project)?;
        let (parent, name) = open_parent(&root, &relative)?;
        parent.create_dir(name)?;
        Ok(())
    }

    pub fn rename_path(
        &self,
        project_id: &str,
        relative_path: &str,
        new_name: &str,
    ) -> Result<String> {
        validate_name(new_name)?;
        let project = self.project(project_id)?;
        let relative = validate_relative_path(relative_path, false)?;
        reject_protected_path(&relative)?;
        let root = self.open_root(&project)?;
        let (parent, name) = open_parent(&root, &relative)?;
        reject_symlink(&parent, &name)?;
        let destination = PathBuf::from(new_name);
        match parent.symlink_metadata(&destination) {
            Ok(_) => return Err(ProjectError::Invalid("目标名称已存在".to_owned())),
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => {}
            Err(error) => return Err(error.into()),
        }
        parent.rename(&name, &parent, &destination)?;
        let parent_path = relative.parent().unwrap_or_else(|| Path::new(""));
        let new_path = parent_path.join(new_name);
        Ok(new_path.to_string_lossy().replace('\\', "/"))
    }

    pub fn delete_path(&self, project_id: &str, relative_path: &str) -> Result<()> {
        let project = self.project(project_id)?;
        let relative = validate_relative_path(relative_path, false)?;
        reject_protected_path(&relative)?;
        let root = self.open_root(&project)?;
        let (parent, name) = open_parent(&root, &relative)?;
        reject_symlink(&parent, &name)?;
        let metadata = parent.symlink_metadata(&name)?;
        if metadata.is_dir() {
            parent.remove_dir(name)?;
        } else if metadata.is_file() {
            parent.remove_file(name)?;
        } else {
            return Err(ProjectError::Invalid(
                "不支持删除此类文件系统对象".to_owned(),
            ));
        }
        Ok(())
    }

    pub fn git_snapshot(&self, project_id: &str) -> Result<GitSnapshot> {
        let project = self.project(project_id)?;
        let _root = self.open_root(&project)?;
        let root_path = PathBuf::from(&project.path);
        let git_root = match run_git(&root_path, &["rev-parse", "--show-toplevel"], 32 * 1024) {
            Ok(git_root) => git_root,
            Err(ProjectError::Git {
                exit_code: Some(128),
                ..
            }) => {
                return Ok(GitSnapshot {
                    is_git_repository: false,
                    branch: None,
                    changes: Vec::new(),
                });
            }
            Err(error) => return Err(error),
        };
        let canonical_git_root = fs::canonicalize(git_root.trim())?;
        if canonical_git_root != root_path {
            return Ok(GitSnapshot {
                is_git_repository: false,
                branch: None,
                changes: Vec::new(),
            });
        }
        let branch = run_git(&root_path, &["branch", "--show-current"], 32 * 1024)?
            .trim()
            .to_owned();
        let output = run_git(
            &root_path,
            &["status", "--porcelain=v1", "-z", "--untracked-files=all"],
            MAX_GIT_OUTPUT_BYTES,
        )?;
        let changes = parse_git_status(&output);
        Ok(GitSnapshot {
            is_git_repository: true,
            branch: Some(branch),
            changes,
        })
    }

    pub fn git_diff(&self, project_id: &str, relative_path: &str) -> Result<String> {
        let project = self.project(project_id)?;
        let relative = validate_relative_path(relative_path, false)?;
        reject_protected_path(&relative)?;
        let root = PathBuf::from(&project.path);
        let _cap_root = self.open_root(&project)?;
        if !self.git_snapshot(project_id)?.is_git_repository {
            return Err(ProjectError::Invalid(
                "当前项目目录不是 Git 仓库根目录".to_owned(),
            ));
        }
        let path = relative.to_string_lossy().replace('\\', "/");
        let tracked = run_git(
            &root,
            &[
                "-c",
                "core.fsmonitor=false",
                "diff",
                "HEAD",
                "--no-ext-diff",
                "--no-textconv",
                "--unified=3",
                "--",
                &path,
            ],
            MAX_GIT_OUTPUT_BYTES,
        );
        match tracked {
            Ok(diff) if !diff.is_empty() => Ok(diff),
            Ok(_) => {
                let null_device = if cfg!(windows) { "NUL" } else { "/dev/null" };
                let untracked = git_command(
                    &root,
                    &[
                        "diff",
                        "--no-index",
                        "--no-ext-diff",
                        "--no-textconv",
                        "--unified=3",
                        "--",
                        null_device,
                    ],
                )
                .arg(&relative)
                .stdout(Stdio::piped())
                .stderr(Stdio::piped())
                .spawn()
                .map_err(|_| git_error("could not start Git diff", None))?;
                read_bounded_child(untracked, MAX_GIT_OUTPUT_BYTES, Some(1))
            }
            Err(error) => Err(error),
        }
    }

    fn project_summary(&self, project: Project) -> Result<ProjectSummary> {
        let snapshot = match self.git_snapshot(&project.id) {
            Ok(snapshot) => snapshot,
            Err(ProjectError::ProjectUnavailable) => {
                return Ok(ProjectSummary {
                    project,
                    available: false,
                    is_git_repository: false,
                    branch: None,
                    changed_files: 0,
                    added_files: 0,
                    deleted_files: 0,
                    untracked_files: 0,
                });
            }
            Err(error) => return Err(error),
        };
        let changed_files = snapshot.changes.len();
        let added_files = snapshot
            .changes
            .iter()
            .filter(|change| change.status.contains('A') || change.status == "??")
            .count();
        let deleted_files = snapshot
            .changes
            .iter()
            .filter(|change| change.status.contains('D'))
            .count();
        let untracked_files = snapshot
            .changes
            .iter()
            .filter(|change| change.status == "??")
            .count();
        Ok(ProjectSummary {
            project,
            available: true,
            is_git_repository: snapshot.is_git_repository,
            branch: snapshot.branch,
            changed_files,
            added_files,
            deleted_files,
            untracked_files,
        })
    }

    fn project(&self, project_id: &str) -> Result<Project> {
        self.lock()?
            .projects
            .iter()
            .find(|project| project.id == project_id)
            .cloned()
            .ok_or(ProjectError::ProjectUnavailable)
    }

    fn ignored_names(&self) -> Result<HashSet<String>> {
        Ok(self
            .lock()?
            .ignored_directories
            .iter()
            .map(|name| name.to_lowercase())
            .collect())
    }

    fn open_root(&self, project: &Project) -> Result<Dir> {
        let path = PathBuf::from(&project.path);
        let canonical = fs::canonicalize(&path).map_err(|_| ProjectError::ProjectUnavailable)?;
        if canonical != path || !canonical.is_dir() {
            return Err(ProjectError::ProjectUnavailable);
        }
        Dir::open_ambient_dir(&canonical, ambient_authority()).map_err(ProjectError::Io)
    }

    fn lock(&self) -> Result<std::sync::MutexGuard<'_, Registry>> {
        self.registry.lock().map_err(|_| ProjectError::Registry)
    }

    fn persist(&self, registry: &Registry) -> Result<()> {
        let parent = self.registry_path.parent().ok_or(ProjectError::Registry)?;
        fs::create_dir_all(parent).map_err(|_| ProjectError::Registry)?;
        let bytes = serde_json::to_vec_pretty(registry).map_err(|_| ProjectError::Registry)?;
        let mut temporary =
            tempfile::NamedTempFile::new_in(parent).map_err(|_| ProjectError::Registry)?;
        temporary
            .write_all(&bytes)
            .map_err(|_| ProjectError::Registry)?;
        temporary
            .as_file()
            .sync_all()
            .map_err(|_| ProjectError::Registry)?;
        temporary
            .persist(&self.registry_path)
            .map_err(|_| ProjectError::Registry)?;
        Ok(())
    }
}

fn default_ignored_directories() -> Vec<String> {
    DEFAULT_IGNORED_DIRECTORIES
        .iter()
        .map(|name| (*name).to_owned())
        .collect()
}

fn open_directory(root: &Dir, relative: &Path) -> Result<Dir> {
    let mut current = root.try_clone()?;
    for component in relative.components() {
        let Component::Normal(name) = component else {
            return Err(ProjectError::Invalid("目录路径无效".to_owned()));
        };
        let metadata = current.symlink_metadata(name)?;
        if metadata.file_type().is_symlink() || !metadata.is_dir() {
            return Err(ProjectError::Invalid("目录不可访问".to_owned()));
        }
        current = current.open_dir(name)?;
    }
    Ok(current)
}

fn open_parent(root: &Dir, relative: &Path) -> Result<(Dir, PathBuf)> {
    let name = relative
        .file_name()
        .ok_or_else(|| ProjectError::Invalid("文件路径无效".to_owned()))?;
    let parent = relative.parent().unwrap_or_else(|| Path::new(""));
    Ok((open_directory(root, parent)?, PathBuf::from(name)))
}

fn reject_symlink(parent: &Dir, name: &Path) -> Result<()> {
    let metadata = parent.symlink_metadata(name)?;
    if metadata.file_type().is_symlink() {
        return Err(ProjectError::Invalid(
            "不允许通过符号链接访问文件".to_owned(),
        ));
    }
    Ok(())
}

fn read_bytes(parent: &Dir, name: &Path) -> Result<Vec<u8>> {
    reject_symlink(parent, name)?;
    let file = parent.open(name)?;
    let metadata = file.metadata()?;
    if !metadata.is_file() {
        return Err(ProjectError::Invalid("所选路径不是普通文件".to_owned()));
    }
    if metadata.len() > MAX_FILE_BYTES {
        return Err(ProjectError::FileTooLarge);
    }
    let mut bytes = Vec::new();
    file.take(MAX_FILE_BYTES + 1).read_to_end(&mut bytes)?;
    if bytes.len() as u64 > MAX_FILE_BYTES {
        return Err(ProjectError::FileTooLarge);
    }
    Ok(bytes)
}

fn validate_relative_path(value: &str, allow_empty: bool) -> Result<PathBuf> {
    if value.is_empty() && allow_empty {
        return Ok(PathBuf::new());
    }
    if value.is_empty() || value.contains('\0') {
        return Err(ProjectError::Invalid("文件路径无效".to_owned()));
    }
    let path = Path::new(value);
    let mut normalized = PathBuf::new();
    for component in path.components() {
        let Component::Normal(name) = component else {
            return Err(ProjectError::Invalid(
                "文件路径必须位于项目根目录内".to_owned(),
            ));
        };
        let name = name.to_string_lossy();
        validate_name(&name)?;
        normalized.push(name.as_ref());
    }
    if normalized.as_os_str().is_empty() {
        return Err(ProjectError::Invalid("文件路径无效".to_owned()));
    }
    Ok(normalized)
}

fn validate_name(name: &str) -> Result<()> {
    let reserved = [
        "CON", "PRN", "AUX", "NUL", "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8",
        "COM9", "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
    ];
    let reserved_base = name
        .split('.')
        .next()
        .unwrap_or_default()
        .to_ascii_uppercase();
    if name.is_empty()
        || name == "."
        || name == ".."
        || name.len() > 255
        || name.ends_with(' ')
        || name.ends_with('.')
        || name.chars().any(|character| {
            character.is_control()
                || matches!(
                    character,
                    '<' | '>' | ':' | '"' | '/' | '\\' | '|' | '?' | '*'
                )
        })
        || reserved.contains(&reserved_base.as_str())
    {
        return Err(ProjectError::Invalid("文件名无效".to_owned()));
    }
    Ok(())
}

fn reject_protected_path(path: &Path) -> Result<()> {
    if path
        .components()
        .filter_map(|component| component.as_os_str().to_str())
        .any(|component| component.eq_ignore_ascii_case(".git"))
    {
        return Err(ProjectError::Invalid(
            "不允许访问 Git 元数据目录".to_owned(),
        ));
    }
    Ok(())
}

fn detect_project_type(root: &Path) -> String {
    if root.join("pyproject.toml").is_file() || root.join("requirements.txt").is_file() {
        "Python".to_owned()
    } else if root.join("package.json").is_file() {
        "Node.js".to_owned()
    } else if root.join("Cargo.toml").is_file() {
        "Rust".to_owned()
    } else if root.join(".git").exists() {
        "Git".to_owned()
    } else {
        "代码目录".to_owned()
    }
}

fn now_millis() -> u128 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_millis()
}

fn hash_bytes(bytes: &[u8]) -> String {
    format!("{:x}", Sha256::digest(bytes))
}

fn run_git(root: &Path, args: &[&str], max_bytes: usize) -> Result<String> {
    let child = git_command(root, args)
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|_| git_error("could not start Git", None))?;
    read_bounded_child(child, max_bytes, None)
}

fn git_command(root: &Path, args: &[&str]) -> Command {
    let empty_global_config = if cfg!(windows) { "NUL" } else { "/dev/null" };
    let mut command = Command::new("git");
    command
        .current_dir(root)
        .arg("-c")
        .arg("core.fsmonitor=false")
        .args(args);
    for (key, _) in std::env::vars_os() {
        if key
            .to_string_lossy()
            .to_ascii_uppercase()
            .starts_with("GIT_")
        {
            command.env_remove(key);
        }
    }
    command
        .env("GIT_CONFIG_NOSYSTEM", "1")
        .env("GIT_CONFIG_GLOBAL", empty_global_config)
        .env("GIT_TERMINAL_PROMPT", "0")
        .env("GIT_OPTIONAL_LOCKS", "0");
    command
}

fn read_bounded_child(
    mut child: std::process::Child,
    max_bytes: usize,
    allowed_exit_code: Option<i32>,
) -> Result<String> {
    let stdout = child
        .stdout
        .take()
        .ok_or_else(|| git_error("stdout is unavailable", None))?;
    let mut bytes = Vec::new();
    stdout.take(max_bytes as u64 + 1).read_to_end(&mut bytes)?;
    if bytes.len() > max_bytes {
        let _ = child.kill();
        let _ = child.wait();
        return Err(ProjectError::GitOutputTooLarge);
    }
    let status = child
        .wait()
        .map_err(|_| git_error("could not wait for Git", None))?;
    if !status.success() && !allowed_exit_code.is_some_and(|code| status.code() == Some(code)) {
        let mut stderr = Vec::new();
        if let Some(stream) = child.stderr.take() {
            stream.take(4096).read_to_end(&mut stderr)?;
        }
        let detail = String::from_utf8_lossy(&stderr).trim().to_owned();
        return Err(git_error(
            &format!(
                "exit code {:?}{}",
                status.code(),
                if detail.is_empty() {
                    String::new()
                } else {
                    format!(": {detail}")
                }
            ),
            status.code(),
        ));
    }
    String::from_utf8(bytes).map_err(|_| git_error("output was not UTF-8", status.code()))
}

fn git_error(message: &str, exit_code: Option<i32>) -> ProjectError {
    ProjectError::Git {
        message: message.to_owned(),
        exit_code,
    }
}

fn parse_git_status(output: &str) -> Vec<GitFileChange> {
    let mut seen = HashSet::new();
    let mut records = output.split('\0');
    let mut changes = Vec::new();
    while let Some(record) = records.next() {
        if record.len() < 4 {
            continue;
        }
        let Some(status) = record.get(..2) else {
            continue;
        };
        let Some(path) = record.get(3..) else {
            continue;
        };
        if status.contains('R') || status.contains('C') {
            records.next();
        }
        if seen.insert(path.to_owned()) {
            changes.push(GitFileChange {
                path: path.to_owned(),
                status: status.to_owned(),
            });
        }
    }
    changes
}

#[cfg(test)]
mod tests {
    use std::{
        fs,
        path::{Path, PathBuf},
        process::Command,
    };

    use super::{
        ProjectError, ProjectService, parse_git_status, validate_name, validate_relative_path,
    };
    use uuid::Uuid;

    struct TempDir(PathBuf);

    impl TempDir {
        fn new() -> Self {
            let path =
                std::env::temp_dir().join(format!("devrelay-project-test-{}", Uuid::new_v4()));
            fs::create_dir_all(&path).expect("create test directory");
            Self(path)
        }
    }

    impl Drop for TempDir {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    fn service(temp: &TempDir) -> ProjectService {
        ProjectService::new(temp.0.join("state").join("projects.json")).expect("create service")
    }

    fn project(temp: &TempDir, service: &ProjectService) -> String {
        let root = temp.0.join("repo");
        fs::create_dir_all(&root).expect("create project");
        service
            .open_project(&root.to_string_lossy())
            .expect("register project")
            .project
            .id
    }

    #[test]
    fn rejects_path_traversal_absolute_and_unc_paths() {
        for path in ["../outside.txt", "C:\\outside.txt", "\\\\server\\share\\x"] {
            assert!(validate_relative_path(path, false).is_err(), "{path}");
        }
    }

    #[test]
    fn keeps_directory_pages_bounded_and_resumable() {
        let temp = TempDir::new();
        let service = service(&temp);
        let project_id = project(&temp, &service);
        for index in 0..510 {
            fs::write(temp.0.join("repo").join(format!("file-{index:03}.txt")), "")
                .expect("create test file");
        }

        let first = service
            .list_directory(&project_id, "", None)
            .expect("list first page");
        assert_eq!(first.entries.len(), 500);
        let cursor = first.next_cursor.expect("next page cursor");
        let second = service
            .list_directory(&project_id, "", Some(&cursor))
            .expect("list second page");
        assert_eq!(second.entries.len(), 10);
        assert!(second.next_cursor.is_none());
    }

    #[test]
    fn rejects_windows_reserved_and_invalid_names() {
        for name in ["CON", "trailing.", "has:name", "bad/name"] {
            assert!(validate_name(name).is_err(), "{name}");
        }
    }

    #[test]
    fn rejects_symlink_escape_when_platform_allows_symlink_creation() {
        let temp = TempDir::new();
        let service = service(&temp);
        let project_id = project(&temp, &service);
        let outside = temp.0.join("outside.txt");
        fs::write(&outside, "outside").expect("write outside file");
        let link = temp.0.join("repo").join("outside-link.txt");
        if create_file_symlink(&outside, &link).is_err() {
            return;
        }
        let error = service
            .read_file(&project_id, "outside-link.txt")
            .expect_err("symlink must be rejected");
        assert!(matches!(error, ProjectError::Invalid(_)));
    }

    #[test]
    fn refuses_to_follow_symlinked_directories() {
        let temp = TempDir::new();
        let service = service(&temp);
        let project_id = project(&temp, &service);
        let outside = temp.0.join("outside-directory");
        fs::create_dir(&outside).expect("create outside directory");
        fs::write(outside.join("secret.txt"), "outside").expect("write outside file");
        let link = temp.0.join("repo").join("linked-directory");
        if create_directory_symlink(&outside, &link).is_err() {
            return;
        }

        assert!(
            service
                .list_directory(&project_id, "linked-directory", None)
                .is_err()
        );
        assert!(
            service
                .read_file(&project_id, "linked-directory/secret.txt")
                .is_err()
        );
    }

    #[test]
    fn detects_external_edits_and_refuses_to_overwrite_them() {
        let temp = TempDir::new();
        let service = service(&temp);
        let project_id = project(&temp, &service);
        let file_path = temp.0.join("repo").join("README.md");
        fs::write(&file_path, "original").expect("create file");
        let opened = service
            .read_file(&project_id, "README.md")
            .expect("read file");
        fs::write(&file_path, "external change").expect("external edit");

        let error = service
            .save_file(
                &project_id,
                "README.md",
                "editor change",
                &opened.hash,
                "lf",
                false,
            )
            .expect_err("stale editor version must conflict");
        assert!(matches!(error, ProjectError::FileConflict));
        assert_eq!(
            fs::read_to_string(file_path).expect("read file"),
            "external change"
        );
    }

    #[test]
    fn directory_delete_is_non_recursive() {
        let temp = TempDir::new();
        let service = service(&temp);
        let project_id = project(&temp, &service);
        let directory = temp.0.join("repo").join("not-empty");
        fs::create_dir(&directory).expect("create directory");
        fs::write(directory.join("child.txt"), "keep").expect("create child");

        let error = service
            .delete_path(&project_id, "not-empty")
            .expect_err("non-empty directory deletion must fail");
        assert!(matches!(error, ProjectError::Io(_)));
        assert!(directory.join("child.txt").exists());
    }

    #[test]
    fn preserves_line_endings_and_utf8_bom_on_save() {
        let temp = TempDir::new();
        let service = service(&temp);
        let project_id = project(&temp, &service);
        let path = temp.0.join("repo").join("bom.txt");
        fs::write(&path, b"\xEF\xBB\xBFone\r\ntwo\r\n").expect("write BOM file");
        let opened = service
            .read_file(&project_id, "bom.txt")
            .expect("read file");
        assert!(opened.bom);
        assert_eq!(opened.line_ending, "crlf");
        let saved = service
            .save_file(
                &project_id,
                "bom.txt",
                "changed\n",
                &opened.hash,
                "crlf",
                true,
            )
            .expect("save file");
        assert_eq!(saved.content, "changed\n");
        assert_eq!(
            fs::read(path).expect("read saved file"),
            b"\xEF\xBB\xBFchanged\r\n"
        );
    }

    #[test]
    fn parses_git_porcelain_status_without_fake_diff_data() {
        let changes = parse_git_status(" M README.md\0?? new.py\0D  gone.txt\0");
        assert_eq!(changes.len(), 3);
        assert_eq!(changes[0].status, " M");
        assert_eq!(changes[1].status, "??");
    }

    #[test]
    fn parses_git_rename_records_without_treating_the_source_as_a_change() {
        let changes = parse_git_status("R  renamed.py\0old.py\0?? new.py\0");
        assert_eq!(changes.len(), 2);
        assert_eq!(changes[0].path, "renamed.py");
        assert_eq!(changes[0].status, "R ");
        assert_eq!(changes[1].path, "new.py");
    }

    #[test]
    fn rejects_binary_and_oversized_files() {
        let temp = TempDir::new();
        let service = service(&temp);
        let project_id = project(&temp, &service);
        let root = temp.0.join("repo");
        fs::write(root.join("binary.dat"), [0, 1, 2]).expect("write binary file");
        fs::write(root.join("large.txt"), vec![b'x'; 1_048_577]).expect("write large file");

        assert!(matches!(
            service.read_file(&project_id, "binary.dat"),
            Err(ProjectError::NotText)
        ));
        assert!(matches!(
            service.read_file(&project_id, "large.txt"),
            Err(ProjectError::FileTooLarge)
        ));
    }

    #[test]
    fn persists_recent_projects_across_service_recreation() {
        let temp = TempDir::new();
        let project_path = temp.0.join("persistent");
        fs::create_dir(&project_path).expect("create project");
        let registry_path = temp.0.join("state").join("projects.json");
        let project_id = ProjectService::new(registry_path.clone())
            .expect("create service")
            .open_project(&project_path.to_string_lossy())
            .expect("register project")
            .project
            .id;

        let reopened = ProjectService::new(registry_path).expect("reopen service");
        let projects = reopened.list_projects().expect("load recent projects");
        assert_eq!(projects.len(), 1);
        assert_eq!(projects[0].project.id, project_id);
        assert!(projects[0].available);
    }

    #[test]
    fn persists_configurable_ignored_directories_and_always_protects_git_metadata() {
        let temp = TempDir::new();
        let registry_path = temp.0.join("state").join("projects.json");
        let service = ProjectService::new(registry_path.clone()).expect("create service");
        let configured = service
            .set_ignored_directories(vec!["vendor".to_owned(), "VENDOR".to_owned()])
            .expect("set ignored directories");
        assert_eq!(configured, [".git", "vendor"]);
        assert!(
            service
                .set_ignored_directories(vec!["../outside".to_owned()])
                .is_err()
        );

        let reopened = ProjectService::new(registry_path).expect("reopen service");
        assert_eq!(
            reopened
                .ignored_directories()
                .expect("load ignored directories"),
            [".git", "vendor"]
        );
    }

    #[test]
    fn applies_configurable_ignored_directories_to_tree_and_search() {
        let temp = TempDir::new();
        let service = service(&temp);
        let project_id = project(&temp, &service);
        let root = temp.0.join("repo");
        fs::create_dir(root.join("vendor")).expect("create ignored folder");
        fs::create_dir(root.join("source")).expect("create visible folder");
        fs::write(root.join("vendor").join("match.py"), "").expect("create ignored file");
        fs::write(root.join("source").join("match.py"), "").expect("create visible file");
        service
            .set_ignored_directories(vec!["vendor".to_owned()])
            .expect("configure ignored folders");

        let page = service
            .list_directory(&project_id, "", None)
            .expect("list project root");
        assert!(!page.entries.iter().any(|entry| entry.name == "vendor"));
        let results = service
            .search_files(&project_id, "match.py")
            .expect("search visible files");
        assert_eq!(results.paths, ["source/match.py"]);
    }

    #[test]
    fn creates_renames_and_deletes_only_root_scoped_files() {
        let temp = TempDir::new();
        let service = service(&temp);
        let project_id = project(&temp, &service);

        service
            .create_file(&project_id, "src/main.py")
            .expect_err("missing parent directory must fail");
        service
            .create_directory(&project_id, "src")
            .expect("create folder");
        service
            .create_file(&project_id, "src/main.py")
            .expect("create file");
        assert_eq!(
            service
                .rename_path(&project_id, "src/main.py", "app.py")
                .expect("rename file"),
            "src/app.py"
        );
        service
            .delete_path(&project_id, "src/app.py")
            .expect("delete file");
        assert!(!temp.0.join("repo").join("src").join("app.py").exists());
        assert!(service.delete_path(&project_id, ".git").is_err());
        assert!(service.delete_path(&project_id, "").is_err());
    }

    #[test]
    fn reads_real_git_status_and_tracked_and_untracked_diffs() {
        let temp = TempDir::new();
        let repository = temp.0.join("repository");
        fs::create_dir(&repository).expect("create repository");
        run_git_test(&repository, &["init", "--quiet"]);
        fs::write(repository.join("README.md"), "before\n").expect("write tracked file");
        run_git_test(&repository, &["add", "README.md"]);
        run_git_test(
            &repository,
            &[
                "-c",
                "user.name=DevRelay Test",
                "-c",
                "user.email=devrelay-test@example.invalid",
                "commit",
                "--quiet",
                "-m",
                "initial",
            ],
        );
        let service = ProjectService::new(temp.0.join("state").join("projects.json"))
            .expect("create service");
        let project_id = service
            .open_project(&repository.to_string_lossy())
            .expect("register repository")
            .project
            .id;
        let opened = service
            .read_file(&project_id, "README.md")
            .expect("read tracked file");
        service
            .save_file(
                &project_id,
                "README.md",
                "after\n",
                &opened.hash,
                "lf",
                false,
            )
            .expect("save tracked file");
        service
            .create_file(&project_id, "new.py")
            .expect("create untracked file");
        let new_file = service
            .read_file(&project_id, "new.py")
            .expect("read new file");
        service
            .save_file(
                &project_id,
                "new.py",
                "print('new')\n",
                &new_file.hash,
                "lf",
                false,
            )
            .expect("save new file");

        let snapshot = service.git_snapshot(&project_id).expect("read Git status");
        assert!(snapshot.is_git_repository);
        assert!(
            snapshot
                .changes
                .iter()
                .any(|change| change.path == "README.md")
        );
        assert!(
            snapshot
                .changes
                .iter()
                .any(|change| change.path == "new.py")
        );
        assert!(
            service
                .git_diff(&project_id, "README.md")
                .expect("tracked diff")
                .contains("+after")
        );
        assert!(
            service
                .git_diff(&project_id, "new.py")
                .expect("untracked diff")
                .contains("+print")
        );
    }

    fn run_git_test(root: &Path, args: &[&str]) {
        let status = Command::new("git")
            .current_dir(root)
            .args(args)
            .env("GIT_CONFIG_NOSYSTEM", "1")
            .env(
                "GIT_CONFIG_GLOBAL",
                if cfg!(windows) { "NUL" } else { "/dev/null" },
            )
            .env("GIT_TERMINAL_PROMPT", "0")
            .status()
            .expect("start Git test command");
        assert!(status.success(), "Git test command failed: {args:?}");
    }

    #[cfg(unix)]
    fn create_file_symlink(target: &Path, link: &Path) -> std::io::Result<()> {
        std::os::unix::fs::symlink(target, link)
    }

    #[cfg(windows)]
    fn create_file_symlink(target: &Path, link: &Path) -> std::io::Result<()> {
        std::os::windows::fs::symlink_file(target, link)
    }

    #[cfg(unix)]
    fn create_directory_symlink(target: &Path, link: &Path) -> std::io::Result<()> {
        std::os::unix::fs::symlink(target, link)
    }

    #[cfg(windows)]
    fn create_directory_symlink(target: &Path, link: &Path) -> std::io::Result<()> {
        std::os::windows::fs::symlink_dir(target, link)
    }
}
