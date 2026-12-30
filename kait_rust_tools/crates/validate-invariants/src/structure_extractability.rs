use validate_core::{FailureSpec, Invariant, InvariantOutcome, RunContext};
use validate_schema::{EvidenceMode, GateBand, Severity};

use crate::analysis::{analyze_structure, language_label};

#[derive(Debug, Default, Clone)]
pub struct StructureExtractabilityInvariant;

impl Invariant for StructureExtractabilityInvariant {
    fn id(&self) -> &'static str {
        "structure.extractability"
    }

    fn gate(&self) -> GateBand {
        GateBand::DebtProof
    }

    fn rank(&self) -> u16 {
        80
    }

    fn evaluate(&self, ctx: &RunContext) -> InvariantOutcome {
        if !ctx.facts.is_file {
            return InvariantOutcome::skip(
                self.id(),
                self.gate(),
                self.rank(),
                "Extractability currently applies to file targets only",
            );
        }

        let line_count = ctx.facts.line_count.unwrap_or(0);
        if line_count < 80 {
            let mut outcome = InvariantOutcome::pass(
                self.id(),
                self.gate(),
                self.rank(),
                "File is small enough that forced extraction is not currently pressured",
            );
            outcome.confidence = 0.80;
            outcome.evidence_mode = EvidenceMode::Degraded;
            return outcome;
        }

        let text = ctx.facts.content.as_deref().unwrap_or_default();
        let language = language_label(&ctx.facts.language);
        if let Ok(Some(facts)) =
            analyze_structure(&ctx.facts.language, &ctx.facts.target_path, text)
        {
            if facts.top_level_defs >= 2 {
                return InvariantOutcome::pass(
                    self.id(),
                    self.gate(),
                    self.rank(),
                    format!(
                        "Extractable seams are visible: {} top-level defs",
                        facts.top_level_defs
                    ),
                );
            }

            if line_count >= 120 && facts.top_level_defs <= 1 && facts.top_level_statements >= 20 {
                let mut outcome = InvariantOutcome::fail(
                    self.id(),
                    self.gate(),
                    self.rank(),
                    FailureSpec {
                        severity: Severity::Strong,
                        confidence: 0.88,
                        evidence_mode: EvidenceMode::Strict,
                    },
                    format!(
                        "Large {language} file lacks enough explicit extraction seams for safe structural splitting"
                    ),
                    "Introduce or isolate stable top-level seams before attempting a structural split.",
                );
                outcome
                    .proof_obligations
                    .push("introduce_extraction_seams".to_string());
                return outcome;
            }
        }

        if line_count >= 250 {
            let mut outcome = InvariantOutcome::fail(
                self.id(),
                self.gate(),
                self.rank(),
                FailureSpec {
                    severity: Severity::Strong,
                    confidence: 0.75,
                    evidence_mode: EvidenceMode::Degraded,
                },
                "File is large and current heuristics do not yet prove a safe extraction seam",
                "Map explicit extraction seams before auto-splitting a large file.",
            );
            outcome
                .proof_obligations
                .push("introduce_extraction_seams".to_string());
            outcome
        } else {
            let mut outcome = InvariantOutcome::pass(
                self.id(),
                self.gate(),
                self.rank(),
                "No extractability blocker is currently proven",
            );
            outcome.confidence = 0.72;
            outcome.evidence_mode = EvidenceMode::Degraded;
            outcome
        }
    }
}
