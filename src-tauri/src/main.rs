// 隐藏 Windows 控制台窗口（release 打包后启动不再弹黑框）；debug 保留便于看日志。
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

// Tauri shell：spawn Python 侧车，把地址和 token 交给前端，退出时收掉子进程。
//
// ⚠️ 待 Windows 真机：这份代码最初是在没有 Rust 工具链的 Linux 机器上写的。
// macOS arm64 上已 cargo check 并真机跑过（2026-12-21）：spawn 命令、读 stdout
// 三行、正常退出收子进程都正常，见 docs/sidecar-api.md「Tauri」一节。
// 应用被强杀/崩溃时侧车靠父进程看门狗自退（issue #54）：stdin 管道 EOF +
// 父 PID 轮询，见 sidecar_command 里的环境标记。Linux 已真进程回归，
// Windows/macOS 异常退出路径待真机复验。
//
// 侧车怎么找，按优先级：
//   1. GG_AGENT_SIDECAR_EXE：显式指定的侧车可执行文件（调试/真机覆盖）
//   2. 主程序同目录的 gg-agent-sidecar[.exe]：Tauri externalBin
//      安装后就落在这里（issue #91，scripts/build_sidecar.py 产出），
//      干净机器无 Python 也能冷启动
//   3. GG_AGENT_PYTHON 或 PATH 里的 python，跑 -m gg_agent.server；
//      仓库开发时再给 GG_AGENT_SRC=<repo>/src，我们会拼进 PYTHONPATH
// 工作区（issue #60）：GG_AGENT_WORKSPACE 环境变量优先；没给就读本机
// 配置里上次打开的（与 Python 侧 gg_agent.workspaces 同一份文件、同
// 口径），经 GG_AGENT_WORKSPACE 交给侧车；配置也没有就用 Python 侧
// 默认（~/GG-Agent）。切换成功后侧车回写配置，下次启动自动恢复。

use std::io::{BufRead, BufReader};
use std::process::{Child, Command, Stdio};
use std::sync::mpsc;
use std::sync::Mutex;
use std::time::Duration;

use tauri::Manager;

#[derive(Clone, serde::Serialize)]
struct SidecarInfo {
    base_url: String,
    token: String,
}

struct SidecarState {
    info: Result<SidecarInfo, String>,
    child: Mutex<Option<Child>>,
}


/// 本机工作区配置文件位置。必须与 Python 侧
/// gg_agent.workspaces.default_config_path 镜像一致，改一处改两处：
/// GG_AGENT_CONFIG 直接给文件路径；Windows %APPDATA%\gg-agent\；
/// macOS ~/Library/Application Support/gg-agent/；
/// Linux $XDG_CONFIG_HOME/gg-agent/（没设就 ~/.config/gg-agent/）。
fn workspace_config_path() -> Option<std::path::PathBuf> {
    if let Ok(p) = std::env::var("GG_AGENT_CONFIG") {
        if !p.trim().is_empty() {
            return Some(std::path::PathBuf::from(p.trim()));
        }
    }
    let base = if cfg!(windows) {
        match std::env::var("APPDATA") {
            Ok(v) if !v.trim().is_empty() => std::path::PathBuf::from(v),
            _ => std::path::PathBuf::from(std::env::var("USERPROFILE").ok()?)
                .join("AppData")
                .join("Roaming"),
        }
    } else if cfg!(target_os = "macos") {
        std::path::PathBuf::from(std::env::var("HOME").ok()?)
            .join("Library")
            .join("Application Support")
    } else {
        match std::env::var("XDG_CONFIG_HOME") {
            Ok(v) if !v.trim().is_empty() => std::path::PathBuf::from(v),
            _ => std::path::PathBuf::from(std::env::var("HOME").ok()?).join(".config"),
        }
    };
    Some(base.join("gg-agent").join("workspaces.json"))
}

/// 读配置里上次打开的工作区（last，退而 recent[0].path）。
/// 文件不存在/坏了/目录已没了都返回 None 让侧车走默认——壳不替
/// 用户猜，恢复失败的说明由侧车启动日志和 /api/workspaces 给。
fn last_workspace() -> Option<String> {
    let text = std::fs::read_to_string(workspace_config_path()?).ok()?;
    let data: serde_json::Value = serde_json::from_str(&text).ok()?;
    let candidate = data
        .get("last")
        .and_then(|v| v.as_str())
        .map(str::to_string)
        .or_else(|| {
            data.get("recent")?
                .get(0)?
                .get("path")?
                .as_str()
                .map(str::to_string)
        })?;
    if std::path::Path::new(&candidate).is_dir() {
        Some(candidate)
    } else {
        None
    }
}

