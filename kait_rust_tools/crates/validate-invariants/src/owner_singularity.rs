use std::collections::BTreeSet;

use validate_core::{FailureSpec, Invariant, InvariantOutcome, RunContext};
use validate_schema::{EvidenceMode, GateBand, Severity};

use crate::analysis::{analyze_call_graph, language_label};
use crate::owner_map::collect_owner_set;

#[derive(Debug, Default, Clone)]
pub struct OwnerSingularityInvariant;

impl Invariant for OwnerSingularityInvariant {
    fn id(&self) -> &'static str {
        "owner.singularity"
    }

    fn gate(&self) -> GateBand {
        GateBand::StructuralTruth
    }

    fn rank(&self) -> u16 {
        60
    }

    fn evaluate(&self, ctx: &RunContext) -> InvariantOutcome {
        if !ctx.facts.is_file {
            return InvariantOutcome::skip(
                self.id(),
                self.gate(),
                self.rank(),
                "Owner singularity currently applies to file targets only",
            );
        }

        let text = ctx.facts.content.as_deref().unwrap_or_default();
        let language = language_label(&ctx.facts.language);
        let call_graph = match analyze_call_graph(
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
                    "Call-graph owner singularity currently has strict precision only for Python, Rust, and JS/TS",
                );
                outcome.confidence = 0.55;
                outcome.evidence_mode = EvidenceMode::Degraded;
                outcome.warnings.push(format!(
                    "{language} owner singularity still needs a symbol/call graph backend"
                ));
                return outcome;
            }
            Err(_) => {
                return InvariantOutcome::skip(
                    self.id(),
                    self.gate(),
                    self.rank(),
                    "Call graph skipped because syntax parsing failed; syntax gate owns parseability",
                );
            }
        };

        if call_graph.module_roots.is_empty() && call_graph.units.is_empty() {
            let mut outcome = InvariantOutcome::pass(
                self.id(),
                self.gate(),
                self.rank(),
                "Call graph did not expose enough owner signal to prove multi-owner mixing",
            );
            outcome.confidence = 0.65;
            outcome.evidence_mode = EvidenceMode::Degraded;
            outcome.warnings.push(format!(
                "{language} owner singularity backend produced too little call-root signal"
            ));
            return outcome;
        }

        let mut unit_owner_sets = Vec::new();
        let mut file_owner_union: BTreeSet<_> = collect_owner_set(call_graph.module_roots.iter());
        let mut mixed_units = Vec::new();

        for unit in &call_graph.units {
            let owners = collect_owner_set(unit.call_roots.iter());
            if owners.len() >= 2 {
                mixed_units.push(format!(
                    "{}({}): {}",
                    unit.name,
                    unit.kind,
                    owners
                        .iter()
                        .map(|owner| owner.as_str())
                        .collect::<Vec<_>>()
                        .join(", ")
                ));
            }
            file_owner_union.extend(owners.iter().copied());
            if !owners.is_empty() {
                unit_owner_sets.push((unit.name.clone(), owners));
            }
        }

        if !mixed_units.is_empty() {
            let mut outcome = InvariantOutcome::fail(
                self.id(),
                self.gate(),
                self.rank(),
                FailureSpec {
                    severity: Severity::Strong,
                    confidence: 0.92,
                    evidence_mode: EvidenceMode::Strict,
                },
                format!(
                    "Top-level call graph mixes multiple owners inside one or more units: {}",
                    mixed_units.join(" | ")
                ),
                "Do not split blindly. First isolate a clean owner seam per top-level unit.",
            );
            outcome
                .proof_obligations
                .push("owner_based_split_plan".to_string());
            outcome.touched_owners = file_owner_union
                .iter()
                .map(|owner| owner.as_str().to_string())
                .collect();
            outcome.estimated_blast_radius = Some("multi_unit_refactor".to_string());
            return outcome;
        }

        if file_owner_union.len() >= 2 && unit_owner_sets.len() >= 2 {
            let mut outcome = InvariantOutcome::fail(
                self.id(),
                self.gate(),
                self.rank(),
                FailureSpec {
                    severity: Severity::Strong,
                    confidence: 0.87,
                    evidence_mode: EvidenceMode::Strict,
                },
                format!(
                    "Different top-level units map to different owners: {}",
                    file_owner_union
                        .iter()
                        .map(|owner| owner.as_str())
                        .collect::<Vec<_>>()
                        .join(", ")
                ),
                "Prepare an owner-aware extraction plan instead of treating this file as one coherent responsibility.",
            );
            outcome
                .proof_obligations
                .push("owner_based_split_plan".to_string());
            outcome.touched_owners = file_owner_union
                .iter()
                .map(|owner| owner.as_str().to_string())
                .collect();
            outcome.estimated_blast_radius = Some("multi_unit_refactor".to_string());
            return outcome;
        }

        if file_owner_union.len() == 1 {
            return InvariantOutcome::pass(
                self.id(),
                self.gate(),
                self.rank(),
                format!(
                    "Call graph remains owner-coherent: {}",
                    file_owner_union
                        .iter()
                        .next()
                        .map(|owner| owner.as_str())
                        .unwrap_or("unknown")
                ),
            );
        }

        let mut outcome = InvariantOutcome::pass(
            self.id(),
            self.gate(),
            self.rank(),
            "Call graph did not expose enough owner signal to prove multi-owner mixing",
        );
        outcome.confidence = 0.65;
        outcome.evidence_mode = EvidenceMode::Degraded;
        outcome.warnings.push(
            format!(
                "{language} owner singularity backend had too little call-root signal to prove multi-owner mixing"
            ),
        );
        outcome
    }
}
