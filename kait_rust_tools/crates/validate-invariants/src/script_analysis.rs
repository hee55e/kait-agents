use std::collections::BTreeSet;
use std::fs;
use std::path::{Path, PathBuf};

use anyhow::{Result, anyhow};
use serde_json::Value;
use swc_common::{FileName, FilePathMapping, SourceMap, sync::Lrc};
use swc_ecma_ast::{
    Callee, Decl, Expr, ExprOrSpread, Lit, MemberExpr, MemberProp, Module, ModuleDecl, ModuleItem,
    NewExpr, Pat, Program, Script, Stmt, TsModuleRef, VarDecl,
};
use swc_ecma_parser::{EsSyntax, Syntax, TsSyntax, parse_file_as_program};
use swc_ecma_visit::{Visit, VisitWith, noop_visit_type};

use crate::analysis::{CallGraph, ImportGraph, StructureFacts, TopLevelUnit};

#[derive(Debug, Clone, Default)]
struct ScriptProjectConfig {
    config_dir: Option<PathBuf>,
    base_url_dir: Option<PathBuf>,
    paths: Vec<ScriptPathRule>,
    warnings: Vec<String>,
}

#[derive(Debug, Clone)]
struct ScriptPathRule {
    pattern: String,
    targets: Vec<String>,
}

#[derive(Debug, Clone)]
struct ScriptImportRef {
    specifier: String,
    raw: String,
}

pub fn parse_script_program(target_path: &Path, text: &str) -> Result<Program> {
    let cm: Lrc<SourceMap> = Lrc::new(SourceMap::new(FilePathMapping::empty()));
    let source_file = cm.new_source_file(
        FileName::Real(target_path.to_path_buf()).into(),
        text.to_string(),
    );
    let syntax = script_syntax(target_path);
    let mut recovered_errors = Vec::new();
    let program = parse_file_as_program(
        &source_file,
        syntax,
        Default::default(),
        None,
        &mut recovered_errors,
    )
    .map_err(|error| anyhow!(error.kind().msg().into_owned()))?;

    if let Some(error) = recovered_errors.into_iter().next() {
        return Err(anyhow!(error.kind().msg().into_owned()));
    }

    Ok(program)
}

pub fn build_script_import_graph(
    repo_root: &Path,
    target_path: &Path,
    text: &str,
) -> Result<ImportGraph> {
    let program = parse_script_program(target_path, text)?;
    let mut graph = ImportGraph::default();
    let config = load_script_project_config(target_path);
    graph.warnings.extend(config.warnings.clone());

    let mut collector = ScriptImportCollector::default();
    program.visit_with(&mut collector);

    for import in collector.imports {
        if import.specifier.starts_with('.') {
            graph.checked_local_edges += 1;
            match resolve_script_module_path(target_path.parent(), &import.specifier) {
                Some(resolved) if resolved.starts_with(repo_root) => {
                    graph.resolved_edges.push(normalize_path(&resolved));
                }
                _ => graph.unresolved_edges.push(import.raw),
            }
            continue;
        }

        match resolve_non_relative_script_import(&config, repo_root, &import.specifier) {
            ScriptImportResolution::Resolved(path) => {
                graph.checked_local_edges += 1;
                graph.resolved_edges.push(normalize_path(&path));
            }
            ScriptImportResolution::UnresolvedLocal => {
                graph.checked_local_edges += 1;
                graph.unresolved_edges.push(import.raw);
            }
            ScriptImportResolution::ExternalOrUnknown => graph.warnings.push(format!(
                "Skipped external/unknown script import edge: {}",
                import.raw
            )),
        }
    }

    Ok(graph)
}

pub fn analyze_script_structure(target_path: &Path, text: &str) -> Result<StructureFacts> {
    let program = parse_script_program(target_path, text)?;
    let mut facts = StructureFacts::default();

    match &program {
        Program::Module(module) => {
            for item in &module.body {
                count_module_item_structure(item, &mut facts);
            }
        }
        Program::Script(script) => {
            for stmt in &script.body {
                count_stmt_structure(stmt, &mut facts);
            }
        }
    }

    Ok(facts)
}