/// externalBin 侧车位置：与主程序同目录。开发时 cargo run 的 target
/// 目录里没有这个文件，自然落到下面的 python 分支，不影响 dev 流程。
fn bundled_sidecar() -> Option<std::path::PathBuf> {
    let exe = std::env::current_exe().ok()?;
    let name = if cfg!(windows) {
        "gg-agent-sidecar.exe"
    } else {
        "gg-agent-sidecar"
    };
    let candidate = exe.parent()?.join(name);
    candidate.is_file().then_some(candidate)
}

fn sidecar_command() -> Command {
    // 打包后的侧车：externalBin 把 gg-agent-sidecar.exe 放在主程序同目录
    //（干净机器无 PATH python，必须先找随包侧车；#91/#97）。
    let bundled = std::env::current_exe()
        .ok()
        .and_then(|p| p.parent().map(|d| d.join("gg-agent-sidecar.exe")))
        .filter(|p| p.exists());
    let mut cmd = if let Ok(exe) = std::env::var("GG_AGENT_SIDECAR_EXE") {
        Command::new(exe)
    } else if let Some(exe) = bundled {
        Command::new(exe)
    } else {
        let python = std::env::var("GG_AGENT_PYTHON").unwrap_or_else(|_| "python".into());
        let mut c = Command::new(python);
        c.args(["-m", "gg_agent.server"]);
        // 开发模式默认用 src-tauri 的兄弟目录 src（真机第一跑实测：不设
        // GG_AGENT_SRC 时 python -m gg_agent.server 找不到模块，侧车秒退）；
        // 打包后走 GG_AGENT_SIDECAR_EXE，这条分支用不到。
        let src = std::env::var("GG_AGENT_SRC").unwrap_or_else(|_| {
            std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
                .parent()
                .expect("src-tauri 必有父目录")
                .join("src")
                .to_string_lossy()
                .into_owned()
        });
        let sep = if cfg!(windows) { ";" } else { ":" };
        let path = match std::env::var("PYTHONPATH") {
            Ok(old) if !old.is_empty() => format!("{src}{sep}{old}"),
            _ => src,
        };
        c.env("PYTHONPATH", path);
        c
    };
    // token 只经这根父子管道传，不进命令行（进程列表看得见）、不落盘。
    // 环境变量已给工作区就不覆盖；没给才用配置里上次打开的。
    if std::env::var_os("GG_AGENT_WORKSPACE").is_none() {
        if let Some(ws) = last_workspace() {
            cmd.env("GG_AGENT_WORKSPACE", ws);
        } else if let Ok(exe) = std::env::current_exe() {
            // 默认工作区随应用装：主程序同目录下的 workspace/。应用装在哪个
            // 盘，下载/解压/游戏库就落哪个盘，不默认塞 C 盘用户目录（Sato：
            // 用户想改位置可在设置里换，路径壳这边自动创建）。
            let ws = exe.parent().unwrap_or(&exe).join("workspace");
            let _ = std::fs::create_dir_all(&ws);
            cmd.env("GG_AGENT_WORKSPACE", ws);
        }
    }
    cmd.env("GG_AGENT_EMIT_TOKEN", "1")
        .env("PYTHONIOENCODING", "utf-8")
        // 父进程看门狗（issue #54）：告诉侧车壳的 PID，并让它盯 stdin
        // 管道 EOF。壳无论怎么死（崩溃/强杀），操作系统都会关掉 stdin
        // 写端，侧车读到 EOF 自行退出；PID 轮询是第二道。手动启动的
        // 独立服务不带这两个标记，不受影响。
        .env("GG_AGENT_PARENT_PID", std::process::id().to_string())
        .env("GG_AGENT_WATCH_STDIN", "1")
        .env_remove("GG_AGENT_WATCH_PARENT") // 已显式给 PID，不让环境里的旧标记掺和
        .env_remove("GG_AGENT_PARENT_POLL_SECONDS") // 用侧车默认 1 秒轮询
        .env_remove("GG_AGENT_TOKEN") // 每次启动现生成，不复用环境里的
        .env_remove("GG_AGENT_PORT") // 随机端口，避免和开发侧车撞
        // stdin 必须是管道且写端要一直握在 Child 里（存在 SidecarState，
        // 退出收子进程时才放）：提前 drop 写端等于立刻给侧车发 EOF。
        .stdin(Stdio::piped())
        .stdout(Stdio::piped());
    // 侧车 stderr 落临时日志，不再随 windows_subsystem=windows 一起被丢弃；
    // 启动失败时用户和排查都能看到真实原因（而不是白屏）。
    if let Ok(log) = std::fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(std::env::temp_dir().join("gg-agent-sidecar.log"))
    {
        cmd.stderr(Stdio::from(log));
    }
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x0800_0000); // CREATE_NO_WINDOW：别弹黑框
    }
    cmd
}

