use std::collections::{BTreeSet, HashSet};
use std::path::{Component, Path};

use anyhow::Result;
use rustpython_ast::Visitor;
use rustpython_parser::{
    Parse,
    ast::{self, Expr, ExprAttribute, ExprCall, ExprName, Stmt, StmtImport, StmtImportFrom},
};
use walkdir::WalkDir;

use crate::analysis::{CallGraph, ImportGraph, StructureFacts, TopLevelUnit, should_descend};

#[derive(Debug, Clone)]
struct PythonImportRef {
    module: Option<String>,
    imported_name: Option<String>,
    level: usize,
    raw: String,
}

#[derive(Debug, Clone, Default)]
struct ModuleIndex {
    modules: HashSet<String>,
    roots: HashSet<String>,
}

#[derive(Debug, Clone)]
struct CurrentModuleContext {
    current_package_parts: Vec<String>,
}

pub fn build_python_import_graph(
    repo_root: &Path,
    target_path: &Path,
    text: &str,
) -> Result<ImportGraph> {
    let suite = ast::Suite::parse(text, "<validate>")?;
    let mut collector = ImportCollector::default();
    for stmt in suite {
        collector.visit_stmt(stmt);
    }

    if collector.imports.is_empty() {
        // Keep parseable no-import files on the syntax-only fast path. Building the
        // repo-wide Python module index is only useful when an import edge exists.
        return Ok(ImportGraph::default());
    }

    let index = build_module_index(repo_root);
    let current = current_module_context(repo_root, target_path);
    let mut graph = ImportGraph::default();

    for import in collector.imports {
        if import.level > 0 {
            graph.checked_local_edges += 1;
            match resolve_relative_import(&index, current.as_ref(), &import) {
                Some(resolved) => graph.resolved_edges.push(resolved),
                None => graph.unresolved_edges.push(import.raw),
            }
            continue;
        }

        let Some(base_module) = import.module.as_deref() else {
            graph
                .warnings
                .push(format!("Skipped malformed import edge: {}", import.raw));
            continue;
        };
        let Some(root) = first_segment(base_module) else {
            graph
                .warnings
                .push(format!("Skipped malformed import edge: {}", import.raw));
            continue;
        };

        if !index.roots.contains(root) {
            graph.warnings.push(format!(
                "Skipped external/unknown import edge: {}",
                import.raw
            ));
            continue;
        }

        graph.checked_local_edges += 1;
        match resolve_absolute_import(&index, &import) {
            Some(resolved) => graph.resolved_edges.push(resolved),
            None => graph.unresolved_edges.push(import.raw),
        }
    }

    Ok(graph)
}

pub fn analyze_python_structure(text: &str) -> Result<StructureFacts> {
    let suite = ast::Suite::parse(text, "<validate>")?;
    let mut facts = StructureFacts::default();

    for stmt in suite {
        match stmt {
            Stmt::FunctionDef(_) | Stmt::AsyncFunctionDef(_) => {
                facts.top_level_functions += 1;
                facts.top_level_defs += 1;
            }
            Stmt::ClassDef(_) => {
                facts.top_level_classes += 1;
                facts.top_level_defs += 1;
            }
            _ => {
                facts.top_level_statements += 1;
            }
        }
    }

    Ok(facts)
}

pub fn analyze_python_call_graph(text: &str) -> Result<CallGraph> {
    let suite = ast::Suite::parse(text, "<validate>")?;
    let mut graph = CallGraph::default();
    let mut module_collector = CallRootCollector::default();

    for stmt in &suite {
        match stmt {
            Stmt::FunctionDef(data) => {
                graph.units.push(TopLevelUnit {
                    name: data.name.as_str().to_string(),
                    kind: "function".to_string(),
                    call_roots: collect_call_roots_from_body(&data.body),
                });
            }
            Stmt::AsyncFunctionDef(data) => {
                graph.units.push(TopLevelUnit {
                    name: data.name.as_str().to_string(),
                    kind: "async_function".to_string(),
                    call_roots: collect_call_roots_from_body(&data.body),
                });
            }
            Stmt::ClassDef(data) => {
                graph.units.push(TopLevelUnit {
                    name: data.name.as_str().to_string(),
                    kind: "class".to_string(),
                    call_roots: collect_call_roots_from_body(&data.body),
                });
            }
            _ => module_collector.visit_stmt(stmt.clone()),
        }
    }

    graph.module_roots = module_collector.call_roots;
    Ok(graph)
}