pub fn analyze_script_call_graph(
    _repo_root: &Path,
    target_path: &Path,
    text: &str,
) -> Result<CallGraph> {
    let program = parse_script_program(target_path, text)?;
    let mut graph = CallGraph::default();

    match &program {
        Program::Module(module) => analyze_module_call_graph(module, &mut graph),
        Program::Script(script) => analyze_script_call_graph_body(script, &mut graph),
    }

    Ok(graph)
}

fn analyze_module_call_graph(module: &Module, graph: &mut CallGraph) {
    for item in &module.body {
        match item {
            ModuleItem::Stmt(stmt) => analyze_stmt_call_graph(stmt, graph),
            ModuleItem::ModuleDecl(decl) => analyze_module_decl_call_graph(decl, graph),
        }
    }
}

fn analyze_script_call_graph_body(script: &Script, graph: &mut CallGraph) {
    for stmt in &script.body {
        analyze_stmt_call_graph(stmt, graph);
    }
}

fn analyze_module_decl_call_graph(decl: &ModuleDecl, graph: &mut CallGraph) {
    match decl {
        ModuleDecl::ExportDecl(export_decl) => analyze_decl_call_graph(&export_decl.decl, graph),
        ModuleDecl::ExportDefaultDecl(default_decl) => match &default_decl.decl {
            swc_ecma_ast::DefaultDecl::Fn(fn_expr) => {
                graph.units.push(TopLevelUnit {
                    name: fn_expr
                        .ident
                        .as_ref()
                        .map(|ident| ident.sym.to_string())
                        .unwrap_or_else(|| "default".to_string()),
                    kind: "function".to_string(),
                    call_roots: collect_script_call_roots(&fn_expr.function),
                });
            }
            swc_ecma_ast::DefaultDecl::Class(class_expr) => {
                graph.units.push(TopLevelUnit {
                    name: class_expr
                        .ident
                        .as_ref()
                        .map(|ident| ident.sym.to_string())
                        .unwrap_or_else(|| "default".to_string()),
                    kind: "class".to_string(),
                    call_roots: collect_script_call_roots(&class_expr.class),
                });
            }
            swc_ecma_ast::DefaultDecl::TsInterfaceDecl(interface) => {
                graph.units.push(TopLevelUnit {
                    name: interface.id.sym.to_string(),
                    kind: "interface".to_string(),
                    call_roots: BTreeSet::new(),
                });
            }
        },
        ModuleDecl::ExportDefaultExpr(default_expr) => {
            if let Some(unit) = unit_from_expr(
                "default".to_string(),
                "default".to_string(),
                &default_expr.expr,
            ) {
                graph.units.push(unit);
            } else {
                graph
                    .module_roots
                    .extend(collect_script_call_roots(default_expr.expr.as_ref()));
            }
        }
        ModuleDecl::TsImportEquals(_)
        | ModuleDecl::Import(_)
        | ModuleDecl::ExportNamed(_)
        | ModuleDecl::ExportAll(_)
        | ModuleDecl::TsExportAssignment(_)
        | ModuleDecl::TsNamespaceExport(_) => {}
    }
}

fn analyze_stmt_call_graph(stmt: &Stmt, graph: &mut CallGraph) {
    match stmt {
        Stmt::Decl(decl) => analyze_decl_call_graph(decl, graph),
        _ => {
            graph.module_roots.extend(collect_script_call_roots(stmt));
        }
    }
}

