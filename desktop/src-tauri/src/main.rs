//! A Tauri window around the FlipTrack web app served by uvicorn.
//! The page is treated as a plain website: it gets no Tauri commands (no capabilities).

use std::path::PathBuf;
use std::process::Command;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering::SeqCst};
use std::sync::Arc;
use std::time::Duration;

use soup::prelude::*;
use tauri::webview::{DownloadEvent, NewWindowResponse, PageLoadEvent};
use tauri::window::Color;
use tauri::{AppHandle, Manager, Url, WebviewUrl, WebviewWindow, WebviewWindowBuilder};
use webkit2gtk::{
    DeviceInfoPermissionRequest, PermissionRequestExt, PolicyDecisionExt, PolicyDecisionType,
    ResponsePolicyDecision, ResponsePolicyDecisionExt, SettingsExt, URIRequestExt,
    URIResponseExt, UserMediaPermissionRequest, UserMediaPermissionRequestExt, WebViewExt,
};

const DEFAULT_URL: &str = "http://127.0.0.1:8093/";
const TITLE: &str = "FlipTrack (preview)";
/// Argument the installed launcher uses to hand over the desktop's activation token.
const TOKEN_ARG: &str = "--activation-token=";
const PROBE_TIMEOUT: Duration = Duration::from_secs(40);

struct Ctx {
    home: Url,
    webview_dir: PathBuf,
    open_files: bool,
    probe: Option<String>,
    probed: AtomicBool,
    children: AtomicUsize,
    downloads_pending: AtomicUsize,
}

impl Ctx {
    fn own(&self, url: &Url) -> bool {
        url.origin() == self.home.origin()
    }

    fn xdg_open(&self, target: String) {
        if !self.open_files {
            return;
        }
        std::thread::spawn(move || {
            if let Err(e) = Command::new("xdg-open").arg(&target).status() {
                eprintln!("xdg-open failed: {e}");
            }
        });
    }

    fn external(&self, url: &Url) {
        if matches!(url.scheme(), "http" | "https" | "mailto" | "tel") {
            println!("EXTERNAL {url}");
            self.xdg_open(url.to_string());
        }
    }
}

fn env_path(name: &str) -> Option<PathBuf> {
    std::env::var_os(name).filter(|v| !v.is_empty()).map(PathBuf::from)
}

fn webview_dir() -> PathBuf {
    env_path("FLIPTRACK_WEBVIEW_DIR").unwrap_or_else(|| {
        env_path("XDG_DATA_HOME")
            .unwrap_or_else(|| env_path("HOME").expect("HOME is not set").join(".local/share"))
            .join("fliptrack-desktop/webview")
    })
}

/// Camera, popup and file-response handling that Tauri does not expose.
fn setup_webkit(window: &WebviewWindow, ctx: Arc<Ctx>, shown: Arc<AtomicBool>) -> tauri::Result<()> {
    let app = window.app_handle().clone();
    let label = window.label().to_string();
    window.with_webview(move |platform| {
        let view = platform.inner();
        if let Some(settings) = WebViewExt::settings(&view) {
            settings.set_enable_media_stream(true);
            // The probe clicks links from script, which is not a user gesture.
            settings.set_javascript_can_open_windows_automatically(ctx.probe.is_some());
        }

        let c = ctx.clone();
        view.connect_permission_request(move |view, request| {
            let own = view
                .uri()
                .and_then(|u| Url::parse(&u).ok())
                .is_some_and(|u| c.own(&u));
            // Camera only (no microphone, no screen capture).
            let camera = request
                .downcast_ref::<UserMediaPermissionRequest>()
                .is_some_and(|m| m.is_for_video_device() && !m.is_for_audio_device());
            if own && (camera || request.is::<DeviceInfoPermissionRequest>()) {
                request.allow();
            } else {
                request.deny();
            }
            true
        });

        view.connect_decide_policy(move |_view, decision, kind| {
            if kind != PolicyDecisionType::Response {
                return false;
            }
            let Some(decision) = decision.downcast_ref::<ResponsePolicyDecision>() else {
                return false;
            };
            if !decision.is_main_frame_main_resource() {
                return false;
            }
            let (Some(response), Some(uri)) = (
                decision.response(),
                decision.request().and_then(|r| r.uri()),
            ) else {
                return false;
            };
            let attachment = response
                .http_headers()
                .and_then(|h| h.one("Content-Disposition"))
                .is_some_and(|v| v.to_ascii_lowercase().starts_with("attachment"));
            let page = response.mime_type().is_some_and(|m| {
                matches!(m.as_str(), "text/html" | "text/plain" | "application/xhtml+xml")
            });
            let ok = (200..300).contains(&response.status_code());
            if !(attachment || (ok && !page)) {
                return false;
            }
            match app.get_webview_window(&label) {
                // A hidden popup that turned out to be a file: fetch it from the
                // main window (same session) and throw the popup away.
                Some(popup) if !shown.load(SeqCst) => {
                    decision.ignore();
                    if let Some(main) = app.get_webview_window("main") {
                        let uri = uri.to_string();
                        let _ = main.with_webview(move |m| {
                            m.inner().download_uri(&uri);
                        });
                    }
                    let _ = popup.destroy();
                }
                _ => decision.download(),
            }
            true
        });
    })
}

