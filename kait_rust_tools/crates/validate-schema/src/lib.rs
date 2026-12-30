use schemars::JsonSchema;
use serde::{Deserialize, Serialize};

#[derive(Debug, Clone, Serialize, Deserialize, JsonSchema, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum ValidateStatus {
    Passed,
    Blocked,
    Degraded,
    InternalError,
}

#[derive(Debug, Clone, Serialize, Deserialize, JsonSchema, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum GateBand {
    SafetyFloor,
    StructuralTruth,
    DebtProof,
}

#[derive(Debug, Clone, Serialize, Deserialize, JsonSchema, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum EvidenceMode {
    Strict,
    Degraded,
    Synthetic,
}

#[derive(Debug, Clone, Serialize, Deserialize, JsonSchema, PartialEq, Eq, PartialOrd, Ord)]
#[serde(rename_all = "snake_case")]
pub enum Severity {
    Info,
    Soft,
    Strong,
    Hard,
}

#[derive(Debug, Clone, Serialize, Deserialize, JsonSchema, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum OutcomeStatus {
    Pass,
    Fail,
    Warn,
    Pending,
    Skip,
}

#[derive(Debug, Clone, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "snake_case")]
pub enum PressureLevel {
    Low,
    Medium,
    High,
}

#[derive(Debug, Clone, Serialize, Deserialize, JsonSchema)]
pub struct ValidateResultV0 {
    pub schema_version: String,
    pub status: ValidateStatus,
    pub target: TargetRef,
    pub campaign_state: CampaignState,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub dominant_blocker: Option<Blocker>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub suggested_steps: Vec<String>,
    #[serde(default, skip_serializing)]
    pub passed_gates: Vec<GatePass>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub next_gate_previews: Vec<GatePreview>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub pressure_map: Option<PressureMap>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub allowed_actions: Vec<ActionAdvice>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub blocked_actions: Vec<ActionAdvice>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub plan_preview: Option<PlanPreview>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub apply_preview: Option<ApplyPreview>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub proof_obligations: Vec<ProofObligation>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub operator_stimulus: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub rerun_directive: Option<String>,
    #[serde(default, skip_serializing_if = "Diagnostics::is_empty")]
    pub diagnostics: Diagnostics,
    pub meta: ResultMeta,
}

#[derive(Debug, Clone, Serialize, Deserialize, JsonSchema)]
pub struct TargetRef {
    pub path: String,
    pub kind: String,
    pub language: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, JsonSchema)]
pub struct CampaignState {
    pub iteration_hint: u32,
    pub dominant_gate_rank: u16,
    pub newly_passed_gates: Vec<String>,
    pub pending_checks: usize,
}

#[derive(Debug, Clone, Serialize, Deserialize, JsonSchema)]
pub struct Blocker {
    pub invariant_id: String,
    pub gate: GateBand,
    pub rank: u16,
    pub severity: Severity,
    pub confidence: f32,
    pub evidence_mode: EvidenceMode,
    pub summary: String,
    pub why_now: String,
    pub hint: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, JsonSchema)]
pub struct GatePass {
    pub gate: String,
    pub summary: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, JsonSchema)]
pub struct GatePreview {
    pub invariant_id: String,
    pub status: OutcomeStatus,
    pub gate: GateBand,
    pub confidence: f32,
    pub evidence_mode: EvidenceMode,
    pub summary: String,
    pub preview_only: bool,
    pub hint: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, JsonSchema)]
pub struct PressureMap {
    pub maintainability: PressureLevel,
    pub split_pressure: PressureLevel,
    pub boundary_risk: PressureLevel,
}

#[derive(Debug, Clone, Serialize, Deserialize, JsonSchema)]
pub struct ActionAdvice {
    pub action: String,
    pub reason: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, JsonSchema)]
pub struct PlanPreview {
    pub status: String,
    pub headline: String,
    pub suggested_steps: Vec<String>,
    pub edit_proposals: Vec<EditProposal>,
}

#[derive(Debug, Clone, Serialize, Deserialize, JsonSchema)]
pub struct EditProposal {
    pub id: String,
    pub target_scope: String,
    pub change_kind: String,
    pub summary: String,
    pub rationale: String,
    pub proof_anchor: Option<String>,
    pub touched_owners: Vec<String>,
    pub estimated_blast_radius: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize, JsonSchema)]
pub struct ApplyPreview {
    pub status: String,
    pub mode: String,
    pub reason: String,
    pub blocked_by: Vec<String>,
    pub diff_candidates: Vec<DryRunDiffCandidate>,
    pub apply_plan_artifact: ApplyPlanArtifact,
}

#[derive(Debug, Clone, Serialize, Deserialize, JsonSchema)]
pub struct ApplyPlanArtifact {
    pub schema_version: String,
    pub target_file: String,
    pub mode: String,
    pub steps: Vec<ApplyPlanStep>,
}

#[derive(Debug, Clone, Serialize, Deserialize, JsonSchema)]
pub struct ApplyPlanStep {
    pub step_id: String,
    pub operation: String,
    pub target_scope: String,
    pub proof_anchor: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize, JsonSchema)]
pub struct DryRunDiffCandidate {
    pub id: String,
    pub target_scope: String,
    pub operation: String,
    pub before: String,
    pub after: String,
    pub safety_checks: Vec<String>,
    pub file_patch_intent: FilePatchIntent,
}

#[derive(Debug, Clone, Serialize, Deserialize, JsonSchema)]
pub struct FilePatchIntent {
    pub target_file: String,
    pub patch_kind: String,
    pub intent_summary: String,
    pub anchor_strategy: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, JsonSchema)]
pub struct ProofObligation {
    pub id: String,
    pub description: String,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize, JsonSchema)]
pub struct Diagnostics {
    #[serde(default, skip_serializing)]
    pub completed_invariants: Vec<String>,
    #[serde(default, skip_serializing)]
    pub pending_invariants: Vec<String>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub warnings: Vec<String>,
}

impl Diagnostics {
    pub fn is_empty(&self) -> bool {
        self.warnings.is_empty()
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, JsonSchema)]
pub struct ResultMeta {
    pub duration_ms: u64,
    pub analysis_mode: String,
    pub evidence_mode: EvidenceMode,
}
