#[allow(dead_code)]
#[path = "../src/pff.rs"]
mod pff;

use pff::{
    add_files, change_version, create_new, export_file, mark_files_dead, optimize, parse,
    rename_file, ImportFile,
};
use std::env;
use std::path::Path;

fn opt_version(arg: &str) -> Option<&str> {
    if arg == "__NONE__" {
        None
    } else {
        Some(arg)
    }
}

fn run() -> Result<(), String> {
    let args: Vec<String> = env::args().collect();
    if args.len() < 3 {
        return Err("Usage: pff_cli <command> <args...>".to_string());
    }

    match args[1].as_str() {
        "create" => {
            if args.len() != 4 {
                return Err("create <path> <version>".to_string());
            }
            create_new(&args[2], &args[3])
        }
        "parse" => {
            let (files, stats) = parse(&args[2])?;
            println!("{}", serde_json::json!({ "files": files, "stats": stats }));
            Ok(())
        }
        "add" => {
            if args.len() < 5 {
                return Err("add <path> <resolution> <target_version|__NONE__> <files...>".to_string());
            }
            let resolution = &args[3];
            let tv = opt_version(&args[4]);
            let imports: Vec<ImportFile> = args[5..]
                .iter()
                .map(|p| {
                    let name = Path::new(p)
                        .file_name()
                        .map(|n| n.to_string_lossy().into_owned())
                        .unwrap_or_default();
                    ImportFile {
                        path: p.clone(),
                        name,
                    }
                })
                .collect();
            add_files(&args[2], &imports, resolution, tv)
        }
        "rename" => {
            if args.len() != 5 {
                return Err("rename <path> <metadata_pos> <new_name>".to_string());
            }
            let pos: u64 = args[3].parse().map_err(|e| format!("bad pos: {e}"))?;
            rename_file(&args[2], pos, &args[4])
        }
        "delete" => {
            if args.len() < 4 {
                return Err("delete <path> <pos...>".to_string());
            }
            let positions: Vec<u64> = args[3..]
                .iter()
                .map(|s| s.parse::<u64>().map_err(|e| format!("bad pos: {e}")))
                .collect::<Result<_, _>>()?;
            mark_files_dead(&args[2], &positions)
        }
        "export" => {
            if args.len() != 6 {
                return Err("export <path> <offset> <size> <dest>".to_string());
            }
            let offset: u64 = args[3].parse().map_err(|e| format!("bad offset: {e}"))?;
            let size: u64 = args[4].parse().map_err(|e| format!("bad size: {e}"))?;
            export_file(&args[2], offset, size, &args[5])
        }
        "optimize" => {
            if args.len() != 4 {
                return Err("optimize <path> <target_version|__NONE__>".to_string());
            }
            optimize(&args[2], opt_version(&args[3]))
        }
        "change-version" => {
            if args.len() != 4 {
                return Err("change-version <path> <version>".to_string());
            }
            change_version(&args[2], &args[3])
        }
        other => Err(format!("Unknown command: {other}")),
    }
}

fn main() {
    if let Err(err) = run() {
        eprintln!("{err}");
        std::process::exit(1);
    }
}