fn open_window(app: &AppHandle, ctx: &Arc<Ctx>, label: &str, url: Url) -> tauri::Result<()> {
    let is_main = label == "main";
    let shown = Arc::new(AtomicBool::new(is_main));

    let (c_nav, c_new, c_load) = (ctx.clone(), ctx.clone(), ctx.clone());
    let (app_new, shown_load) = (app.clone(), shown.clone());

    let mut builder = WebviewWindowBuilder::new(app, label, WebviewUrl::External(url))
        .title(TITLE)
        .inner_size(1280.0, 800.0)
        .min_inner_size(900.0, 640.0)
        .background_color(Color(13, 17, 23, 255))
        .data_directory(ctx.webview_dir.clone())
        .visible(is_main)
        .on_navigation(move |url| {
            if matches!(url.scheme(), "blob" | "data" | "about") || c_nav.own(url) {
                return true;
            }
            c_nav.external(url);
            false
        })
        .on_new_window(move |url, _features| {
            if c_new.own(&url) {
                let (app, ctx) = (app_new.clone(), c_new.clone());
                std::thread::spawn(move || {
                    let label = format!("child-{}", ctx.children.fetch_add(1, SeqCst));
                    if let Err(e) = open_window(&app, &ctx, &label, url) {
                        eprintln!("could not open window: {e}");
                    }
                });
            } else {
                c_new.external(&url);
            }
            NewWindowResponse::Deny
        })
        .on_page_load(move |window, payload| {
            if payload.event() != PageLoadEvent::Finished {
                return;
            }
            if !is_main {
                // A popup destroyed above also "finishes"; show() then just fails.
                if window.show().is_ok() && !shown_load.swap(true, SeqCst) {
                    println!("WINDOW {}", payload.url());
                }
            } else if c_load.own(payload.url()) && !c_load.probed.swap(true, SeqCst) {
                if let Some(script) = &c_load.probe {
                    if let Err(e) = window.eval(script.as_str()) {
                        eprintln!("probe eval failed: {e}");
                    }
                }
            }
        });

    // The download signal belongs to the shared web context, so one handler on
    // the main window covers every window.
    if is_main {
        let (c_down, c_title) = (ctx.clone(), ctx.clone());
        let target: std::sync::Mutex<std::collections::HashMap<String, PathBuf>> = Default::default();
        builder = builder
            .on_download(move |_webview, event| {
                match event {
                    // wry has already chosen a free name in ~/Downloads ("name (1).ext").
                    DownloadEvent::Requested { url, destination } => {
                        c_down.downloads_pending.fetch_add(1, SeqCst);
                        target.lock().unwrap().insert(url.to_string(), destination.clone());
                    }
                    DownloadEvent::Finished { url, path, success } => {
                        let asked = target.lock().unwrap().remove(url.as_str());
                        let path = path.or(asked).unwrap_or_default();
                        println!("DOWNLOAD {} {}", path.display(), if success { "ok" } else { "fail" });
                        if success {
                            c_down.xdg_open(path.to_string_lossy().into_owned());
                        }
                        c_down.downloads_pending.fetch_sub(1, SeqCst);
                    }
                    _ => {}
                }
                true
            })
            .on_document_title_changed(move |window, title| {
                let Some(report) = title.strip_prefix("PROBE:") else {
                    return;
                };
                if c_title.probe.is_none() {
                    return;
                }
                println!("PROBE {report}");
                let (app, ctx) = (window.app_handle().clone(), c_title.clone());
                std::thread::spawn(move || {
                    // Give popups and downloads time to finish.
                    std::thread::sleep(Duration::from_secs(3));
                    for _ in 0..50 {
                        if ctx.downloads_pending.load(SeqCst) == 0 {
                            break;
                        }
                        std::thread::sleep(Duration::from_millis(200));
                    }
                    app.exit(0);
                });
            });
    }

    let window = builder.build()?;
    setup_webkit(&window, ctx.clone(), shown)
}

