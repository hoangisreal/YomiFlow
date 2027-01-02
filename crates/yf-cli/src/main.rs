use clap::{Parser, Subcommand};
use serde_json::json;
use std::path::PathBuf;
use yf_app::App;

#[derive(Parser)]
#[command(name = "yomiflow", about = "YomiFlow Rust-first experiment (offline)")]
struct Cli {
    #[arg(long, global = true)]
    json: bool,
    #[arg(long, global = true)]
    dry_run: bool,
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
    Export {
        volume_id: i64,
        #[arg(short, long)]
        output: Option<PathBuf>,
    },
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
        Command::Translate { volume_id } => (
            "translate",
            app.and_then(|mut a| a.translate(volume_id, args.dry_run)),
        ),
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
    let partial=(failed>0).then(||json!({"type":"SegmentsFailed","message":format!("{failed} đoạn bị lỗi; chạy lại đúng lệnh này để thử lại")}));
    let code = match &result {
        Ok(_) if failed > 0 => 1,
        Ok(_) => 0,
        Err(yf_app::Error::BadInput) => 7,
        Err(yf_app::Error::Offline) => 2,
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
            Ok(data) => println!("{data:#}"),
            Err(e) => eprintln!("{e}"),
        };
    }
    std::process::exit(code)
}
