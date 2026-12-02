use std::net::IpAddr;
use std::time::Duration;

use reqwest::{Url, header::CONTENT_TYPE};
use serde::{Deserialize, Serialize};
use tauri::{AppHandle, Manager, State};
use tauri_plugin_dialog::DialogExt;

mod project_service;
use project_service::{
    DirectoryPage, FileContent, GitSnapshot, ProjectService, ProjectSummary, SearchResults,
};

#[derive(Debug, Deserialize)]
struct HealthPayload {
    status: String,
}

#[derive(Debug, Serialize)]
struct BackendHealth {
    connected: bool,
    detail: String,
}

fn validate_backend_url(base_url: &str) -> Result<Url, &'static str> {
    let url = Url::parse(base_url).map_err(|_| "后端地址格式无效")?;
    let is_loopback = match url.host_str() {
        Some("localhost") => true,
        Some(host) => host
            .trim_start_matches('[')
            .trim_end_matches(']')
            .parse::<IpAddr>()
            .map(|address| address.is_loopback())
            .unwrap_or(false),
        None => false,
    };

    if url.scheme() != "http"
        || !is_loopback
        || !url.username().is_empty()
        || url.password().is_some()
        || url.path() != "/"
        || url.query().is_some()
        || url.fragment().is_some()
    {
        return Err("P1 仅允许不含凭据的 HTTP loopback 后端地址");
    }

    Ok(url)
}

#[tauri::command]
async fn check_backend(base_url: String) -> Result<BackendHealth, String> {
    let base_url = validate_backend_url(&base_url).map_err(str::to_owned)?;
    let health_url = base_url
        .join("health")
        .map_err(|_| "无法构造本地健康检查地址".to_owned())?;
    let client = reqwest::Client::builder()
        .timeout(Duration::from_secs(3))
        .redirect(reqwest::redirect::Policy::none())
        .build()
        .map_err(|_| "无法初始化本地 HTTP 客户端".to_owned())?;
    let response = client
        .get(health_url)
        .send()
        .await
        .map_err(|_| "无法连接本地后端；请确认服务已启动".to_owned())?;

    if !response.status().is_success() {
        return Err(format!("本地后端健康检查返回 HTTP {}", response.status()));
    }

    if !response
        .headers()
        .get(CONTENT_TYPE)
        .and_then(|value| value.to_str().ok())
        .is_some_and(|value| value.starts_with("application/json"))
    {
        return Err("本地后端健康检查未返回 JSON".to_owned());
    }

    let health = response
        .json::<HealthPayload>()
        .await
        .map_err(|_| "本地后端健康检查响应格式无效".to_owned())?;
    if health.status != "ok" {
        return Err("本地后端未报告健康状态".to_owned());
    }

    Ok(BackendHealth {
        connected: true,
        detail: "本地后端 /health 返回 status=ok".to_owned(),
    })
}

#[tauri::command]
fn list_projects(projects: State<'_, ProjectService>) -> Result<Vec<ProjectSummary>, String> {
    projects.list_projects().map_err(|error| error.to_string())
}

#[tauri::command]
fn reopen_project(
    projects: State<'_, ProjectService>,
    project_id: String,
) -> Result<ProjectSummary, String> {
    projects
        .reopen_project(&project_id)
        .map_err(|error| error.to_string())
}

#[tauri::command]
async fn choose_project(
    app: AppHandle,
    projects: State<'_, ProjectService>,
) -> Result<Option<ProjectSummary>, String> {
    let selected = app
        .dialog()
        .file()
        .set_title("选择项目目录")
        .blocking_pick_folder();
    let Some(selected) = selected else {
        return Ok(None);
    };
    let path = selected
        .into_path()
        .map_err(|_| "无法读取系统目录选择结果".to_owned())?;
    projects
        .open_project(&path.to_string_lossy())
        .map(Some)
        .map_err(|error| error.to_string())
}

#[tauri::command]
async fn choose_project_parent_and_create(
    app: AppHandle,
    projects: State<'_, ProjectService>,
    name: String,
) -> Result<Option<ProjectSummary>, String> {
    let selected = app
        .dialog()
        .file()
        .set_title("选择新项目的父目录")
        .blocking_pick_folder();
    let Some(selected) = selected else {
        return Ok(None);
    };
    let path = selected
        .into_path()
        .map_err(|_| "无法读取系统目录选择结果".to_owned())?;
    projects
        .create_project(&path.to_string_lossy(), &name)
        .map(Some)
        .map_err(|error| error.to_string())
}

#[tauri::command]
fn set_project_favorite(
    projects: State<'_, ProjectService>,
    project_id: String,
    favorite: bool,
) -> Result<(), String> {
    projects
        .set_favorite(&project_id, favorite)
        .map_err(|error| error.to_string())
}

#[tauri::command]
fn get_project_ignored_directories(
    projects: State<'_, ProjectService>,
) -> Result<Vec<String>, String> {
    projects
        .ignored_directories()
        .map_err(|error| error.to_string())
}

#[tauri::command]
fn set_project_ignored_directories(
    projects: State<'_, ProjectService>,
    directories: Vec<String>,
) -> Result<Vec<String>, String> {
    projects
        .set_ignored_directories(directories)
        .map_err(|error| error.to_string())
}

#[tauri::command]
fn list_project_directory(
    projects: State<'_, ProjectService>,
    project_id: String,
    relative_path: String,
    cursor: Option<String>,
) -> Result<DirectoryPage, String> {
    projects
        .list_directory(&project_id, &relative_path, cursor.as_deref())
        .map_err(|error| error.to_string())
}