fn analyze_decl_call_graph(decl: &Decl, graph: &mut CallGraph) {
    match decl {
        Decl::Fn(fn_decl) => {
            graph.units.push(TopLevelUnit {
                name: fn_decl.ident.sym.to_string(),
                kind: "function".to_string(),
                call_roots: collect_script_call_roots(&fn_decl.function),
            });
        }
        Decl::Class(class_decl) => {
            graph.units.push(TopLevelUnit {
                name: class_decl.ident.sym.to_string(),
                kind: "class".to_string(),
                call_roots: collect_script_call_roots(&class_decl.class),
            });
        }
        Decl::Var(var_decl) => analyze_var_decl_call_graph(var_decl, graph),
        Decl::TsModule(module_decl) => {
            graph.units.push(TopLevelUnit {
                name: ts_module_name(&module_decl.id),
                kind: "namespace".to_string(),
                call_roots: ts_module_call_roots(module_decl.as_ref()),
            });
        }
        Decl::TsInterface(interface) => {
            graph.units.push(TopLevelUnit {
                name: interface.id.sym.to_string(),
                kind: "interface".to_string(),
                call_roots: BTreeSet::new(),
            });
        }
        Decl::TsTypeAlias(alias) => {
            graph.units.push(TopLevelUnit {
                name: alias.id.sym.to_string(),
                kind: "type_alias".to_string(),
                call_roots: BTreeSet::new(),
            });
        }
        Decl::TsEnum(enum_decl) => {
            graph.units.push(TopLevelUnit {
                name: enum_decl.id.sym.to_string(),
                kind: "enum".to_string(),
                call_roots: BTreeSet::new(),
            });
        }
        Decl::Using(using_decl) => {
            graph
                .module_roots
                .extend(collect_script_call_roots(using_decl.as_ref()));
        }
    }
}

fn analyze_var_decl_call_graph(var_decl: &VarDecl, graph: &mut CallGraph) {
    for declarator in &var_decl.decls {
        let Some(name) = binding_name(&declarator.name) else {
            continue;
        };

        let Some(init) = &declarator.init else {
            continue;
        };

        if let Some(unit) = unit_from_expr(name, "variable".to_string(), init.as_ref()) {
            graph.units.push(unit);
        } else {
            graph
                .module_roots
                .extend(collect_script_call_roots(init.as_ref()));
        }
    }
}

fn unit_from_expr(name: String, kind: String, expr: &Expr) -> Option<TopLevelUnit> {
    match expr {
        Expr::Fn(fn_expr) => Some(TopLevelUnit {
            name,
            kind,
            call_roots: collect_script_call_roots(&fn_expr.function),
        }),
        Expr::Arrow(arrow) => Some(TopLevelUnit {
            name,
            kind: "arrow_function".to_string(),
            call_roots: collect_script_call_roots(arrow),
        }),
        Expr::Class(class_expr) => Some(TopLevelUnit {
            name,
            kind: "class".to_string(),
            call_roots: collect_script_call_roots(&class_expr.class),
        }),
        _ => None,
    }
}

fn count_module_item_structure(item: &ModuleItem, facts: &mut StructureFacts) {
    match item {
        ModuleItem::Stmt(stmt) => count_stmt_structure(stmt, facts),
        ModuleItem::ModuleDecl(decl) => match decl {
            ModuleDecl::Import(_)
            | ModuleDecl::ExportNamed(_)
            | ModuleDecl::ExportAll(_)
            | ModuleDecl::TsImportEquals(_)
            | ModuleDecl::TsExportAssignment(_)
            | ModuleDecl::TsNamespaceExport(_) => {
                facts.top_level_statements += 1;
            }
            ModuleDecl::ExportDecl(export_decl) => count_decl_structure(&export_decl.decl, facts),
            ModuleDecl::ExportDefaultDecl(default_decl) => match &default_decl.decl {
                swc_ecma_ast::DefaultDecl::Fn(_) => {
                    facts.top_level_functions += 1;
                    facts.top_level_defs += 1;
                }
                swc_ecma_ast::DefaultDecl::Class(_)
                | swc_ecma_ast::DefaultDecl::TsInterfaceDecl(_) => {
                    facts.top_level_classes += 1;
                    facts.top_level_defs += 1;
                }
            },
            ModuleDecl::ExportDefaultExpr(default_expr) => {
                if matches!(
                    default_expr.expr.as_ref(),
                    Expr::Fn(_) | Expr::Arrow(_) | Expr::Class(_)
                ) {
                    facts.top_level_functions += 1;
                    facts.top_level_defs += 1;
                } else {
                    facts.top_level_statements += 1;
                }
            }
        },
    }
}

