use clap::{Parser, Subcommand};
use serde_json::json;
use std::{
    path::PathBuf,
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
    },
};
use yf_app::{App, Mode, Policy, Refine};

#[derive(Parser)]
#[command(name = "yomiflow", about = "YomiFlow Rust-first experiment")]
struct Cli {
    #[arg(long, global = true)]
    json: bool,
    #[arg(long, global = true)]
    dry_run: bool,
    /// Explicit subscription route: agy:gemini-helium-low only. No fallback.
    #[arg(long)]
    model: Option<String>,
    /// USD cap across volume runs, from 0 to 1. Does not cap subscription quota.
    #[arg(long)]
    budget: Option<f64>,
    #[arg(long)]
    data_dir: PathBuf,
    #[command(subcommand)]
    command: Command,
}
#[derive(Subcommand)]
enum Reference {
    Add { path: PathBuf },
    Remove,
}
#[derive(Subcommand)]
enum Command {
    Qa {
        volume_id: i64,
    },
    Reference {
        volume_id: i64,
        #[command(subcommand)]
        action: Option<Reference>,
    },
    List {
        #[arg(long)]
        all: bool,
    },
    Backup {
        #[arg(short, long)]
        output: Option<PathBuf>,
    },
    Import {
        epub: PathBuf,
        #[arg(long)]
        series: String,
        #[arg(long,value_parser=clap::value_parser!(i64).range(1..=9999))]
        volume: Option<i64>,
    },
    Translate {
        volume_id: i64,
    },
    Refine {
        volume_id: i64,
        #[arg(long, default_value = "session")]
        mode: Mode,
        #[arg(long, default_value = "all")]
        policy: Policy,
        #[arg(long)]
        force: bool,
        #[arg(long,num_args=1..)]
        chapters: Vec<i64>,
    },
    Export {
        volume_id: i64,
        #[arg(short, long)]
        output: Option<PathBuf>,
    },
}

fn helium(
    mut app: App,
    id: i64,
    budget: f64,
    editor: Option<Refine>,
) -> Result<serde_json::Value, yf_app::Error> {
    let runtime = tokio::runtime::Builder::new_current_thread()
        .enable_io()
        .build()?;
    runtime.block_on(async move {
        #[cfg(unix)]
        let (mut interrupt, mut terminate) = {
            use tokio::signal::unix::{SignalKind, signal};
            (
                signal(SignalKind::interrupt())?,
                signal(SignalKind::terminate())?,
            )
        };
        #[cfg(windows)]
        let (mut interrupt, mut terminate) = (
            tokio::signal::windows::ctrl_c()?,
            tokio::signal::windows::ctrl_break()?,
        );
        let cancel = Arc::new(AtomicBool::new(false));
        let stop = cancel.clone();
        let mut task =
            tokio::task::spawn_blocking(move || app.run_helium(id, budget, cancel, editor));
        let result = tokio::select! {
            r=&mut task => r,
            _=async { tokio::select!{_ = interrupt.recv() => (), _ = terminate.recv() => ()} } => {
                stop.store(true,Ordering::Release);
                task.await
            }
        };
        result.map_err(|_| yf_app::Error::Invalid)?
    })
}

