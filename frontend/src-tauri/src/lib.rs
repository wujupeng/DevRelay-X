use std::net::IpAddr;
use std::time::Duration;

use reqwest::{Url, header::CONTENT_TYPE};
use serde::{Deserialize, Serialize};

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

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .invoke_handler(tauri::generate_handler![check_backend])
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