fn spawn_sidecar() -> (Result<SidecarInfo, String>, Option<Child>) {
    let mut child = match sidecar_command().spawn() {
        Ok(c) => c,
        Err(e) => {
            return (
                Err(format!(
                    "侧车 spawn 失败：{e}（安装包里应有同目录 gg-agent-sidecar；开发模式查 python/PATH）"
                )),
                None,
            )
        }
    };
    let Some(stdout) = child.stdout.take() else {
        return (Err("侧车 stdout 管道没拿到".into()), Some(child));
    };
    // 读启动三行要有超时：侧车卡住不能把 GUI 启动也卡死。
    let (tx, rx) = mpsc::channel::<String>();
    std::thread::spawn(move || {
        for line in BufReader::new(stdout).lines() {
            match line {
                Ok(l) => {
                    if tx.send(l).is_err() {
                        break;
                    }
                }
                Err(_) => break,
            }
        }
    });
    let (mut port, mut token) = (None::<String>, None::<String>);
    let deadline = std::time::Instant::now() + Duration::from_secs(15);
    while (port.is_none() || token.is_none()) && std::time::Instant::now() < deadline {
        let Ok(line) = rx.recv_timeout(Duration::from_millis(500)) else {
            if matches!(child.try_wait(), Ok(Some(_))) {
                return (Err("侧车启动后立刻退出了，看 stderr".into()), Some(child));
            }
            continue;
        };
        if let Some(v) = line.strip_prefix("GG_AGENT_PORT=") {
            port = Some(v.trim().to_string());
        } else if let Some(v) = line.strip_prefix("GG_AGENT_TOKEN=") {
            token = Some(v.trim().to_string());
        }
    }
    match (port, token) {
        (Some(port), Some(token)) => (
            Ok(SidecarInfo {
                base_url: format!("http://127.0.0.1:{port}"),
                token,
            }),
            Some(child),
        ),
        _ => (Err("等侧车报端口/token 超时（15s）".into()), Some(child)),
    }
}

/// 前端启动时调一次。侧车没起来就把原因原样给 UI，不假装连上了。
#[tauri::command]
fn sidecar_info(state: tauri::State<'_, SidecarState>) -> Result<SidecarInfo, String> {
    state.info.clone()
}

fn main() {
    let app = tauri::Builder::default()
        .plugin(tauri_plugin_shell::init())
        .plugin(tauri_plugin_single_instance::init(|app, _argv, _cwd| {
            // 二次启动不并跑第二个实例（双实例各拉一个侧车会互相打架，
            // 2026-12-24 真机"无法连接本地服务"的诱因之一），聚焦已有窗口。
            if let Some(w) = app.get_webview_window("main") {
                let _ = w.unminimize();
                let _ = w.set_focus();
            }
        }))
        .setup(|app| {
            let (info, child) = spawn_sidecar();
            if let Err(e) = &info {
                eprintln!("gg-agent: {e}");
            }
            app.manage(SidecarState {
                info,
                child: Mutex::new(child),
            });
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![sidecar_info])
        .build(tauri::generate_context!())
        .expect("error while building tauri application");
    // 侧车回收：Exit / ExitRequested 两处都收（take 幂等，重复无害）。
    // Windows 实测（#40 关窗回收项）关窗（WM_CLOSE/SC_CLOSE）后壳进程
    // 可能不走 Exit，侧车看门狗等的是壳进程死亡，壳不死它就不退——
    // 最后一个窗口 Destroyed 时显式 exit(0) 兜底，三平台口径统一：
    // 关窗即退出并回收侧车。
    fn kill_sidecar(handle: &tauri::AppHandle) {
        if let Some(state) = handle.try_state::<SidecarState>() {
            if let Ok(mut child) = state.child.lock() {
                if let Some(mut c) = child.take() {
                    let _ = c.kill();
                    let _ = c.wait();
                }
            }
        }
    }
    app.run(|handle, event| match event {
        tauri::RunEvent::ExitRequested { .. } => kill_sidecar(handle),
        tauri::RunEvent::WindowEvent {
            event: tauri::WindowEvent::Destroyed,
            ..
        } => {
            // 主窗口已经没了还不退（Windows 观察到的形状）：主动退出，
            // Exit 路径再收一次侧车。手动建的窗口不受影响（只有 main）。
            if handle.get_webview_window("main").is_none() {
                kill_sidecar(handle);
                handle.exit(0);
            }
        }
        tauri::RunEvent::Exit => kill_sidecar(handle),
        _ => {}
    });
}
