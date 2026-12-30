use std::collections::BTreeSet;
use std::path::Path;

use anyhow::Result;
use walkdir::{DirEntry, WalkDir};

use crate::python_analysis::{
    analyze_python_call_graph, analyze_python_structure, build_python_import_graph,
};
use crate::rust_analysis::{
    analyze_rust_call_graph, analyze_rust_structure, build_rust_import_graph,
};
use crate::script_analysis::{
    analyze_script_call_graph, analyze_script_structure, build_script_import_graph,
};

#[derive(Debug, Clone, Default)]
pub struct ImportGraph {
    pub checked_local_edges: usize,
    pub resolved_edges: Vec<String>,
    pub unresolved_edges: Vec<String>,
    pub warnings: Vec<String>,
}

#[derive(Debug, Clone, Default)]
pub struct StructureFacts {
    pub top_level_functions: usize,
    pub top_level_classes: usize,
    pub top_level_defs: usize,
    pub top_level_statements: usize,
}

#[derive(Debug, Clone, Default)]
pub struct CallGraph {
    pub module_roots: BTreeSet<String>,
    pub units: Vec<TopLevelUnit>,
}

#[derive(Debug, Clone, Default)]
pub struct TopLevelUnit {
    pub name: String,
    pub kind: String,
    pub call_roots: BTreeSet<String>,
}

pub fn build_import_graph(
    language: &str,
    repo_root: &Path,
    target_path: &Path,
    text: &str,
) -> Result<Option<ImportGraph>> {
    match language {
        "python" => build_python_import_graph(repo_root, target_path, text).map(Some),
        "rust" => build_rust_import_graph(repo_root, target_path, text).map(Some),
        "typescript" | "javascript" => {
            build_script_import_graph(repo_root, target_path, text).map(Some)
        }
        _ => Ok(None),
    }
}

pub fn analyze_structure(
    language: &str,
    target_path: &Path,
    text: &str,
) -> Result<Option<StructureFacts>> {
    match language {
        "python" => analyze_python_structure(text).map(Some),
        "rust" => analyze_rust_structure(text).map(Some),
        "typescript" | "javascript" => analyze_script_structure(target_path, text).map(Some),
        _ => Ok(None),
    }
}

pub fn analyze_call_graph(
    language: &str,
    repo_root: &Path,
    target_path: &Path,
    text: &str,
) -> Result<Option<CallGraph>> {
    match language {
        "python" => analyze_python_call_graph(text).map(Some),
        "rust" => analyze_rust_call_graph(text).map(Some),
        "typescript" | "javascript" => {
            analyze_script_call_graph(repo_root, target_path, text).map(Some)
        }
        _ => Ok(None),
    }
}

pub fn language_label(language: &str) -> &'static str {
    match language {
        "python" => "Python",
        "rust" => "Rust",
        "typescript" => "TypeScript",
        "javascript" => "JavaScript",
        "json" => "JSON",
        "toml" => "TOML",
        "yaml" => "YAML",
        _ => "Text",
    }
}

pub fn has_nearby_proof_anchor(repo_root: &Path, target_path: &Path) -> bool {
    let Some(stem) = target_path.file_stem().and_then(|value| value.to_str()) else {
        return false;
    };
    let target_name = target_path
        .file_name()
        .and_then(|value| value.to_str())
        .unwrap_or_default();

    let mut candidate_dirs = Vec::new();
    if let Some(parent) = target_path.parent() {
        candidate_dirs.push(parent.to_path_buf());
    }
    candidate_dirs.push(repo_root.join("tests"));
    candidate_dirs.push(repo_root.join("fixtures"));
    candidate_dirs.push(repo_root.join("snapshots"));
    candidate_dirs.push(repo_root.join("crates"));

    for directory in candidate_dirs {
        if !directory.exists() {
            continue;
        }

        for entry in WalkDir::new(&directory)
            .follow_links(false)
            .into_iter()
            .filter_entry(should_descend)
            .filter_map(Result::ok)
        {
            if !entry.file_type().is_file() {
                continue;
            }
            let Some(name) = entry.file_name().to_str() else {
                continue;
            };
            if name == target_name {
                continue;
            }
            if name.contains(stem)
                && (name.ends_with(".snap")
                    || name.ends_with("_test.py")
                    || name.ends_with("_test.rs")
                    || name.ends_with(".test.ts")
                    || name.ends_with(".spec.ts")
                    || name.ends_with(".test.js")
                    || name.ends_with(".spec.js")
                    || name.starts_with(&format!("test_{stem}"))
                    || name.ends_with(".golden.json")
                    || name.ends_with(".golden.txt"))
            {
                return true;
            }
        }
    }

    false
}

pub(crate) fn should_descend(entry: &DirEntry) -> bool {
    if !entry.file_type().is_dir() {
        return true;
    }
    let Some(name) = entry.file_name().to_str() else {
        return true;
    };
    !matches!(
        name,
        ".git"
            | ".venv"
            | "venv"
            | "node_modules"
            | "target"
            | "dist"
            | "build"
            | "__pycache__"
            | ".pytest_cache"
    )
}
