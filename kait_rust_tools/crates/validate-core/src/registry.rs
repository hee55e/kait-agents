use std::sync::Arc;

use validate_schema::{EvidenceMode, GateBand, OutcomeStatus, Severity};

use crate::engine::RunContext;

pub trait Invariant: Send + Sync {
    fn id(&self) -> &'static str;
    fn gate(&self) -> GateBand;
    fn rank(&self) -> u16;
    fn evaluate(&self, ctx: &RunContext) -> InvariantOutcome;
}

#[derive(Debug, Clone)]
pub struct InvariantOutcome {
    pub invariant_id: String,
    pub gate: GateBand,
    pub rank: u16,
    pub status: OutcomeStatus,
    pub severity: Severity,
    pub confidence: f32,
    pub evidence_mode: EvidenceMode,
    pub summary: String,
    pub hint: String,
    pub warnings: Vec<String>,
    pub proof_obligations: Vec<String>,
    pub touched_owners: Vec<String>,
    pub estimated_blast_radius: Option<String>,
}

#[derive(Debug, Clone)]
pub struct FailureSpec {
    pub severity: Severity,
    pub confidence: f32,
    pub evidence_mode: EvidenceMode,
}

impl InvariantOutcome {
    pub fn pass(
        invariant_id: impl Into<String>,
        gate: GateBand,
        rank: u16,
        summary: impl Into<String>,
    ) -> Self {
        Self {
            invariant_id: invariant_id.into(),
            gate,
            rank,
            status: OutcomeStatus::Pass,
            severity: Severity::Info,
            confidence: 0.95,
            evidence_mode: EvidenceMode::Strict,
            summary: summary.into(),
            hint: String::new(),
            warnings: Vec::new(),
            proof_obligations: Vec::new(),
            touched_owners: Vec::new(),
            estimated_blast_radius: None,
        }
    }

    pub fn fail(
        invariant_id: impl Into<String>,
        gate: GateBand,
        rank: u16,
        failure: FailureSpec,
        summary: impl Into<String>,
        hint: impl Into<String>,
    ) -> Self {
        Self {
            invariant_id: invariant_id.into(),
            gate,
            rank,
            status: OutcomeStatus::Fail,
            severity: failure.severity,
            confidence: failure.confidence,
            evidence_mode: failure.evidence_mode,
            summary: summary.into(),
            hint: hint.into(),
            warnings: Vec::new(),
            proof_obligations: Vec::new(),
            touched_owners: Vec::new(),
            estimated_blast_radius: None,
        }
    }

    pub fn warn(
        invariant_id: impl Into<String>,
        gate: GateBand,
        rank: u16,
        confidence: f32,
        evidence_mode: EvidenceMode,
        summary: impl Into<String>,
        hint: impl Into<String>,
    ) -> Self {
        Self {
            invariant_id: invariant_id.into(),
            gate,
            rank,
            status: OutcomeStatus::Warn,
            severity: Severity::Soft,
            confidence,
            evidence_mode,
            summary: summary.into(),
            hint: hint.into(),
            warnings: Vec::new(),
            proof_obligations: Vec::new(),
            touched_owners: Vec::new(),
            estimated_blast_radius: None,
        }
    }

    pub fn skip(
        invariant_id: impl Into<String>,
        gate: GateBand,
        rank: u16,
        summary: impl Into<String>,
    ) -> Self {
        Self {
            invariant_id: invariant_id.into(),
            gate,
            rank,
            status: OutcomeStatus::Skip,
            severity: Severity::Info,
            confidence: 0.0,
            evidence_mode: EvidenceMode::Synthetic,
            summary: summary.into(),
            hint: String::new(),
            warnings: Vec::new(),
            proof_obligations: Vec::new(),
            touched_owners: Vec::new(),
            estimated_blast_radius: None,
        }
    }
}

#[derive(Default, Clone)]
pub struct InvariantRegistry {
    invariants: Vec<Arc<dyn Invariant>>,
}

impl InvariantRegistry {
    pub fn new() -> Self {
        Self {
            invariants: Vec::new(),
        }
    }

    pub fn register<I>(&mut self, invariant: I)
    where
        I: Invariant + 'static,
    {
        self.invariants.push(Arc::new(invariant));
    }

    pub fn invariants(&self) -> &[Arc<dyn Invariant>] {
        &self.invariants
    }
}