fn count_stmt_structure(stmt: &Stmt, facts: &mut StructureFacts) {
    match stmt {
        Stmt::Decl(decl) => count_decl_structure(decl, facts),
        _ => facts.top_level_statements += 1,
    }
}

fn count_decl_structure(decl: &Decl, facts: &mut StructureFacts) {
    match decl {
        Decl::Fn(_) => {
            facts.top_level_functions += 1;
            facts.top_level_defs += 1;
        }
        Decl::Class(_)
        | Decl::TsInterface(_)
        | Decl::TsTypeAlias(_)
        | Decl::TsEnum(_)
        | Decl::TsModule(_) => {
            facts.top_level_classes += 1;
            facts.top_level_defs += 1;
        }
        Decl::Var(var_decl) => {
            let mut found_unit = false;
            for declarator in &var_decl.decls {
                if declarator.init.as_deref().is_some_and(|expr| {
                    matches!(expr, Expr::Fn(_) | Expr::Arrow(_) | Expr::Class(_))
                }) {
                    facts.top_level_functions += 1;
                    facts.top_level_defs += 1;
                    found_unit = true;
                }
            }
            if !found_unit {
                facts.top_level_statements += 1;
            }
        }
        Decl::Using(_) => facts.top_level_statements += 1,
    }
}

fn load_script_project_config(target_path: &Path) -> ScriptProjectConfig {
    let Some(tsconfig_path) = find_nearest_tsconfig(target_path) else {
        return ScriptProjectConfig::default();
    };

    let mut warnings = Vec::new();
    let value = match load_tsconfig_value(&tsconfig_path, &mut warnings, 0) {
        Ok(value) => value,
        Err(error) => {
            warnings.push(format!("Failed to parse tsconfig.json: {error}"));
            return ScriptProjectConfig {
                warnings,
                ..ScriptProjectConfig::default()
            };
        }
    };

    let config_dir = tsconfig_path.parent().map(Path::to_path_buf);
    let compiler_options = value
        .get("compilerOptions")
        .and_then(|entry| entry.as_object())
        .cloned()
        .unwrap_or_default();

    let base_url_dir = compiler_options
        .get("baseUrl")
        .and_then(|value| value.as_str())
        .and_then(|base_url| config_dir.as_ref().map(|dir| dir.join(base_url)));

    let paths = compiler_options
        .get("paths")
        .and_then(|value| value.as_object())
        .map(|entries| {
            entries
                .iter()
                .map(|(pattern, value)| ScriptPathRule {
                    pattern: pattern.clone(),
                    targets: value
                        .as_array()
                        .into_iter()
                        .flatten()
                        .filter_map(|entry| entry.as_str().map(ToString::to_string))
                        .collect(),
                })
                .collect::<Vec<_>>()
        })
        .unwrap_or_default();

    ScriptProjectConfig {
        config_dir,
        base_url_dir,
        paths,
        warnings,
    }
}

fn load_tsconfig_value(path: &Path, warnings: &mut Vec<String>, depth: usize) -> Result<Value> {
    if depth >= 5 {
        warnings.push(format!(
            "Stopped tsconfig extends traversal at {} to avoid recursion",
            path.display()
        ));
        return Ok(Value::Object(Default::default()));
    }

    let text = fs::read_to_string(path)?;
    let mut value = json5::from_str::<Value>(&text)?;

    let Some(current_object) = value.as_object_mut() else {
        return Ok(value);
    };

    let base_value = current_object
        .remove("extends")
        .and_then(|entry| entry.as_str().map(ToString::to_string))
        .map(|extends| resolve_extended_tsconfig(path, &extends, warnings))
        .transpose()?
        .flatten()
        .map(|base_path| load_tsconfig_value(&base_path, warnings, depth + 1))
        .transpose()?
        .unwrap_or_else(|| Value::Object(Default::default()));

    Ok(merge_json(
        base_value,
        Value::Object(current_object.clone()),
    ))
}

