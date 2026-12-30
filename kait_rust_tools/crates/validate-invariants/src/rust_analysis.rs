use std::collections::{BTreeSet, HashMap, HashSet};
use std::fs;
use std::path::{Path, PathBuf};

use anyhow::Result;
use syn::visit::{self, Visit};
use syn::{
    Expr, ExprCall, ExprField, ExprMacro, ExprMethodCall, ExprParen, ExprPath, ExprReference, File,
    Item, ItemImpl, Member, Type, UseTree,
};

use crate::analysis::{CallGraph, ImportGraph, StructureFacts, TopLevelUnit};

#[derive(Debug, Clone, Default)]
struct RustModuleIndex {
    crate_name: String,
    root_modules: HashSet<String>,
    modules: HashSet<String>,
    file_to_module: HashMap<String, Vec<String>>,
}

#[derive(Debug, Clone)]
struct RustUseRef {
    anchor: RustImportAnchor,
    current_module: Vec<String>,
    path_segments: Vec<String>,
    raw: String,
    allow_parent_fallback: bool,
}

#[derive(Debug, Clone)]
struct RustModRef {
    current_module: Vec<String>,
    child_name: String,
    raw: String,
}

#[derive(Debug, Clone)]
enum RustImportAnchor {
    Crate,
    SelfModule,
    Super(usize),
    Absolute,
}

pub fn parse_rust_file(text: &str) -> Result<File> {
    Ok(syn::parse_file(text)?)
}

pub fn build_rust_import_graph(
    repo_root: &Path,
    target_path: &Path,
    text: &str,
) -> Result<ImportGraph> {
    let file = parse_rust_file(text)?;
    let mut graph = ImportGraph::default();

    let Some(index) = build_rust_module_index(repo_root, target_path) else {
        graph.warnings.push(
            "Rust file is outside a discovered Cargo module graph; import resolution degraded"
                .to_string(),
        );
        return Ok(graph);
    };

    let Some(file_module) = index
        .file_to_module
        .get(&normalize_path(target_path))
        .cloned()
    else {
        graph.warnings.push(
            "Rust target file is not wired into a discovered crate root; import resolution degraded"
                .to_string(),
        );
        return Ok(graph);
    };

    let mut use_refs = Vec::new();
    let mut mod_refs = Vec::new();
    collect_rust_import_refs(&file.items, &file_module, &mut use_refs, &mut mod_refs);

    for import in use_refs {
        let Some(first) = import.path_segments.first() else {
            continue;
        };
        let is_local_candidate = matches!(
            import.anchor,
            RustImportAnchor::Crate | RustImportAnchor::SelfModule | RustImportAnchor::Super(_)
        ) || first == &index.crate_name
            || index.root_modules.contains(first);

        if !is_local_candidate {
            graph.warnings.push(format!(
                "Skipped external/unknown Rust import edge: {}",
                import.raw
            ));
            continue;
        }

        graph.checked_local_edges += 1;
        match resolve_rust_use_ref(&index, &import) {
            Some(resolved) => graph.resolved_edges.push(resolved),
            None => graph.unresolved_edges.push(import.raw),
        }
    }

    for module_ref in mod_refs {
        graph.checked_local_edges += 1;
        match resolve_declared_module(&index, &module_ref) {
            Some(resolved) => graph.resolved_edges.push(resolved),
            None => graph.unresolved_edges.push(module_ref.raw),
        }
    }

    Ok(graph)
}