#[derive(Default)]
struct ImportCollector {
    imports: Vec<PythonImportRef>,
}

impl Visitor for ImportCollector {
    fn visit_stmt_import(&mut self, node: StmtImport) {
        for alias in node.names {
            let module_name = alias.name.as_str().to_string();
            self.imports.push(PythonImportRef {
                raw: format!("import {}", module_name),
                module: Some(module_name),
                imported_name: None,
                level: 0,
            });
        }
    }

    fn visit_stmt_import_from(&mut self, node: StmtImportFrom) {
        let level = node.level.map(|value| value.to_usize()).unwrap_or(0);
        let module = node.module.as_ref().map(|value| value.as_str().to_string());
        let prefix = format!(
            "{}{}",
            ".".repeat(level),
            module.clone().unwrap_or_default()
        );

        for alias in node.names {
            let imported_name = alias.name.as_str().to_string();
            self.imports.push(PythonImportRef {
                raw: format!("from {} import {}", prefix, imported_name),
                module: module.clone(),
                imported_name: Some(imported_name),
                level,
            });
        }
    }
}

#[derive(Default)]
struct CallRootCollector {
    call_roots: BTreeSet<String>,
}

impl Visitor for CallRootCollector {
    fn visit_expr_call(&mut self, node: ExprCall) {
        if let Some(root) = call_root_from_expr(node.func.as_ref()) {
            self.call_roots.insert(root);
        }
        self.generic_visit_expr_call(node)
    }
}

fn collect_call_roots_from_body(body: &[Stmt]) -> BTreeSet<String> {
    let mut collector = CallRootCollector::default();
    for stmt in body {
        collector.visit_stmt(stmt.clone());
    }
    collector.call_roots
}

fn call_root_from_expr(expr: &Expr) -> Option<String> {
    match expr {
        Expr::Name(ExprName { id, .. }) => Some(id.as_str().to_string()),
        Expr::Attribute(ExprAttribute { value, attr, .. }) => {
            let base = call_root_from_expr(value.as_ref())?;
            Some(format!("{base}.{}", attr.as_str()))
        }
        Expr::Call(ExprCall { func, .. }) => call_root_from_expr(func.as_ref()),
        _ => None,
    }
}

fn build_module_index(repo_root: &Path) -> ModuleIndex {
    let mut index = ModuleIndex::default();

    for entry in WalkDir::new(repo_root)
        .follow_links(false)
        .into_iter()
        .filter_entry(should_descend)
        .filter_map(Result::ok)
    {
        if !entry.file_type().is_file() {
            continue;
        }
        if entry.path().extension().and_then(|value| value.to_str()) != Some("py") {
            continue;
        }

        for module_name in module_aliases_from_path(repo_root, entry.path()) {
            if let Some(root) = first_segment(&module_name) {
                index.roots.insert(root.to_string());
            }
            index.modules.insert(module_name);
        }
    }

    index
}

fn current_module_context(repo_root: &Path, target_path: &Path) -> Option<CurrentModuleContext> {
    let relative = target_path.strip_prefix(repo_root).ok()?;
    let mut parts = package_relative_parts(repo_root, relative, true)?;
    let file_name = parts.pop()?;
    let stem = file_name.strip_suffix(".py")?;

    if stem != "__init__" {
        parts.push(stem.to_string());
    }

    let current_package_parts = if stem == "__init__" {
        parts
    } else if !parts.is_empty() {
        parts[..parts.len().saturating_sub(1)].to_vec()
    } else {
        Vec::new()
    };

    Some(CurrentModuleContext {
        current_package_parts,
    })
}

