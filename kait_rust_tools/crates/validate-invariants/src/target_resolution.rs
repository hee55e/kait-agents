use validate_core::{FailureSpec, Invariant, InvariantOutcome, RunContext};
use validate_schema::{EvidenceMode, GateBand, Severity};

#[derive(Debug, Default, Clone)]
pub struct TargetResolutionInvariant;

impl Invariant for TargetResolutionInvariant {
    fn id(&self) -> &'static str {
        "target.resolution"
    }

    fn gate(&self) -> GateBand {
        GateBand::SafetyFloor
    }

    fn rank(&self) -> u16 {
        5
    }

    fn evaluate(&self, ctx: &RunContext) -> InvariantOutcome {
        if !ctx.facts.exists {
            return InvariantOutcome::fail(
                self.id(),
                self.gate(),
                self.rank(),
                FailureSpec {
                    severity: Severity::Hard,
                    confidence: 0.99,
                    evidence_mode: EvidenceMode::Strict,
                },
                format!("Target does not exist: {}", ctx.facts.target_path.display()),
                "Fix the path or create the file target before validation.",
            );
        }

        if ctx.facts.is_dir {
            return InvariantOutcome::fail(
                self.id(),
                self.gate(),
                self.rank(),
                FailureSpec {
                    severity: Severity::Hard,
                    confidence: 0.99,
                    evidence_mode: EvidenceMode::Strict,
                },
                format!(
                    "Directory targets are not supported yet: {}",
                    ctx.facts.target_path.display()
                ),
                "Pass a file target. Directory-wide validation is not implemented yet.",
            );
        }

        InvariantOutcome::pass(
            self.id(),
            self.gate(),
            self.rank(),
            "Target resolved to a file",
        )
    }
}