fn main() {
    let args = Cli::try_parse().unwrap_or_else(|err|{
        if !std::env::args_os().any(|a|a=="--json"){err.exit()}
        let code=err.exit_code();
        eprint!("{err}");
        let error=(code!=0).then(||json!({"type":"UsageError","message":"tham số không hợp lệ (xem stderr)"}));
        println!("{}",json!({"event":"result","ok":code==0,"command":null,"data":null,"exit_code":code,"error":error}));
        std::process::exit(code)
    });
    let app = App::open(&args.data_dir);
    let (name, result) = match args.command {
        Command::Qa { volume_id } => ("qa", app.and_then(|mut a| a.qa(volume_id, None))),
        Command::Reference { volume_id, action } => (
            "reference",
            app.and_then(|mut a| match action {
                Some(Reference::Add { path }) => a.add_reference(volume_id, &path),
                Some(Reference::Remove) => a.remove_reference(volume_id),
                None => a.reference(volume_id),
            }),
        ),
        Command::List { all } => ("list", app.and_then(|a| a.list(all))),
        Command::Backup { output } => ("backup", app.and_then(|a| a.backup(output.as_deref()))),
        Command::Import {
            epub,
            series,
            volume,
        } => (
            "import",
            app.and_then(|mut a| a.import(&epub, &series, volume)),
        ),
        Command::Translate { volume_id } | Command::Refine { volume_id, .. } => {
            let editor = match args.command {
                Command::Refine {
                    mode,
                    policy,
                    force,
                    chapters,
                    ..
                } => Some(Refine {
                    mode,
                    policy,
                    force,
                    chapters,
                }),
                _ => None,
            };
            (
                if editor.is_some() {
                    "refine"
                } else {
                    "translate"
                },
                app.and_then(
                    |mut a| match (args.dry_run, args.model.as_deref(), args.budget) {
                        (true, _, _) => match editor {
                            Some(opts) => a.refine_echo(volume_id, &opts),
                            None => a.translate(volume_id, true),
                        },
                        (false, Some("agy:gemini-helium-low"), Some(limit)) => {
                            helium(a, volume_id, limit, editor)
                        }
                        _ => Err(yf_app::Error::Offline),
                    },
                ),
            )
        }
        Command::Export { volume_id, output } => (
            "export",
            app.and_then(|a| a.export(volume_id, output.as_deref())),
        ),
    };
    let failed = result
        .as_ref()
        .ok()
        .and_then(|data| data.pointer("/stats/segments_failed"))
        .and_then(|n| n.as_u64())
        .unwrap_or(0);
    let partial = (failed > 0).then(|| {
        let message = if name == "refine" {
            format!("{failed} đề xuất bị từ chối; giữ nguyên bản nháp.")
        } else {
            format!("{failed} đoạn bị lỗi; chạy lại đúng lệnh này để thử lại")
        };
        json!({"type":"SegmentsFailed","message":message})
    });
    let code = match &result {
        Ok(_) if failed > 0 => 1,
        Ok(_) => 0,
        Err(yf_app::Error::BadInput) => 7,
        Err(yf_app::Error::Offline | yf_app::Error::UnknownChapter | yf_app::Error::DraftModel) => {
            2
        }
        Err(yf_app::Error::Budget) => 4,
        Err(yf_app::Error::Provider(yf_provider::Error::Quota)) => 5,
        Err(yf_app::Error::Provider(yf_provider::Error::Account)) => 6,
        Err(yf_app::Error::Provider(yf_provider::Error::Cancelled)) => 130,
        Err(_) => 1,
    };
    if args.json {
        let error = result
            .as_ref()
            .err()
            .map(|e| json!({"type":"Error","message":e.to_string()}))
            .or(partial);
        println!(
            "{}",
            json!({"event":"result","ok":code==0,"command":name,"data":result.ok(),"exit_code":code,"error":error})
        );
    } else {
        if let Some(error) = partial {
            eprintln!("{}", error["message"].as_str().unwrap_or_default());
        }
        match result {
            Ok(data) if name == "qa" => {
                if let Some(issues) = data.as_array() {
                    for issue in issues {
                        let location = issue["segment_id"]
                            .as_i64()
                            .map_or_else(|| "vol".to_owned(), |id| format!("seg {id}"));
                        println!(
                            "[{}] {} {}: {}",
                            issue["severity"].as_str().unwrap_or_default(),
                            location,
                            issue["code"].as_str().unwrap_or_default(),
                            issue["message"].as_str().unwrap_or_default()
                        );
                    }
                    println!("{} issues", issues.len());
                }
            }
            Ok(data) => println!("{data:#}"),
            Err(e) => eprintln!("{e}"),
        };
    }
    std::process::exit(code)
}