fn resolve_extended_tsconfig(
    current_path: &Path,
    extends: &str,
    warnings: &mut Vec<String>,
) -> Result<Option<PathBuf>> {
    let current_dir = current_path
        .parent()
        .ok_or_else(|| anyhow!("tsconfig path has no parent: {}", current_path.display()))?;

    if extends.starts_with('.') || extends.starts_with("..") {
        let candidate = current_dir.join(extends);
        return Ok(resolve_tsconfig_candidate(candidate));
    }

    let candidate = current_dir.join(extends);
    if candidate.exists() || candidate.with_extension("json").exists() {
        return Ok(resolve_tsconfig_candidate(candidate));
    }

    warnings.push(format!(
        "Skipped non-local tsconfig extends target: {extends}"
    ));
    Ok(None)
}

fn resolve_tsconfig_candidate(candidate: PathBuf) -> Option<PathBuf> {
    if candidate.exists() {
        return Some(candidate);
    }

    let with_json = candidate.with_extension("json");
    with_json.exists().then_some(with_json)
}

fn merge_json(base: Value, overlay: Value) -> Value {
    match (base, overlay) {
        (Value::Object(mut base_obj), Value::Object(overlay_obj)) => {
            for (key, overlay_value) in overlay_obj {
                let merged = match base_obj.remove(&key) {
                    Some(base_value) => merge_json(base_value, overlay_value),
                    None => overlay_value,
                };
                base_obj.insert(key, merged);
            }
            Value::Object(base_obj)
        }
        (_, overlay) => overlay,
    }
}

fn find_nearest_tsconfig(target_path: &Path) -> Option<PathBuf> {
    target_path
        .ancestors()
        .map(|dir| dir.join("tsconfig.json"))
        .find(|path| path.exists())
}

enum ScriptImportResolution {
    Resolved(PathBuf),
    UnresolvedLocal,
    ExternalOrUnknown,
}

fn resolve_non_relative_script_import(
    config: &ScriptProjectConfig,
    repo_root: &Path,
    specifier: &str,
) -> ScriptImportResolution {
    if let Some(base_dir) = &config.base_url_dir
        && let Some(path) = resolve_script_module_path(Some(base_dir.as_path()), specifier)
    {
        return if path.starts_with(repo_root) {
            ScriptImportResolution::Resolved(path)
        } else {
            ScriptImportResolution::ExternalOrUnknown
        };
    }

    for rule in &config.paths {
        let Some(star) = match_path_pattern(&rule.pattern, specifier) else {
            continue;
        };

        for target in &rule.targets {
            let replaced = target.replace('*', star.as_deref().unwrap_or_default());
            let base_dir = config
                .base_url_dir
                .as_ref()
                .or(config.config_dir.as_ref())
                .map(PathBuf::as_path);
            if let Some(path) = resolve_script_module_path(base_dir, &replaced)
                && path.starts_with(repo_root)
            {
                return ScriptImportResolution::Resolved(path);
            }
        }

        return ScriptImportResolution::UnresolvedLocal;
    }

    ScriptImportResolution::ExternalOrUnknown
}

fn match_path_pattern(pattern: &str, specifier: &str) -> Option<Option<String>> {
    match pattern.split_once('*') {
        Some((prefix, suffix)) => specifier
            .strip_prefix(prefix)
            .and_then(|rest| rest.strip_suffix(suffix))
            .map(|value| Some(value.to_string())),
        None => (pattern == specifier).then_some(None),
    }
}

