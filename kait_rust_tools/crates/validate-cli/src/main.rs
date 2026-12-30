use std::fs;
use std::io::{self, Read};
use std::path::{Path, PathBuf};

use anyhow::{Context, Result, bail};
use serde::Deserialize;
use validate_core::{RunRequest, run_validate};
use validate_invariants::default_registry;

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct CliInput {
    target: String,
    #[serde(default)]
    include_previews: bool,
}

fn main() -> Result<()> {
    let args = std::env::args().skip(1).collect::<Vec<_>>();
    if args.iter().any(|arg| arg == "--help" || arg == "-h") {
        print_help();
        return Ok(());
    }

    let payload = sanitize_json_payload(read_payload(&args)?);
    let input: CliInput =
        serde_json::from_str(&payload).context("failed to parse validate input JSON")?;
    let cwd = std::env::current_dir().context("failed to resolve current working directory")?;

    let target_path = resolve_target_path(&cwd, &input.target);
    let repo_root = resolve_effective_repo_root(&cwd, &target_path);
    let request = RunRequest {
        target: target_path.to_string_lossy().to_string(),
        include_previews: input.include_previews,
        repo_root,
    };

    let registry = default_registry();
    let result = run_validate(request, &registry)?;
    println!("{}", serde_json::to_string_pretty(&result)?);
    Ok(())
}

fn read_payload(args: &[String]) -> Result<String> {
    match args {
        [] => {
            let mut stdin = String::new();
            io::stdin()
                .read_to_string(&mut stdin)
                .context("failed to read stdin")?;
            if stdin.trim().is_empty() {
                print_help();
                bail!("no input provided; pass JSON via stdin or use --input-file <path>")
            }
            Ok(stdin)
        }
        [flag, path] if flag == "--input-file" || flag == "-f" => {
            fs::read_to_string(path).with_context(|| format!("failed to read input file: {path}"))
        }
        [single] => fs::read_to_string(single)
            .with_context(|| format!("failed to read input file: {single}")),
        _ => {
            print_help();
            bail!("unsupported arguments; use --help for usage")
        }
    }
}

fn sanitize_json_payload(payload: String) -> String {
    payload.trim_start_matches('\u{feff}').to_string()
}

fn print_help() {
    eprintln!(
        "kait-validate\n\nUSAGE:\n  kait-validate < input.json\n  kait-validate --input-file input.json\n  kait-validate input.json\n\nINPUT JSON:\n  {{\"target\":\"path/to/file\",\"include_previews\":false}}\n\nNOTES:\n  - Only file targets are currently supported.\n  - Relative paths resolve from the current working tree.\n  - Set include_previews=true when you want verbose next-gate, plan/apply, and operator-stimulus previews.\n"
    );
}

fn resolve_effective_repo_root(cwd: &Path, target_path: &Path) -> PathBuf {
    let search_start = repo_root_search_start(target_path).unwrap_or(target_path);
    find_nearest_project_root(search_start).unwrap_or_else(|| cwd.to_path_buf())
}

fn resolve_target_path(cwd: &Path, target: &str) -> PathBuf {
    let candidate = PathBuf::from(target);
    if candidate.is_absolute() {
        candidate
    } else {
        cwd.join(candidate)
    }
}

fn repo_root_search_start(target_path: &Path) -> Option<&Path> {
    if target_path.is_file() || target_path.extension().is_some() {
        target_path.parent()
    } else {
        Some(target_path)
    }
}

fn find_nearest_project_root(search_start: &Path) -> Option<PathBuf> {
    search_start
        .ancestors()
        .find(|directory| has_project_marker(directory))
        .map(Path::to_path_buf)
}

fn has_project_marker(directory: &Path) -> bool {
    [
        "pyproject.toml",
        "package.json",
        "tsconfig.json",
        "Cargo.toml",
        ".git",
    ]
    .iter()
    .any(|marker| directory.join(marker).exists())
}
