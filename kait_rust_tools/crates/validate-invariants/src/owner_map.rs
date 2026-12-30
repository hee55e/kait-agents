use std::collections::BTreeSet;
use std::path::Path;

#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub enum OwnerKind {
    EntryTransport,
    BindingViewport,
    Orchestration,
    ExecutionUnit,
    Session,
    Persistence,
    DirectProvider,
    ToolRuntime,
    StudioChat,
    Serialization,
}

impl OwnerKind {
    pub fn as_str(self) -> &'static str {
        match self {
            OwnerKind::EntryTransport => "entry_transport",
            OwnerKind::BindingViewport => "binding_viewport",
            OwnerKind::Orchestration => "orchestration",
            OwnerKind::ExecutionUnit => "execution_unit",
            OwnerKind::Session => "session",
            OwnerKind::Persistence => "persistence",
            OwnerKind::DirectProvider => "direct_provider",
            OwnerKind::ToolRuntime => "tool_runtime",
            OwnerKind::StudioChat => "studio_chat",
            OwnerKind::Serialization => "serialization",
        }
    }
}

#[derive(Debug, Clone, Copy)]
enum StringMatchKind {
    Exact,
    Prefix,
    PathContains,
}

#[derive(Debug, Clone, Copy)]
struct OwnerRule {
    match_kind: StringMatchKind,
    pattern: &'static str,
    owner: OwnerKind,
}

impl OwnerRule {
    fn matches(self, candidate: &str) -> bool {
        match self.match_kind {
            StringMatchKind::Exact => candidate == self.pattern,
            StringMatchKind::Prefix => candidate.starts_with(self.pattern),
            StringMatchKind::PathContains => candidate.contains(self.pattern),
        }
    }
}

include!(concat!(env!("OUT_DIR"), "/generated_owner_map.rs"));

pub fn classify_declared_owner(path: &Path) -> Option<OwnerKind> {
    let normalized = normalize_path(path);
    match_owner_rule(DECLARED_OWNER_RULES, &normalized)
}

pub fn classify_call_root(root: &str) -> Option<OwnerKind> {
    let normalized = root.to_ascii_lowercase();
    match_owner_rule(CALL_ROOT_RULES, &normalized)
}

pub fn collect_owner_set<I>(roots: I) -> BTreeSet<OwnerKind>
where
    I: IntoIterator,
    I::Item: AsRef<str>,
{
    roots
        .into_iter()
        .filter_map(|root| classify_call_root(root.as_ref()))
        .collect()
}

pub fn has_forbidden_owner_pair(owners: &BTreeSet<OwnerKind>) -> bool {
    FORBIDDEN_OWNER_PAIRS
        .iter()
        .any(|(left, right)| owners.contains(left) && owners.contains(right))
}

pub fn normalize_path(path: &Path) -> String {
    path.to_string_lossy()
        .replace('\\', "/")
        .to_ascii_lowercase()
}

fn match_owner_rule(rules: &[OwnerRule], candidate: &str) -> Option<OwnerKind> {
    rules
        .iter()
        .find(|rule| rule.matches(candidate))
        .map(|rule| rule.owner)
}

#[cfg(test)]
mod tests {
    use super::{OwnerKind, classify_call_root, classify_declared_owner, has_forbidden_owner_pair};
    use std::collections::BTreeSet;
    use std::path::Path;

    #[test]
    fn declared_owner_comes_from_generated_manifest_rules() {
        let owner = classify_declared_owner(Path::new(
            "D:/workspace/kait/kait_os_main/tools/handlers/cli/cli_handler.py",
        ));
        assert_eq!(owner, Some(OwnerKind::ToolRuntime));
    }

    #[test]
    fn call_root_comes_from_generated_manifest_rules() {
        assert_eq!(
            classify_call_root("ExecutionJournalWriter.save"),
            Some(OwnerKind::Persistence)
        );
        assert_eq!(
            classify_call_root("ToolExecutorService.execute"),
            Some(OwnerKind::ToolRuntime)
        );
    }

    #[test]
    fn forbidden_pairs_come_from_generated_manifest_rules() {
        let mut owners = BTreeSet::new();
        owners.insert(OwnerKind::EntryTransport);
        owners.insert(OwnerKind::Persistence);
        assert!(has_forbidden_owner_pair(&owners));
    }
}