pub fn analyze_rust_structure(text: &str) -> Result<StructureFacts> {
    let file = parse_rust_file(text)?;
    let mut facts = StructureFacts::default();

    for item in &file.items {
        match item {
            Item::Fn(_) => {
                facts.top_level_functions += 1;
                facts.top_level_defs += 1;
            }
            Item::Struct(_)
            | Item::Enum(_)
            | Item::Trait(_)
            | Item::Type(_)
            | Item::Union(_)
            | Item::Impl(_)
            | Item::Mod(_) => {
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

pub fn analyze_rust_call_graph(text: &str) -> Result<CallGraph> {
    let file = parse_rust_file(text)?;
    let mut graph = CallGraph::default();

    for item in &file.items {
        match item {
            Item::Fn(item_fn) => {
                graph.units.push(TopLevelUnit {
                    name: item_fn.sig.ident.to_string(),
                    kind: "function".to_string(),
                    call_roots: collect_rust_call_roots(item_fn),
                });
            }
            Item::Impl(item_impl) => {
                graph.units.push(TopLevelUnit {
                    name: format!("impl {}", describe_impl_target(item_impl)),
                    kind: "impl".to_string(),
                    call_roots: collect_rust_call_roots(item_impl),
                });
            }
            Item::Mod(item_mod) => {
                let mut collector = RustCallCollector::default();
                if let Some((_, items)) = &item_mod.content {
                    for child in items {
                        collector.visit_item(child);
                    }
                    graph.units.push(TopLevelUnit {
                        name: item_mod.ident.to_string(),
                        kind: "module".to_string(),
                        call_roots: collector.call_roots,
                    });
                }
            }
            Item::Const(item_const) => {
                graph
                    .module_roots
                    .extend(collect_rust_call_roots(item_const.expr.as_ref()));
            }
            Item::Static(item_static) => {
                graph
                    .module_roots
                    .extend(collect_rust_call_roots(item_static.expr.as_ref()));
            }
            Item::Macro(item_macro) => {
                graph
                    .module_roots
                    .extend(collect_rust_macro_root(&item_macro.mac.path));
            }
            _ => {}
        }
    }

    Ok(graph)
}

fn build_rust_module_index(_repo_root: &Path, target_path: &Path) -> Option<RustModuleIndex> {
    let manifest_path = find_nearest_manifest(target_path)?;
    let package_root = manifest_path.parent()?;
    let manifest_text = fs::read_to_string(&manifest_path).ok()?;
    let manifest = manifest_text.parse::<toml::Table>().ok()?;
    let package_name = manifest
        .get("package")
        .and_then(|value| value.as_table())
        .and_then(|table| table.get("name"))
        .and_then(|value| value.as_str())
        .map(|name| name.replace('-', "_"))
        .unwrap_or_else(|| "crate".to_string());

    let mut roots = discover_rust_roots(package_root, &manifest);
    roots.sort();
    roots.dedup();

    let mut index = RustModuleIndex {
        crate_name: package_name,
        ..RustModuleIndex::default()
    };
    let mut visited = HashSet::new();

    for root in roots {
        if !root.exists() {
            continue;
        }

        let module_segments = root_module_segments(package_root, &root)?;
        register_module(&mut index, &root, &module_segments);

        let text = fs::read_to_string(&root).ok()?;
        let file = syn::parse_file(&text).ok()?;
        visited.insert(normalize_path(&root));
        traverse_rust_module_items(
            package_root,
            &root,
            &module_segments,
            &module_segments,
            &file.items,
            &mut index,
            &mut visited,
        );
    }

    index
        .file_to_module
        .contains_key(&normalize_path(target_path))
        .then_some(index)
}

fn discover_rust_roots(package_root: &Path, manifest: &toml::Table) -> Vec<PathBuf> {
    let mut roots = Vec::new();

    if let Some(lib) = manifest.get("lib").and_then(|value| value.as_table()) {
        if let Some(path) = lib.get("path").and_then(|value| value.as_str()) {
            roots.push(package_root.join(path));
        }
    } else {
        let default_lib = package_root.join("src").join("lib.rs");
        if default_lib.exists() {
            roots.push(default_lib);
        }
    }

    let default_main = package_root.join("src").join("main.rs");
    if default_main.exists() {
        roots.push(default_main);
    }

    roots.extend(explicit_manifest_paths(package_root, manifest, "bin"));
    roots.extend(explicit_manifest_paths(package_root, manifest, "test"));
    roots.extend(explicit_manifest_paths(package_root, manifest, "example"));
    roots.extend(explicit_manifest_paths(package_root, manifest, "bench"));

    roots.extend(discover_directory_roots(
        package_root.join("src").join("bin"),
    ));
    roots.extend(discover_directory_roots(package_root.join("tests")));
    roots.extend(discover_directory_roots(package_root.join("examples")));
    roots.extend(discover_directory_roots(package_root.join("benches")));

    roots
}

fn explicit_manifest_paths(
    package_root: &Path,
    manifest: &toml::Table,
    section: &str,
) -> Vec<PathBuf> {
    manifest
        .get(section)
        .and_then(|value| value.as_array())
        .into_iter()
        .flatten()
        .filter_map(|entry| entry.as_table())
        .filter_map(|table| table.get("path").and_then(|value| value.as_str()))
        .map(|path| package_root.join(path))
        .collect()
}

fn discover_directory_roots(directory: PathBuf) -> Vec<PathBuf> {
    if !directory.exists() {
        return Vec::new();
    }

    let mut roots = Vec::new();
    let entries = match fs::read_dir(directory) {
        Ok(entries) => entries,
        Err(_) => return roots,
    };

    for entry in entries.flatten() {
        let path = entry.path();
        if path.is_file() && path.extension().and_then(|value| value.to_str()) == Some("rs") {
            roots.push(path);
        }
    }

    roots
}

fn root_module_segments(package_root: &Path, root: &Path) -> Option<Vec<String>> {
    let relative = root.strip_prefix(package_root).ok()?;
    let parts: Vec<_> = relative
        .components()
        .filter_map(|component| component.as_os_str().to_str())
        .collect();

    match parts.as_slice() {
        ["src", "lib.rs"] | ["src", "main.rs"] => Some(Vec::new()),
        ["src", "bin", file] => Some(vec![file.strip_suffix(".rs")?.to_string()]),
        ["tests", file] => Some(vec![file.strip_suffix(".rs")?.to_string()]),
        ["examples", file] => Some(vec![file.strip_suffix(".rs")?.to_string()]),
        ["benches", file] => Some(vec![file.strip_suffix(".rs")?.to_string()]),
        _ => Some(Vec::new()),
    }
}

fn register_module(index: &mut RustModuleIndex, path: &Path, module_segments: &[String]) {
    index
        .file_to_module
        .insert(normalize_path(path), module_segments.to_vec());
    if let Some(root) = module_segments.first() {
        index.root_modules.insert(root.clone());
    }
    if !module_segments.is_empty() {
        index.modules.insert(join_segments(module_segments));
    }
}

fn traverse_rust_module_items(
    package_root: &Path,
    source_file: &Path,
    file_module_segments: &[String],
    current_module: &[String],
    items: &[Item],
    index: &mut RustModuleIndex,
    visited: &mut HashSet<String>,
) {
    for item in items {
        let Item::Mod(item_mod) = item else {
            continue;
        };

        let mut child_segments = current_module.to_vec();
        child_segments.push(item_mod.ident.to_string());

        if let Some(root) = child_segments.first() {
            index.root_modules.insert(root.clone());
        }
        index.modules.insert(join_segments(&child_segments));

        if let Some((_, nested_items)) = &item_mod.content {
            traverse_rust_module_items(
                package_root,
                source_file,
                file_module_segments,
                &child_segments,
                nested_items,
                index,
                visited,
            );
            continue;
        }

        let Some(child_file) = resolve_declared_module_file(
            package_root,
            source_file,
            file_module_segments,
            current_module,
            &item_mod.ident.to_string(),
        ) else {
            continue;
        };

        let normalized = normalize_path(&child_file);
        if !visited.insert(normalized) {
            continue;
        }

        let Ok(text) = fs::read_to_string(&child_file) else {
            continue;
        };
        let Ok(file) = syn::parse_file(&text) else {
            continue;
        };

        register_module(index, &child_file, &child_segments);
        traverse_rust_module_items(
            package_root,
            &child_file,
            &child_segments,
            &child_segments,
            &file.items,
            index,
            visited,
        );
    }
}

fn collect_rust_import_refs(
    items: &[Item],
    current_module: &[String],
    use_refs: &mut Vec<RustUseRef>,
    mod_refs: &mut Vec<RustModRef>,
) {
    for item in items {
        match item {
            Item::Use(item_use) => {
                flatten_use_tree(
                    &item_use.tree,
                    current_module,
                    &mut Vec::new(),
                    &mut None,
                    use_refs,
                );
            }
            Item::Mod(item_mod) => {
                if item_mod.content.is_none() {
                    mod_refs.push(RustModRef {
                        current_module: current_module.to_vec(),
                        child_name: item_mod.ident.to_string(),
                        raw: format!("mod {}", item_mod.ident),
                    });
                }

                if let Some((_, nested_items)) = &item_mod.content {
                    let mut child_module = current_module.to_vec();
                    child_module.push(item_mod.ident.to_string());
                    collect_rust_import_refs(nested_items, &child_module, use_refs, mod_refs);
                }
            }
            _ => {}
        }
    }
}

fn flatten_use_tree(
    tree: &UseTree,
    current_module: &[String],
    prefix: &mut Vec<String>,
    anchor: &mut Option<RustImportAnchor>,
    refs: &mut Vec<RustUseRef>,
) {
    match tree {
        UseTree::Path(path) => {
            let segment = path.ident.to_string();
            let previous_len = prefix.len();

            if anchor.is_none() {
                match segment.as_str() {
                    "crate" => *anchor = Some(RustImportAnchor::Crate),
                    "self" => *anchor = Some(RustImportAnchor::SelfModule),
                    "super" => *anchor = Some(RustImportAnchor::Super(1)),
                    _ => prefix.push(segment),
                }
            } else if matches!(anchor, Some(RustImportAnchor::Super(_))) && segment == "super" {
                if let Some(RustImportAnchor::Super(level)) = anchor {
                    *level += 1;
                }
            } else {
                prefix.push(segment);
            }

            flatten_use_tree(&path.tree, current_module, prefix, anchor, refs);
            prefix.truncate(previous_len);
        }
        UseTree::Name(name) => {
            let mut segments = prefix.clone();
            segments.push(name.ident.to_string());
            refs.push(RustUseRef {
                anchor: anchor.clone().unwrap_or(RustImportAnchor::Absolute),
                current_module: current_module.to_vec(),
                raw: format!("use {}", segments.join("::")),
                path_segments: segments,
                allow_parent_fallback: true,
            });
        }
        UseTree::Rename(rename) => {
            let mut segments = prefix.clone();
            segments.push(rename.ident.to_string());
            refs.push(RustUseRef {
                anchor: anchor.clone().unwrap_or(RustImportAnchor::Absolute),
                current_module: current_module.to_vec(),
                raw: format!("use {}", segments.join("::")),
                path_segments: segments,
                allow_parent_fallback: true,
            });
        }
        UseTree::Glob(_) => {
            refs.push(RustUseRef {
                anchor: anchor.clone().unwrap_or(RustImportAnchor::Absolute),
                current_module: current_module.to_vec(),
                raw: format!("use {}::*", prefix.join("::")),
                path_segments: prefix.clone(),
                allow_parent_fallback: false,
            });
        }
        UseTree::Group(group) => {
            for item in &group.items {
                flatten_use_tree(item, current_module, prefix, anchor, refs);
            }
        }
    }
}

fn resolve_rust_use_ref(index: &RustModuleIndex, import: &RustUseRef) -> Option<String> {
    let mut candidate = match &import.anchor {
        RustImportAnchor::Crate => Vec::new(),
        RustImportAnchor::SelfModule => import.current_module.clone(),
        RustImportAnchor::Super(level) => {
            if *level > import.current_module.len() {
                return None;
            }
            let mut module = import.current_module.clone();
            module.truncate(module.len() - level);
            module
        }
        RustImportAnchor::Absolute => {
            let first = import.path_segments.first()?;
            if first == &index.crate_name || index.root_modules.contains(first) {
                Vec::new()
            } else {
                return None;
            }
        }
    };

    let mut segments = import.path_segments.clone();
    if matches!(import.anchor, RustImportAnchor::Absolute)
        && segments
            .first()
            .is_some_and(|segment| segment == &index.crate_name)
    {
        segments.remove(0);
    }
    candidate.extend(segments);

    resolve_module_candidate(index, &candidate, import.allow_parent_fallback)
}

fn resolve_declared_module(index: &RustModuleIndex, module_ref: &RustModRef) -> Option<String> {
    let mut candidate = module_ref.current_module.clone();
    candidate.push(module_ref.child_name.clone());
    resolve_module_candidate(index, &candidate, false)
}

fn resolve_module_candidate(
    index: &RustModuleIndex,
    candidate: &[String],
    allow_parent_fallback: bool,
) -> Option<String> {
    if candidate.is_empty() {
        return Some(index.crate_name.clone());
    }

    let exact = join_segments(candidate);
    if index.modules.contains(&exact) {
        return Some(exact);
    }

    if !allow_parent_fallback {
        return None;
    }

    for len in (1..candidate.len()).rev() {
        let prefix = join_segments(&candidate[..len]);
        if index.modules.contains(&prefix) {
            return Some(prefix);
        }
    }

    None
}

fn resolve_declared_module_file(
    package_root: &Path,
    source_file: &Path,
    file_module_segments: &[String],
    current_module: &[String],
    child_name: &str,
) -> Option<PathBuf> {
    let module_dir = module_search_dir(source_file, file_module_segments, current_module)?;
    let child_rs = module_dir.join(format!("{child_name}.rs"));
    if child_rs.exists() {
        return Some(child_rs);
    }

    let child_mod_rs = module_dir.join(child_name).join("mod.rs");
    child_mod_rs.exists().then_some(child_mod_rs).or_else(|| {
        let relative = source_file.strip_prefix(package_root).ok()?;
        let _ = relative;
        None
    })
}

fn module_search_dir(
    source_file: &Path,
    file_module_segments: &[String],
    current_module: &[String],
) -> Option<PathBuf> {
    let mut base = if matches!(
        source_file.file_stem().and_then(|value| value.to_str()),
        Some("lib" | "main" | "mod")
    ) {
        source_file.parent()?.to_path_buf()
    } else {
        source_file
            .parent()?
            .join(source_file.file_stem()?.to_string_lossy().to_string())
    };

    let extra = current_module.strip_prefix(file_module_segments)?;
    for segment in extra {
        base.push(segment);
    }
    Some(base)
}

fn collect_rust_call_roots<T>(node: &T) -> BTreeSet<String>
where
    T: for<'ast> VisitWithRust<'ast>,
{
    let mut collector = RustCallCollector::default();
    node.visit_with(&mut collector);
    collector.call_roots
}

trait VisitWithRust<'ast> {
    fn visit_with<V: Visit<'ast>>(&'ast self, visitor: &mut V);
}

impl<'ast> VisitWithRust<'ast> for syn::ItemFn {
    fn visit_with<V: Visit<'ast>>(&'ast self, visitor: &mut V) {
        visitor.visit_item_fn(self);
    }
}

impl<'ast> VisitWithRust<'ast> for ItemImpl {
    fn visit_with<V: Visit<'ast>>(&'ast self, visitor: &mut V) {
        visitor.visit_item_impl(self);
    }
}