fn resolve_script_module_path(base_dir: Option<&Path>, specifier: &str) -> Option<PathBuf> {
    let base_dir = base_dir?;
    let mut candidate = if Path::new(specifier).is_absolute() {
        PathBuf::from(specifier)
    } else {
        base_dir.join(specifier)
    };

    if let Some(path) = resolve_script_candidate(&candidate) {
        return Some(path);
    }

    if candidate.extension().is_none() {
        for extension in [
            "ts", "tsx", "js", "jsx", "mts", "cts", "mjs", "cjs", "d.ts", "json",
        ] {
            let path = if extension == "d.ts" {
                candidate.with_extension("d.ts")
            } else {
                candidate.with_extension(extension)
            };
            if let Some(path) = resolve_script_candidate(&path) {
                return Some(path);
            }
        }
    }

    candidate.push("index");
    for extension in ["ts", "tsx", "js", "jsx", "mts", "cts", "mjs", "cjs", "d.ts"] {
        let path = if extension == "d.ts" {
            candidate.with_extension("d.ts")
        } else {
            candidate.with_extension(extension)
        };
        if let Some(path) = resolve_script_candidate(&path) {
            return Some(path);
        }
    }

    None
}

fn resolve_script_candidate(path: &Path) -> Option<PathBuf> {
    path.exists().then(|| path.to_path_buf())
}

fn script_syntax(target_path: &Path) -> Syntax {
    let extension = target_path
        .extension()
        .and_then(|value| value.to_str())
        .unwrap_or_default()
        .to_ascii_lowercase();
    match extension.as_str() {
        "ts" | "tsx" | "mts" | "cts" => Syntax::Typescript(TsSyntax {
            tsx: matches!(extension.as_str(), "tsx"),
            dts: target_path
                .file_name()
                .and_then(|value| value.to_str())
                .is_some_and(|name| name.ends_with(".d.ts")),
            ..Default::default()
        }),
        _ => Syntax::Es(EsSyntax {
            jsx: matches!(extension.as_str(), "jsx"),
            ..Default::default()
        }),
    }
}

#[derive(Default)]
struct ScriptImportCollector {
    imports: Vec<ScriptImportRef>,
}

impl Visit for ScriptImportCollector {
    noop_visit_type!();

    fn visit_module_decl(&mut self, node: &ModuleDecl) {
        match node {
            ModuleDecl::Import(import_decl) => self.imports.push(ScriptImportRef {
                specifier: script_string_value(import_decl.src.as_ref()),
                raw: format!("import {}", script_string_value(import_decl.src.as_ref())),
            }),
            ModuleDecl::ExportNamed(export_named) => {
                if let Some(src) = &export_named.src {
                    let specifier = script_string_value(src.as_ref());
                    self.imports.push(ScriptImportRef {
                        raw: format!("export {specifier}"),
                        specifier,
                    });
                }
            }
            ModuleDecl::ExportAll(export_all) => {
                let specifier = script_string_value(export_all.src.as_ref());
                self.imports.push(ScriptImportRef {
                    raw: format!("export * {specifier}"),
                    specifier,
                });
            }
            ModuleDecl::TsImportEquals(import_equals) => {
                if let TsModuleRef::TsExternalModuleRef(external_ref) = &import_equals.module_ref {
                    let specifier = script_string_value(&external_ref.expr);
                    self.imports.push(ScriptImportRef {
                        raw: format!("import = {specifier}"),
                        specifier,
                    });
                }
            }
            _ => {}
        }
        node.visit_children_with(self);
    }

    fn visit_call_expr(&mut self, node: &swc_ecma_ast::CallExpr) {
        match &node.callee {
            Callee::Expr(expr) => {
                if is_require_ident(expr.as_ref())
                    && let Some(specifier) = first_string_arg(&node.args)
                {
                    self.imports.push(ScriptImportRef {
                        raw: format!("require({specifier})"),
                        specifier,
                    });
                }
            }
            Callee::Import(_) => {
                if let Some(specifier) = first_string_arg(&node.args) {
                    self.imports.push(ScriptImportRef {
                        raw: format!("import({specifier})"),
                        specifier,
                    });
                }
            }
            _ => {}
        }

        node.visit_children_with(self);
    }
}

#[derive(Default)]
struct ScriptCallCollector {
    call_roots: BTreeSet<String>,
}

impl Visit for ScriptCallCollector {
    noop_visit_type!();

    fn visit_call_expr(&mut self, node: &swc_ecma_ast::CallExpr) {
        if let Some(root) = script_call_root_from_callee(&node.callee) {
            self.call_roots.insert(root);
        }
        node.visit_children_with(self);
    }

