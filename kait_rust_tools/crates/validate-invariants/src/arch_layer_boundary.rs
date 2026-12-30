use std::collections::BTreeSet;

use validate_core::{FailureSpec, Invariant, InvariantOutcome, RunContext};
use validate_schema::{EvidenceMode, GateBand, Severity};

use crate::analysis::{analyze_call_graph, language_label};
use crate::owner_map::{
    OwnerKind, classify_declared_owner, collect_owner_set, has_forbidden_owner_pair,
};

#[derive(Debug, Default, Clone)]
pub struct ArchLayerBoundaryInvariant;

impl Invariant for ArchLayerBoundaryInvariant {
    fn id(&self) -> &'static str {
        "arch.layer_boundary"
    }

    fn gate(&self) -> GateBand {
        GateBand::StructuralTruth
    }

    fn rank(&self) -> u16 {
        70
    }

    fn evaluate(&self, ctx: &RunContext) -> InvariantOutcome {
        if !ctx.facts.is_file {
            return InvariantOutcome::skip(
                self.id(),
                self.gate(),
                self.rank(),
                "Layer boundary currently applies to file targets only",
            );
        }

        let declared_owner = classify_declared_owner(&ctx.facts.target_path);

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
                    "Owner-map boundary validation currently has strict precision only for Python, Rust, and JS/TS call graphs",
                );
                outcome.confidence = 0.58;
                outcome.evidence_mode = EvidenceMode::Degraded;
                outcome.warnings.push(format!(
                    "{language} layer-boundary validation still needs a call-graph backend"
                ));
                return outcome;
            }
            Err(_) => {
                return InvariantOutcome::skip(
                    self.id(),
                    self.gate(),
                    self.rank(),
                    "Owner-map boundary check skipped because syntax parsing failed; syntax gate owns parseability",
                );
            }
        };

        if call_graph.module_roots.is_empty() && call_graph.units.is_empty() {
            let mut outcome = InvariantOutcome::pass(
                self.id(),
                self.gate(),
                self.rank(),
                "Owner-map boundary check did not prove a leak",
            );
            outcome.confidence = 0.68;
            outcome.evidence_mode = EvidenceMode::Degraded;
            outcome.warnings.push(format!(
                "{language} layer-boundary backend produced too little call-root signal"
            ));
            return outcome;
        }

        let mut observed_owners: BTreeSet<_> = collect_owner_set(call_graph.module_roots.iter());
        for unit in &call_graph.units {
            observed_owners.extend(collect_owner_set(unit.call_roots.iter()));
        }

        if violates_declared_owner(declared_owner, &observed_owners)
            || has_forbidden_owner_pair(&observed_owners)
        {
            let mut outcome = InvariantOutcome::fail(
                self.id(),
                self.gate(),
                self.rank(),
                FailureSpec {
                    severity: Severity::Strong,
                    confidence: 0.90,
                    evidence_mode: EvidenceMode::Strict,
                },
                format!(
                    "Owner-map boundary leak detected: declared={} observed={}",
                    declared_owner
                        .map(|owner| owner.as_str())
                        .unwrap_or("unknown"),
                    observed_owners
                        .iter()
                        .map(|owner| owner.as_str())
                        .collect::<Vec<_>>()
                        .join(", ")
                ),
                "Re-home the leaked concern back behind the owning architectural layer before broader refactors.",
            );
            outcome
                .proof_obligations
                .push("owner_layer_rehome_plan".to_string());
            outcome.touched_owners = observed_owners
                .iter()
                .map(|owner| owner.as_str().to_string())
                .collect();
            outcome.estimated_blast_radius = Some("cross_layer_rehome".to_string());
            return outcome;
        }

        if let Some(owner) = declared_owner
            && (observed_owners.is_empty()
                || (observed_owners.len() == 1 && observed_owners.contains(&owner)))
        {
            return InvariantOutcome::pass(
                self.id(),
                self.gate(),
                self.rank(),
                format!(
                    "Owner-map boundary remains coherent with declared owner: {}",
                    owner.as_str()
                ),
            );
        }

        let mut outcome = InvariantOutcome::pass(
            self.id(),
            self.gate(),
            self.rank(),
            "Owner-map boundary check did not prove a leak",
        );
        outcome.confidence = 0.68;
        outcome.evidence_mode = EvidenceMode::Degraded;
        if observed_owners.is_empty() {
            outcome.warnings.push(
                format!(
                    "{language} layer-boundary backend had too little call-root signal to prove cross-layer leakage"
                ),
            );
        }
        outcome
    }
}

fn violates_declared_owner(declared: Option<OwnerKind>, observed: &BTreeSet<OwnerKind>) -> bool {
    match declared {
        Some(OwnerKind::EntryTransport) => {
            observed.contains(&OwnerKind::Persistence)
                || observed.contains(&OwnerKind::DirectProvider)
        }
        Some(OwnerKind::BindingViewport) => observed.contains(&OwnerKind::Persistence),
        Some(OwnerKind::StudioChat) => observed.contains(&OwnerKind::Persistence),
        Some(OwnerKind::DirectProvider) => observed.contains(&OwnerKind::EntryTransport),
        _ => false,
    }
}