/// Bring the running window forward when the app is opened again.
fn focus_main(app: &AppHandle, args: Vec<String>) {
    let token = args
        .iter()
        .find_map(|a| a.strip_prefix(TOKEN_ARG))
        .filter(|t| !t.is_empty())
        .map(str::to_owned);
    let handle = app.clone();
    let queued = app.run_on_main_thread(move || {
        let Some(window) = handle.get_webview_window("main") else {
            return;
        };
        println!("FOCUS");
        let _ = window.unminimize();
        let _ = window.show();
        #[cfg(target_os = "linux")]
        if let (Some(token), Ok(gtk_window)) = (&token, window.gtk_window()) {
            use gtk::prelude::GtkWindowExt;
            // Wayland only lets a window take focus with a token from the launch.
            gtk_window.set_startup_id(token);
            gtk_window.present();
        }
        let _ = window.set_focus();
    });
    if let Err(e) = queued {
        eprintln!("could not focus the window: {e}");
    }
}

fn main() {
    let raw = std::env::var("FLIPTRACK_URL").ok().filter(|v| !v.is_empty());
    let home = Url::parse(raw.as_deref().unwrap_or(DEFAULT_URL)).expect("FLIPTRACK_URL is not a URL");
    let probe = env_path("FLIPTRACK_PROBE").map(|p| {
        std::fs::read_to_string(&p).unwrap_or_else(|e| panic!("cannot read {}: {e}", p.display()))
    });
    let ctx = Arc::new(Ctx {
        home,
        webview_dir: webview_dir(),
        open_files: std::env::var_os("FLIPTRACK_NO_OPEN").is_none(),
        probe,
        probed: AtomicBool::new(false),
        children: AtomicUsize::new(0),
        downloads_pending: AtomicUsize::new(0),
    });

    let mut builder = tauri::Builder::default();
    // Only the installed launcher asks for this, so trial and probe runs stay separate.
    if std::env::var_os("FLIPTRACK_SINGLE_INSTANCE").is_some() && ctx.probe.is_none() {
        builder = builder.plugin(tauri_plugin_single_instance::init(|app, args, _cwd| {
            focus_main(app, args)
        }));
    }

    builder
        .on_window_event(|window, event| {
            // Closing the main window quits, even with popups open.
            if window.label() == "main" && matches!(event, tauri::WindowEvent::Destroyed) {
                window.app_handle().exit(0);
            }
        })
        .setup(move |app| {
            if ctx.probe.is_some() {
                std::thread::spawn(|| {
                    std::thread::sleep(PROBE_TIMEOUT);
                    eprintln!("probe timed out");
                    std::process::exit(1);
                });
            }
            open_window(app.handle(), &ctx, "main", ctx.home.clone())?;
            Ok(())
        })
        .run(tauri::generate_context!())
        .expect("error while running FlipTrack");
}
