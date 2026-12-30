use validate_core::{FailureSpec, Invariant, InvariantOutcome, RunContext};
use validate_schema::{EvidenceMode, GateBand, Severity};

use crate::analysis::{build_import_graph, language_label};

#[derive(Debug, Default, Clone)]
pub struct ReferenceResolutionInvariant;

impl Invariant for ReferenceResolutionInvariant {
    fn id(&self) -> &'static str {
        "refs.resolution"
    }

    fn gate(&self) -> GateBand {
        GateBand::SafetyFloor
    }

    fn rank(&self) -> u16 {
        20
    }

    fn evaluate(&self, ctx: &RunContext) -> InvariantOutcome {
        if !ctx.facts.is_file {
            return InvariantOutcome::skip(
                self.id(),
                self.gate(),
                self.rank(),
                "Reference resolution currently applies to file targets only",
            );
        }

        let text = ctx.facts.content.as_deref().unwrap_or_default();
        let language = language_label(&ctx.facts.language);
        let graph = match build_import_graph(
            &ctx.facts.language,
            &ctx.request.repo_root,
            &ctx.facts.target_path,
            text,
        ) {
            Ok(Some(graph)) => graph,
            Ok(None) => {
                let mut outcome = InvariantOutcome::pass(
                    self.id(),
                    self.gate(),
                    self.rank(),
                    "No language-specific import graph is wired yet; passing conservatively",
                );
                outcome.confidence = 0.50;
                outcome.evidence_mode = EvidenceMode::Degraded;
                outcome.warnings.push(format!(
                    "Reference resolution currently has import-graph precision only for Python, Rust, and JS/TS; {language} is still degraded",
                ));
                return outcome;
            }
            Err(_) => {
                return InvariantOutcome::skip(
                    self.id(),
                    self.gate(),
                    self.rank(),
                    "Import graph skipped because syntax parsing failed; syntax gate owns parseability",
                );
            }
        };

        if graph.unresolved_edges.is_empty() && graph.checked_local_edges == 0 {
            let mut outcome = InvariantOutcome::pass(
                self.id(),
                self.gate(),
                self.rank(),
                format!("No repo-local {language} import edges required checking"),
            );
            outcome.confidence = 0.80;
            outcome.evidence_mode = EvidenceMode::Degraded;
            outcome.warnings.extend(graph.warnings);
            return outcome;
        }

        if !graph.unresolved_edges.is_empty() {
            let first = graph
                .unresolved_edges
                .first()
                .cloned()
                .unwrap_or_else(|| "unknown import edge".to_string());
            let mut outcome = InvariantOutcome::fail(
                self.id(),
                self.gate(),
                self.rank(),
                FailureSpec {
                    severity: Severity::Hard,
                    confidence: 0.95,
                    evidence_mode: EvidenceMode::Strict,
                },
                format!("Unresolved repo-local import edge: {first}"),
                "Repair local import graph integrity before structural relocation.",
            );
            outcome
                .proof_obligations
                .push("import_resolution_pass".to_string());
            outcome.warnings.extend(graph.warnings);
            return outcome;
        }

        let mut outcome = InvariantOutcome::pass(
            self.id(),
            self.gate(),
            self.rank(),
            format!(
                "Resolved {} repo-local {language} import edge(s) via AST-backed import graph",
                graph.checked_local_edges,
            ),
        );
        outcome.warnings.extend(graph.warnings);
        outcome
    }
}