impl<'ast> VisitWithRust<'ast> for Expr {
    fn visit_with<V: Visit<'ast>>(&'ast self, visitor: &mut V) {
        visitor.visit_expr(self);
    }
}

#[derive(Default)]
struct RustCallCollector {
    call_roots: BTreeSet<String>,
}

impl<'ast> Visit<'ast> for RustCallCollector {
    fn visit_expr_call(&mut self, node: &'ast ExprCall) {
        if let Some(root) = rust_call_root_from_expr(node.func.as_ref()) {
            self.call_roots.insert(root);
        }
        visit::visit_expr_call(self, node);
    }

    fn visit_expr_method_call(&mut self, node: &'ast ExprMethodCall) {
        let root = rust_call_root_from_expr(node.receiver.as_ref())
            .map(|base| format!("{base}.{}", node.method))
            .unwrap_or_else(|| node.method.to_string());
        self.call_roots.insert(root);
        visit::visit_expr_method_call(self, node);
    }

    fn visit_expr_macro(&mut self, node: &'ast ExprMacro) {
        if let Some(root) = collect_rust_macro_root(&node.mac.path) {
            self.call_roots.insert(root);
        }
        visit::visit_expr_macro(self, node);
    }
}

fn rust_call_root_from_expr(expr: &Expr) -> Option<String> {
    match expr {
        Expr::Path(ExprPath { path, qself, .. }) => {
            if qself.is_some() {
                return None;
            }
            let segments = path
                .segments
                .iter()
                .map(|segment| segment.ident.to_string())
                .filter(|segment| !matches!(segment.as_str(), "crate" | "self" | "super"))
                .collect::<Vec<_>>();
            (!segments.is_empty()).then(|| segments.join("."))
        }
        Expr::Field(ExprField { base, member, .. }) => {
            let base = rust_call_root_from_expr(base.as_ref())?;
            Some(format!("{base}.{}", rust_member_name(member)))
        }
        Expr::MethodCall(method_call) => rust_call_root_from_expr(method_call.receiver.as_ref())
            .map(|base| format!("{base}.{}", method_call.method))
            .or_else(|| Some(method_call.method.to_string())),
        Expr::Call(call) => rust_call_root_from_expr(call.func.as_ref()),
        Expr::Reference(ExprReference { expr, .. }) => rust_call_root_from_expr(expr.as_ref()),
        Expr::Paren(ExprParen { expr, .. }) => rust_call_root_from_expr(expr.as_ref()),
        _ => None,
    }
}