fn resolve_absolute_import(index: &ModuleIndex, import: &PythonImportRef) -> Option<String> {
    let module = import.module.as_deref()?;
    match import.imported_name.as_deref() {
        None => index.modules.contains(module).then(|| module.to_string()),
        Some("*") => index.modules.contains(module).then(|| module.to_string()),
        Some(imported_name) => {
            let exact = format!("{module}.{imported_name}");
            if index.modules.contains(&exact) {
                Some(exact)
            } else if index.modules.contains(module) {
                Some(module.to_string())
            } else {
                None
            }
        }
    }
}

fn resolve_relative_import(
    index: &ModuleIndex,
    current: Option<&CurrentModuleContext>,
    import: &PythonImportRef,
) -> Option<String> {
    let current = current?;
    let anchor = relative_anchor_parts(current, import.level)?;
    let mut base_parts = anchor;

    if let Some(module) = import.module.as_deref() {
        for part in module.split('.') {
            if !part.is_empty() {
                base_parts.push(part.to_string());
            }
        }
    }

    match import.imported_name.as_deref() {
        Some("*") => {
            let base = join_module(&base_parts)?;
            index.modules.contains(&base).then_some(base)
        }
        Some(imported_name) => {
            let mut exact_parts = base_parts.clone();
            exact_parts.push(imported_name.to_string());
            if let Some(exact) = join_module(&exact_parts)
                && index.modules.contains(&exact)
            {
                return Some(exact);
            }
            let base = join_module(&base_parts)?;
            index.modules.contains(&base).then_some(base)
        }
        None => {
            let base = join_module(&base_parts)?;
            index.modules.contains(&base).then_some(base)
        }
    }
}

fn relative_anchor_parts(current: &CurrentModuleContext, level: usize) -> Option<Vec<String>> {
    if level == 0 {
        return Some(current.current_package_parts.clone());
    }

    let ascend = level.saturating_sub(1);
    if ascend > current.current_package_parts.len() {
        return None;
    }

    let mut parts = current.current_package_parts.clone();
    parts.truncate(parts.len() - ascend);
    Some(parts)
}

fn module_aliases_from_path(repo_root: &Path, path: &Path) -> Vec<String> {
    let Some(relative) = path.strip_prefix(repo_root).ok() else {
        return Vec::new();
    };

    let mut aliases = Vec::new();

    if let Some(parts) = package_relative_parts(repo_root, relative, false)
        && let Some(alias) = module_name_from_parts(parts)
    {
        aliases.push(alias);
    }

    let full_parts = relative_components(relative);
    if let Some(alias) = module_name_from_parts(full_parts)
        && !aliases.contains(&alias)
    {
        aliases.push(alias);
    }

    aliases
}

fn package_relative_parts(
    repo_root: &Path,
    relative: &Path,
    basename_only_if_no_package: bool,
) -> Option<Vec<String>> {
    let full_parts = relative_components(relative);
    let file_name = full_parts.last()?.clone();
    let parent_dirs = &full_parts[..full_parts.len().saturating_sub(1)];

    let mut first_package_idx = None;
    let mut current = repo_root.to_path_buf();
    for (idx, part) in parent_dirs.iter().enumerate() {
        current.push(part);
        if current.join("__init__.py").exists() {
            first_package_idx = Some(idx);
            break;
        }
    }

    let mut parts = if let Some(start_idx) = first_package_idx {
        parent_dirs[start_idx..].to_vec()
    } else if basename_only_if_no_package {
        Vec::new()
    } else {
        parent_dirs.to_vec()
    };
    parts.push(file_name);
    Some(parts)
}

fn module_name_from_parts(mut parts: Vec<String>) -> Option<String> {
    let file_name = parts.pop()?;
    let stem = file_name.strip_suffix(".py")?;
    if stem != "__init__" {
        parts.push(stem.to_string());
    }
    if parts.is_empty() {
        None
    } else {
        Some(parts.join("."))
    }
}

fn relative_components(path: &Path) -> Vec<String> {
    path.components()
        .filter_map(|component| match component {
            Component::Normal(value) => Some(value.to_string_lossy().to_string()),
            _ => None,
        })
        .collect()
}

fn first_segment(module: &str) -> Option<&str> {
    module.split('.').next().filter(|value| !value.is_empty())
}

fn join_module(parts: &[String]) -> Option<String> {
    if parts.is_empty() {
        None
    } else {
        Some(parts.join("."))
    }
}
