use validate_core::{FailureSpec, Invariant, InvariantOutcome, RunContext};
use validate_schema::{EvidenceMode, GateBand, Severity};

use crate::analysis::{analyze_structure, has_nearby_proof_anchor};

#[derive(Debug, Default, Clone)]
pub struct RefactorProofClosureInvariant;

impl Invariant for RefactorProofClosureInvariant {
    fn id(&self) -> &'static str {
        "refactor.proof_closure"
    }

    fn gate(&self) -> GateBand {
        GateBand::DebtProof
    }

    fn rank(&self) -> u16 {
        90
    }

    fn evaluate(&self, ctx: &RunContext) -> InvariantOutcome {
        if !ctx.facts.is_file {
            return InvariantOutcome::skip(
                self.id(),
                self.gate(),
                self.rank(),
                "Proof closure currently applies to file targets only",
            );
        }

        let line_count = ctx.facts.line_count.unwrap_or(0);
        if line_count < 80 {
            let mut outcome = InvariantOutcome::pass(
                self.id(),
                self.gate(),
                self.rank(),
                "Small file does not currently require dedicated proof anchors before cautious refactor",
            );
            outcome.confidence = 0.82;
            outcome.evidence_mode = EvidenceMode::Degraded;
            return outcome;
        }

        if has_nearby_proof_anchor(&ctx.request.repo_root, &ctx.facts.target_path) {
            return InvariantOutcome::pass(
                self.id(),
                self.gate(),
                self.rank(),
                "Nearby proof anchor exists (snapshot/test/golden evidence detected)",
            );
        }

        let text = ctx.facts.content.as_deref().unwrap_or_default();
        if let Ok(Some(facts)) =
            analyze_structure(&ctx.facts.language, &ctx.facts.target_path, text)
            && facts.top_level_defs >= 2
            && line_count < 180
        {
            let mut outcome = InvariantOutcome::warn(
                self.id(),
                self.gate(),
                self.rank(),
                0.72,
                EvidenceMode::Strict,
                "Refactor seams exist, but no nearby proof anchor was found",
                "Add a golden snapshot or targeted test before claiming auto-apply safety.",
            );
            outcome
                .proof_obligations
                .push("add_golden_or_targeted_test".to_string());
            return outcome;
        }

        let mut outcome = InvariantOutcome::fail(
            self.id(),
            self.gate(),
            self.rank(),
            FailureSpec {
                severity: Severity::Strong,
                confidence: 0.84,
                evidence_mode: EvidenceMode::Degraded,
            },
            "No nearby proof anchor closes the risk of an automated refactor",
            "Add or refresh a golden snapshot / targeted test before treating this refactor as safe to auto-apply.",
        );
        outcome
            .proof_obligations
            .push("add_golden_or_targeted_test".to_string());
        outcome
    }
}