fn rust_member_name(member: &Member) -> String {
    match member {
        Member::Named(ident) => ident.to_string(),
        Member::Unnamed(index) => index.index.to_string(),
    }
}

fn collect_rust_macro_root(path: &syn::Path) -> Option<String> {
    let segments = path
        .segments
        .iter()
        .map(|segment| segment.ident.to_string())
        .collect::<Vec<_>>();
    (!segments.is_empty()).then(|| segments.join("."))
}

fn describe_impl_target(item_impl: &ItemImpl) -> String {
    let self_ty = rust_type_name(item_impl.self_ty.as_ref());
    match &item_impl.trait_ {
        Some((_, trait_path, _)) => {
            let trait_name = trait_path
                .segments
                .iter()
                .map(|segment| segment.ident.to_string())
                .collect::<Vec<_>>()
                .join("::");
            format!("{trait_name} for {self_ty}")
        }
        None => self_ty,
    }
}

fn rust_type_name(ty: &Type) -> String {
    match ty {
        Type::Path(type_path) => type_path
            .path
            .segments
            .iter()
            .map(|segment| segment.ident.to_string())
            .collect::<Vec<_>>()
            .join("::"),
        Type::Reference(reference) => rust_type_name(reference.elem.as_ref()),
        Type::Ptr(pointer) => rust_type_name(pointer.elem.as_ref()),
        Type::Paren(paren) => rust_type_name(paren.elem.as_ref()),
        Type::Group(group) => rust_type_name(group.elem.as_ref()),
        _ => "unknown".to_string(),
    }
}

fn find_nearest_manifest(target_path: &Path) -> Option<PathBuf> {
    target_path
        .ancestors()
        .map(|dir| dir.join("Cargo.toml"))
        .find(|path| path.exists())
}

fn join_segments(segments: &[String]) -> String {
    segments.join("::")
}

fn normalize_path(path: &Path) -> String {
    path.to_string_lossy().replace('\\', "/")
}