    fn visit_new_expr(&mut self, node: &NewExpr) {
        if let Some(root) = script_call_root_from_expr(node.callee.as_ref()) {
            self.call_roots.insert(root);
        }
        node.visit_children_with(self);
    }
}

fn collect_script_call_roots<T>(node: &T) -> BTreeSet<String>
where
    T: VisitWith<ScriptCallCollector>,
{
    let mut collector = ScriptCallCollector::default();
    node.visit_with(&mut collector);
    collector.call_roots
}

fn script_call_root_from_callee(callee: &Callee) -> Option<String> {
    match callee {
        Callee::Expr(expr) => script_call_root_from_expr(expr.as_ref()),
        Callee::Super(_) => Some("super".to_string()),
        Callee::Import(_) => Some("import".to_string()),
    }
}

fn script_call_root_from_expr(expr: &Expr) -> Option<String> {
    match expr {
        Expr::Ident(ident) => Some(ident.sym.to_string()),
        Expr::Member(member) => script_member_root(member),
        Expr::Call(call) => script_call_root_from_callee(&call.callee),
        Expr::New(new_expr) => script_call_root_from_expr(new_expr.callee.as_ref()),
        Expr::Paren(paren) => script_call_root_from_expr(paren.expr.as_ref()),
        Expr::TsAs(expr) => script_call_root_from_expr(expr.expr.as_ref()),
        Expr::TsTypeAssertion(expr) => script_call_root_from_expr(expr.expr.as_ref()),
        Expr::TsNonNull(expr) => script_call_root_from_expr(expr.expr.as_ref()),
        Expr::TsConstAssertion(expr) => script_call_root_from_expr(expr.expr.as_ref()),
        Expr::This(_) => Some("this".to_string()),
        _ => None,
    }
}

fn script_member_root(member: &MemberExpr) -> Option<String> {
    let base = script_call_root_from_expr(member.obj.as_ref())?;
    match &member.prop {
        MemberProp::Ident(ident) => Some(format!("{base}.{}", ident.sym)),
        MemberProp::Computed(computed) => match computed.expr.as_ref() {
            Expr::Lit(Lit::Str(value)) => Some(format!("{base}.{}", script_string_value(value))),
            _ => Some(base),
        },
        MemberProp::PrivateName(private_name) => Some(format!("{base}.{}", private_name.name)),
    }
}

fn binding_name(pattern: &Pat) -> Option<String> {
    match pattern {
        Pat::Ident(binding) => Some(binding.id.sym.to_string()),
        _ => None,
    }
}

fn ts_module_call_roots(module_decl: &swc_ecma_ast::TsModuleDecl) -> BTreeSet<String> {
    match &module_decl.body {
        Some(swc_ecma_ast::TsNamespaceBody::TsModuleBlock(block)) => {
            collect_script_call_roots(block)
        }
        Some(swc_ecma_ast::TsNamespaceBody::TsNamespaceDecl(namespace)) => {
            collect_script_call_roots(namespace.body.as_ref())
        }
        None => BTreeSet::new(),
    }
}

fn ts_module_name(name: &swc_ecma_ast::TsModuleName) -> String {
    match name {
        swc_ecma_ast::TsModuleName::Ident(ident) => ident.sym.to_string(),
        swc_ecma_ast::TsModuleName::Str(value) => script_string_value(value),
    }
}

fn script_string_value(value: &swc_ecma_ast::Str) -> String {
    value.value.to_string_lossy().into_owned()
}

fn first_string_arg(args: &[ExprOrSpread]) -> Option<String> {
    let first = args.first()?;
    match first.expr.as_ref() {
        Expr::Lit(Lit::Str(value)) => Some(script_string_value(value)),
        _ => None,
    }
}

fn is_require_ident(expr: &Expr) -> bool {
    matches!(expr, Expr::Ident(ident) if ident.sym == *"require")
}

fn normalize_path(path: &Path) -> String {
    path.to_string_lossy().replace('\\', "/")
}
