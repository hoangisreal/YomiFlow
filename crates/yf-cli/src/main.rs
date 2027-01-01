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
enum Command {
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
    let code = match &result {
        Ok(_) => 0,
        Err(yf_app::Error::BadInput) => 7,
        Err(yf_app::Error::Offline) => 2,
        Err(_) => 1,
    };
    if args.json {
        let error = result
            .as_ref()
            .err()
            .map(|e| json!({"type":"Error","message":e.to_string()}));
        println!(
            "{}",
            json!({"event":"result","ok":code==0,"command":name,"data":result.ok(),"exit_code":code,"error":error})
        );
    } else {
        match result {
            Ok(data) => println!("{data:#}"),
            Err(e) => eprintln!("{e}"),
        };
    }
    std::process::exit(code)
}