#[tauri::command]
fn search_project_files(
    projects: State<'_, ProjectService>,
    project_id: String,
    query: String,
) -> Result<SearchResults, String> {
    projects
        .search_files(&project_id, &query)
        .map_err(|error| error.to_string())
}

#[tauri::command]
fn read_project_file(
    projects: State<'_, ProjectService>,
    project_id: String,
    relative_path: String,
) -> Result<FileContent, String> {
    projects
        .read_file(&project_id, &relative_path)
        .map_err(|error| error.to_string())
}

#[tauri::command]
fn save_project_file(
    projects: State<'_, ProjectService>,
    project_id: String,
    relative_path: String,
    content: String,
    expected_hash: String,
    line_ending: String,
    bom: bool,
) -> Result<FileContent, String> {
    projects
        .save_file(
            &project_id,
            &relative_path,
            &content,
            &expected_hash,
            &line_ending,
            bom,
        )
        .map_err(|error| error.to_string())
}

#[tauri::command]
fn create_project_file(
    projects: State<'_, ProjectService>,
    project_id: String,
    relative_path: String,
) -> Result<(), String> {
    projects
        .create_file(&project_id, &relative_path)
        .map_err(|error| error.to_string())
}

#[tauri::command]
fn create_project_directory(
    projects: State<'_, ProjectService>,
    project_id: String,
    relative_path: String,
) -> Result<(), String> {
    projects
        .create_directory(&project_id, &relative_path)
        .map_err(|error| error.to_string())
}

#[tauri::command]
fn rename_project_path(
    projects: State<'_, ProjectService>,
    project_id: String,
    relative_path: String,
    new_name: String,
) -> Result<String, String> {
    projects
        .rename_path(&project_id, &relative_path, &new_name)
        .map_err(|error| error.to_string())
}

#[tauri::command]
fn delete_project_path(
    projects: State<'_, ProjectService>,
    project_id: String,
    relative_path: String,
) -> Result<(), String> {
    projects
        .delete_path(&project_id, &relative_path)
        .map_err(|error| error.to_string())
}

#[tauri::command]
fn get_project_git_snapshot(
    projects: State<'_, ProjectService>,
    project_id: String,
) -> Result<GitSnapshot, String> {
    projects
        .git_snapshot(&project_id)
        .map_err(|error| error.to_string())
}

#[tauri::command]
fn get_project_git_diff(
    projects: State<'_, ProjectService>,
    project_id: String,
    relative_path: String,
) -> Result<String, String> {
    projects
        .git_diff(&project_id, &relative_path)
        .map_err(|error| error.to_string())
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_clipboard_manager::init())
        .setup(|app| {
            let registry_path = app.path().app_data_dir()?.join("projects.json");
            let projects = ProjectService::new(registry_path)
                .map_err(|error| std::io::Error::other(error.to_string()))?;
            app.manage(projects);
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            check_backend,
            list_projects,
            reopen_project,
            choose_project,
            choose_project_parent_and_create,
            set_project_favorite,
            get_project_ignored_directories,
            set_project_ignored_directories,
            list_project_directory,
            search_project_files,
            read_project_file,
            save_project_file,
            create_project_file,
            create_project_directory,
            rename_project_path,
            delete_project_path,
            get_project_git_snapshot,
            get_project_git_diff
        ])
        .run(tauri::generate_context!())
        .expect("error while running tauri application");
}

#[cfg(test)]
mod tests {
    use std::{
        io::{Read, Write},
        net::TcpListener,
        thread,
        time::Duration,
    };

    use super::{check_backend, validate_backend_url};

    #[test]
    fn accepts_loopback_backend_urls() {
        assert!(validate_backend_url("http://127.0.0.1:8000").is_ok());
        assert!(validate_backend_url("http://localhost:8000/").is_ok());
        assert!(validate_backend_url("http://[::1]:8000").is_ok());
    }

    #[test]
    fn rejects_non_loopback_and_non_http_urls() {
        assert!(validate_backend_url("http://192.168.2.3:8000").is_err());
        assert!(validate_backend_url("https://127.0.0.1:8000").is_err());
    }

    #[test]
    fn rejects_credentials_and_non_root_paths() {
        assert!(validate_backend_url("http://user:secret@127.0.0.1:8000").is_err());
        assert!(validate_backend_url("http://127.0.0.1:8000/api").is_err());
    }

    #[tokio::test]
    async fn health_check_requests_the_local_health_endpoint() {
        let listener = TcpListener::bind("127.0.0.1:0").expect("bind local test server");
        let address = listener.local_addr().expect("read test server address");
        let server = thread::spawn(move || {
            let (mut stream, _) = listener.accept().expect("accept health request");
            stream
                .set_read_timeout(Some(Duration::from_secs(2)))
                .expect("set read timeout");
            let mut request = [0; 1024];
            let read = stream.read(&mut request).expect("read health request");
            let request = String::from_utf8_lossy(&request[..read]);
            assert!(request.starts_with("GET /health HTTP/1.1"));

            let body = r#"{"status":"ok"}"#;
            write!(
                stream,
                "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
                body.len(),
                body
            )
            .expect("write health response");
        });

        let result = check_backend(format!("http://{address}")).await;

        assert!(result.expect("healthy local backend").connected);
        server.join().expect("join local test server");
    }
}
