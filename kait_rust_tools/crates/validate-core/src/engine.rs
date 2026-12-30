use std::fs;
use std::path::{Path, PathBuf};
use std::time::Instant;

use anyhow::{Context, Result};
use rayon::prelude::*;
use validate_schema::ValidateResultV0;

use crate::gate_resolution::resolve_gate_result;
use crate::registry::{InvariantOutcome, InvariantRegistry};

#[derive(Debug, Clone)]
pub struct RunRequest {
    pub target: String,
    pub include_previews: bool,
    pub repo_root: PathBuf,
}

impl Default for RunRequest {
    fn default() -> Self {
        Self {
            target: String::new(),
            include_previews: false,
            repo_root: std::env::current_dir().unwrap_or_else(|_| PathBuf::from(".")),
        }
    }
}

#[derive(Debug, Clone)]
pub struct SourceFacts {
    pub target_path: PathBuf,
    pub target_kind: String,
    pub language: String,
    pub exists: bool,
    pub is_file: bool,
    pub is_dir: bool,
    pub content: Option<String>,
    pub line_count: Option<usize>,
}

#[derive(Debug, Clone)]
pub struct RunContext {
    pub request: RunRequest,
    pub facts: SourceFacts,
}

pub fn load_source_facts(request: &RunRequest) -> Result<SourceFacts> {
    let target_path = resolve_target_path(&request.repo_root, &request.target);
    let metadata = fs::metadata(&target_path).ok();
    let exists = metadata.is_some();
    let is_file = metadata.as_ref().is_some_and(|m| m.is_file());
    let is_dir = metadata.as_ref().is_some_and(|m| m.is_dir());
    let content =
        if is_file {
            Some(fs::read_to_string(&target_path).with_context(|| {
                format!("failed to read target file: {}", target_path.display())
            })?)
        } else {
            None
        };
    let line_count = content.as_ref().map(|text| text.lines().count());

    Ok(SourceFacts {
        language: detect_language(&target_path),
        target_kind: if is_dir {
            "directory".to_string()
        } else {
            "file".to_string()
        },
        target_path,
        exists,
        is_file,
        is_dir,
        content,
        line_count,
    })
}

pub fn run_validate(request: RunRequest, registry: &InvariantRegistry) -> Result<ValidateResultV0> {
    let started = Instant::now();
    let facts = load_source_facts(&request)?;
    let ctx = RunContext { request, facts };

    let outcomes: Vec<InvariantOutcome> = registry
        .invariants()
        .par_iter()
        .map(|invariant| invariant.evaluate(&ctx))
        .collect();

    Ok(resolve_gate_result(
        &ctx,
        outcomes,
        started.elapsed().as_millis() as u64,
    ))
}

fn resolve_target_path(repo_root: &Path, target: &str) -> PathBuf {
    let candidate = PathBuf::from(target);
    if candidate.is_absolute() {
        candidate
    } else {
        repo_root.join(candidate)
    }
}

fn detect_language(path: &Path) -> String {
    match path
        .extension()
        .and_then(|ext| ext.to_str())
        .map(|s| s.to_ascii_lowercase())
    {
        Some(ext) if ext == "py" => "python".to_string(),
        Some(ext) if ext == "json" => "json".to_string(),
        Some(ext) if ext == "rs" => "rust".to_string(),
        Some(ext) if ext == "ts" || ext == "tsx" => "typescript".to_string(),
        Some(ext) if ext == "js" || ext == "jsx" => "javascript".to_string(),
        Some(ext) if ext == "toml" => "toml".to_string(),
        Some(ext) if ext == "yaml" || ext == "yml" => "yaml".to_string(),
        _ => "text".to_string(),
    }
}
