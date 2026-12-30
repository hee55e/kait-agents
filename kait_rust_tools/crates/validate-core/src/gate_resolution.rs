use validate_schema::{
    ActionAdvice, ApplyPlanArtifact, ApplyPlanStep, ApplyPreview, Blocker, CampaignState,
    Diagnostics, DryRunDiffCandidate, EditProposal, EvidenceMode, FilePatchIntent, GatePass,
    GatePreview, OutcomeStatus, PlanPreview, PressureLevel, PressureMap, ProofObligation,
    ResultMeta, TargetRef, ValidateResultV0, ValidateStatus,
};

use crate::engine::RunContext;
use crate::registry::InvariantOutcome;

#[derive(Debug, Clone)]
struct OutcomeWindow {
    completed: Vec<InvariantOutcome>,
    pending: Vec<InvariantOutcome>,
    dominant: Option<InvariantOutcome>,
}

pub fn resolve_gate_result(
    ctx: &RunContext,
    mut outcomes: Vec<InvariantOutcome>,
    duration_ms: u64,
) -> ValidateResultV0 {
    outcomes.sort_by_key(|o| o.rank);

    let window = split_outcomes_by_dominant(outcomes);

    let passed_gates = window
        .completed
        .iter()
        .filter(|o| matches!(o.status, OutcomeStatus::Pass))
        .map(|o| GatePass {
            gate: o.invariant_id.clone(),
            summary: o.summary.clone(),
        })
        .collect::<Vec<_>>();

    let next_gate_previews = window
        .pending
        .iter()
        .take(3)
        .map(|o| GatePreview {
            invariant_id: o.invariant_id.clone(),
            status: OutcomeStatus::Pending,
            gate: o.gate.clone(),
            confidence: o.confidence,
            evidence_mode: o.evidence_mode.clone(),
            summary: o.summary.clone(),
            preview_only: true,
            hint: preview_hint(window.dominant.as_ref(), o),
        })
        .collect::<Vec<_>>();

    let warnings = window
        .completed
        .iter()
        .flat_map(|o| o.warnings.clone())
        .collect::<Vec<_>>();

    let proof_obligations = collect_proof_obligations(&window.completed, window.dominant.as_ref());
    let preview_pressure_map =
        build_pressure_map(&ctx.facts, window.dominant.as_ref(), &next_gate_previews);
    let preview_allowed_actions = build_allowed_actions(window.dominant.as_ref());
    let preview_blocked_actions = build_blocked_actions(window.dominant.as_ref());
    let target_file = ctx.facts.target_path.display().to_string();
    let preview_plan = build_plan_preview(
        window.dominant.as_ref(),
        &preview_allowed_actions,
        &proof_obligations,
    );
    let preview_apply =
        build_apply_preview(window.dominant.as_ref(), &proof_obligations, &target_file);
    let preview_operator_stimulus =
        build_operator_stimulus(window.dominant.as_ref(), &next_gate_previews);
    let recovery_suggested_steps = if window.dominant.is_some() || ctx.request.include_previews {
        preview_plan.suggested_steps.clone()
    } else {
        Vec::new()
    };
    let preview_rerun_directive = build_rerun_directive(window.dominant.as_ref());

    let has_fail = window.dominant.is_some();
    let has_warn = window
        .completed
        .iter()
        .any(|o| matches!(o.status, OutcomeStatus::Warn));
    let has_degraded_evidence = window
        .completed
        .iter()
        .any(|o| o.evidence_mode == EvidenceMode::Degraded);
    let all_skipped = !window.completed.is_empty()
        && window
            .completed
            .iter()
            .all(|o| matches!(o.status, OutcomeStatus::Skip));
    let show_recovery_payload = ctx.request.include_previews || has_fail;

    let evidence_mode = if has_degraded_evidence {
        EvidenceMode::Degraded
    } else {
        window
            .dominant
            .as_ref()
            .map(|d| d.evidence_mode.clone())
            .unwrap_or(EvidenceMode::Strict)
    };

    let status = if has_fail {
        ValidateStatus::Blocked
    } else if all_skipped || has_warn || has_degraded_evidence {
        ValidateStatus::Degraded
    } else {
        ValidateStatus::Passed
    };

    let dominant_blocker = window.dominant.as_ref().map(|d| Blocker {
        invariant_id: d.invariant_id.clone(),
        gate: d.gate.clone(),
        rank: d.rank,
        severity: d.severity.clone(),
        confidence: d.confidence,
        evidence_mode: d.evidence_mode.clone(),
        summary: d.summary.clone(),
        why_now: "Highest-priority active blocker among completed invariant outcomes".to_string(),
        hint: d.hint.clone(),
    });

    ValidateResultV0 {
        schema_version: "validate.result.v0".to_string(),
        status,
        target: TargetRef {
            path: ctx.facts.target_path.display().to_string(),
            kind: ctx.facts.target_kind.clone(),
            language: ctx.facts.language.clone(),
        },
        campaign_state: CampaignState {
            iteration_hint: 1,
            dominant_gate_rank: window.dominant.as_ref().map(|d| d.rank).unwrap_or(0),
            newly_passed_gates: passed_gates.iter().map(|g| g.gate.clone()).collect(),
            pending_checks: window.pending.len(),
        },
        dominant_blocker,
        suggested_steps: recovery_suggested_steps,
        passed_gates,
        next_gate_previews: if ctx.request.include_previews {
            next_gate_previews
        } else {
            Vec::new()
        },
        pressure_map: if ctx.request.include_previews {
            Some(preview_pressure_map)
        } else {
            None
        },
        allowed_actions: if ctx.request.include_previews {
            preview_allowed_actions
        } else {
            Vec::new()
        },
        blocked_actions: if ctx.request.include_previews {
            preview_blocked_actions
        } else {
            Vec::new()
        },
        plan_preview: if ctx.request.include_previews {
            Some(preview_plan)
        } else {
            None
        },
        apply_preview: if ctx.request.include_previews {
            Some(preview_apply)
        } else {
            None
        },
        proof_obligations,
        operator_stimulus: if ctx.request.include_previews {
            Some(preview_operator_stimulus)
        } else {
            None
        },
        rerun_directive: if show_recovery_payload {
            Some(preview_rerun_directive)
        } else {
            None
        },
        diagnostics: Diagnostics {
            completed_invariants: window
                .completed
                .iter()
                .map(|o| o.invariant_id.clone())
                .collect(),
            pending_invariants: window
                .pending
                .iter()
                .map(|o| o.invariant_id.clone())
                .collect(),
            warnings,
        },
        meta: ResultMeta {
            duration_ms,
            analysis_mode: "parallel_gated".to_string(),
            evidence_mode,
        },
    }
}

fn split_outcomes_by_dominant(mut outcomes: Vec<InvariantOutcome>) -> OutcomeWindow {
    let dominant = outcomes
        .iter()
        .find(|o| matches!(o.status, OutcomeStatus::Fail))
        .cloned();

    if let Some(blocker) = dominant.as_ref() {
        let split_index = outcomes
            .iter()
            .position(|o| o.rank > blocker.rank)
            .unwrap_or(outcomes.len());
        let pending = outcomes.split_off(split_index);
        return OutcomeWindow {
            completed: outcomes,
            pending,
            dominant,
        };
    }

    OutcomeWindow {
        completed: outcomes,
        pending: Vec::new(),
        dominant: None,
    }
}

fn collect_proof_obligations(
    outcomes: &[InvariantOutcome],
    dominant: Option<&InvariantOutcome>,
) -> Vec<ProofObligation> {
    let mut obligations = Vec::new();
    for item in outcomes.iter().flat_map(|o| o.proof_obligations.iter()) {
        obligations.push(ProofObligation {
            id: item.clone(),
            description: item.replace('_', " "),
        });
    }

    if obligations.is_empty()
        && let Some(dominant) = dominant
    {
        obligations.push(ProofObligation {
            id: format!("rerun_{}", dominant.invariant_id.replace('.', "_")),
            description: format!("Rerun validate after fixing {}", dominant.invariant_id),
        });
    }

    obligations
}

fn preview_hint(dominant: Option<&InvariantOutcome>, pending: &InvariantOutcome) -> String {
    if !pending.hint.is_empty() {
        return pending.hint.clone();
    }

    dominant
        .map(|blocker| format!("Preview only until {} is fixed.", blocker.invariant_id))
        .unwrap_or_else(|| "Preview only.".to_string())
}

fn build_pressure_map(
    facts: &crate::engine::SourceFacts,
    dominant: Option<&InvariantOutcome>,
    previews: &[GatePreview],
) -> PressureMap {
    let mut maintainability = if facts.line_count.unwrap_or(0) > 500 {
        PressureLevel::High
    } else {
        PressureLevel::Low
    };
    let mut split_pressure = PressureLevel::Low;
    let mut boundary_risk = PressureLevel::Low;

    if let Some(blocker) = dominant {
        match blocker.invariant_id.as_str() {
            "owner.singularity" => {
                maintainability = PressureLevel::High;
                split_pressure = PressureLevel::High;
            }
            "refs.resolution" => {
                boundary_risk = PressureLevel::Medium;
            }
            "arch.layer_boundary" => {
                boundary_risk = PressureLevel::High;
                maintainability = PressureLevel::High;
            }
            "structure.extractability" => {
                maintainability = PressureLevel::High;
                split_pressure = PressureLevel::High;
            }
            "refactor.proof_closure" => {
                maintainability = PressureLevel::Medium;
            }
            "syntax.parseability" => {
                maintainability = PressureLevel::Medium;
            }
            _ => {}
        }
    }

    for preview in previews {
        if preview.invariant_id == "owner.singularity" {
            split_pressure = PressureLevel::High;
            maintainability = PressureLevel::High;
        }
        if preview.invariant_id == "arch.layer_boundary" {
            boundary_risk = PressureLevel::High;
        }
        if preview.invariant_id == "structure.extractability" {
            split_pressure = PressureLevel::High;
        }
    }

    PressureMap {
        maintainability,
        split_pressure,
        boundary_risk,
    }
}

fn build_allowed_actions(dominant: Option<&InvariantOutcome>) -> Vec<ActionAdvice> {
    match dominant.map(|d| d.invariant_id.as_str()) {
        Some("syntax.parseability") => vec![ActionAdvice {
            action: "syntax_repair".to_string(),
            reason: "Safe immediate action before structural changes".to_string(),
        }],
        Some("refs.resolution") => vec![ActionAdvice {
            action: "repair_imports".to_string(),
            reason: "Reference integrity must be restored first".to_string(),
        }],
        Some("owner.singularity") => vec![ActionAdvice {
            action: "plan_owner_split".to_string(),
            reason: "Generate a structure-aware split plan before any apply step".to_string(),
        }],
        Some("arch.layer_boundary") => vec![ActionAdvice {
            action: "rehome_owner_layer".to_string(),
            reason: "Move the leaked concern back behind its owning layer boundary before broader refactors"
                .to_string(),
        }],
        Some("structure.extractability") => vec![ActionAdvice {
            action: "plan_extractable_seams".to_string(),
            reason: "Identify stable extraction seams before attempting structural decomposition".to_string(),
        }],
        Some("refactor.proof_closure") => vec![ActionAdvice {
            action: "add_golden_or_targeted_test".to_string(),
            reason: "Close the remaining refactor risk with explicit proof anchors before auto-apply"
                .to_string(),
        }],
        _ => Vec::new(),
    }
}

fn build_blocked_actions(dominant: Option<&InvariantOutcome>) -> Vec<ActionAdvice> {
    if dominant.is_some() {
        vec![ActionAdvice {
            action: "auto_apply_split".to_string(),
            reason:
                "Blocked until the dominant blocker is resolved and proof obligations are closed"
                    .to_string(),
        }]
    } else {
        Vec::new()
    }
}

fn build_plan_preview(
    dominant: Option<&InvariantOutcome>,
    allowed_actions: &[ActionAdvice],
    proof_obligations: &[ProofObligation],
) -> PlanPreview {
    match dominant {
        Some(blocker) => PlanPreview {
            status: "ready".to_string(),
            headline: format!("Plan around dominant blocker: {}", blocker.invariant_id),
            suggested_steps: vec![
                blocker.summary.clone(),
                blocker.hint.clone(),
                allowed_actions
                    .first()
                    .map(|item| format!("Primary next action: {}", item.action))
                    .unwrap_or_else(|| "Primary next action: inspect and plan manually".to_string()),
                proof_obligations
                    .first()
                    .map(|item| format!("Proof obligation: {}", item.id))
                    .unwrap_or_else(|| "Proof obligation: rerun validate after the structural fix".to_string()),
            ],
            edit_proposals: build_edit_proposals(blocker, proof_obligations),
        },
        None => PlanPreview {
            status: "ready".to_string(),
            headline: "No active blocker; plan may proceed to dry-run/apply preview".to_string(),
            suggested_steps: vec![
                "Inspect validate previews and proof anchors before any automated edit".to_string(),
                "Prefer dry-run/apply preview before touching real files".to_string(),
            ],
            edit_proposals: vec![EditProposal {
                id: "dry_run_preview_only".to_string(),
                target_scope: "current_target".to_string(),
                change_kind: "dry_run_preview".to_string(),
                summary: "No active blocker remains; next step is a preview-only dry run rather than an immediate apply".to_string(),
                rationale: "Validate currently governs readiness and sequencing, not mutation ownership".to_string(),
                proof_anchor: None,
                touched_owners: vec!["current_target".to_string()],
                estimated_blast_radius: Some("single_file_preview".to_string()),
            }],
        },
    }
}

fn build_apply_preview(
    dominant: Option<&InvariantOutcome>,
    proof_obligations: &[ProofObligation],
    target_file: &str,
) -> ApplyPreview {
    match dominant {
        Some(blocker) => {
            let diff_candidates = build_diff_candidates(blocker, proof_obligations, target_file);
            let apply_plan_artifact = build_apply_plan_artifact(
                target_file,
                "plan_only",
                &diff_candidates,
                proof_obligations,
            );
            ApplyPreview {
                status: "blocked".to_string(),
                mode: "plan_only".to_string(),
                reason: format!(
                    "Auto-apply stays blocked while {} remains active",
                    blocker.invariant_id
                ),
                blocked_by: proof_obligations
                    .iter()
                    .map(|item| item.id.clone())
                    .collect(),
                diff_candidates,
                apply_plan_artifact,
            }
        }
        None => {
            let diff_candidates = vec![DryRunDiffCandidate {
                id: "dry_run_candidate_only".to_string(),
                target_scope: "current_target".to_string(),
                operation: "preview_without_write".to_string(),
                before: "Current file/content remains unchanged".to_string(),
                after:
                    "Generate a patch preview and proof-check it before any write path is invoked"
                        .to_string(),
                safety_checks: vec![
                    "proof_anchor_present_or_not_required".to_string(),
                    "validate_rerun_after_preview".to_string(),
                ],
                file_patch_intent: FilePatchIntent {
                    target_file: target_file.to_string(),
                    patch_kind: "preview_only".to_string(),
                    intent_summary: "No write yet; preview candidate only".to_string(),
                    anchor_strategy: "manual_or_future_generator".to_string(),
                },
            }];
            let apply_plan_artifact = build_apply_plan_artifact(
                target_file,
                "dry_run_candidate",
                &diff_candidates,
                proof_obligations,
            );
            ApplyPreview {
                status: "preview_only".to_string(),
                mode: "dry_run_candidate".to_string(),
                reason: "No active blocker remains, but automated edits still require an explicit dry-run/apply layer outside validate.result.v0".to_string(),
                blocked_by: Vec::new(),
                diff_candidates,
                apply_plan_artifact,
            }
        }
    }
}

fn build_edit_proposals(
    blocker: &InvariantOutcome,
    proof_obligations: &[ProofObligation],
) -> Vec<EditProposal> {
    let proof_anchor = proof_obligations.first().map(|item| item.id.clone());
    let touched_owners = infer_touched_owners(blocker);
    let estimated_blast_radius = infer_estimated_blast_radius(blocker);

    match blocker.invariant_id.as_str() {
        "syntax.parseability" => vec![EditProposal {
            id: "repair_syntax_boundary".to_string(),
            target_scope: "current_file".to_string(),
            change_kind: "syntax_repair".to_string(),
            summary: "Repair parseability first without introducing new structure movement".to_string(),
            rationale: "Every later invariant depends on a stable parse tree".to_string(),
            proof_anchor,
            touched_owners,
            estimated_blast_radius,
        }],
        "refs.resolution" => vec![EditProposal {
            id: "repair_repo_local_imports".to_string(),
            target_scope: "current_file_and_repo_local_edges".to_string(),
            change_kind: "reference_repair".to_string(),
            summary: "Fix unresolved repo-local import edges before structural movement".to_string(),
            rationale: "Broken local reference integrity invalidates later refactor safety claims".to_string(),
            proof_anchor,
            touched_owners,
            estimated_blast_radius,
        }],
        "owner.singularity" => vec![
            EditProposal {
                id: "split_by_owner_unit".to_string(),
                target_scope: "top_level_units".to_string(),
                change_kind: "owner_split_plan".to_string(),
                summary: "Group top-level units by owner and isolate each owner behind a coherent seam".to_string(),
                rationale: "The call graph already shows multiple owners across units".to_string(),
                proof_anchor: proof_anchor.clone(),
                touched_owners: touched_owners.clone(),
                estimated_blast_radius: estimated_blast_radius.clone(),
            },
            EditProposal {
                id: "extract_owner_facade".to_string(),
                target_scope: "shared_entrypoints".to_string(),
                change_kind: "facade_extraction".to_string(),
                summary: "Leave a thin facade in the current file and move foreign-owner work behind a new owner file".to_string(),
                rationale: "Preserves call sites while collapsing multi-owner spread".to_string(),
                proof_anchor,
                touched_owners,
                estimated_blast_radius,
            },
        ],
        "arch.layer_boundary" => vec![EditProposal {
            id: "rehome_foreign_layer".to_string(),
            target_scope: "foreign_owner_calls".to_string(),
            change_kind: "layer_rehome".to_string(),
            summary: "Move foreign-layer concerns back behind their owning architectural boundary".to_string(),
            rationale: "Declared owner and observed owner-map no longer agree".to_string(),
            proof_anchor,
            touched_owners,
            estimated_blast_radius,
        }],
        "structure.extractability" => vec![EditProposal {
            id: "introduce_stable_seams".to_string(),
            target_scope: "current_file_structure".to_string(),
            change_kind: "seam_introduction".to_string(),
            summary: "Introduce explicit extraction seams before attempting a split".to_string(),
            rationale: "Current structure does not yet provide a safe decomposition boundary".to_string(),
            proof_anchor,
            touched_owners,
            estimated_blast_radius,
        }],
        "refactor.proof_closure" => vec![EditProposal {
            id: "add_proof_anchor".to_string(),
            target_scope: "tests_or_snapshots".to_string(),
            change_kind: "proof_anchor".to_string(),
            summary: "Add or refresh a golden snapshot / targeted test before auto-apply".to_string(),
            rationale: "Refactor meaning is not yet closed by executable or snapshot proof".to_string(),
            proof_anchor,
            touched_owners,
            estimated_blast_radius,
        }],
        _ => vec![EditProposal {
            id: "manual_plan_required".to_string(),
            target_scope: "current_target".to_string(),
            change_kind: "manual_plan".to_string(),
            summary: blocker.summary.clone(),
            rationale: blocker.hint.clone(),
            proof_anchor,
            touched_owners,
            estimated_blast_radius,
        }],
    }
}

fn build_diff_candidates(
    blocker: &InvariantOutcome,
    proof_obligations: &[ProofObligation],
    target_file: &str,
) -> Vec<DryRunDiffCandidate> {
    let mut safety_checks = vec!["validate_rerun_after_change".to_string()];
    safety_checks.extend(proof_obligations.iter().map(|item| item.id.clone()));

    match blocker.invariant_id.as_str() {
        "syntax.parseability" => vec![DryRunDiffCandidate {
            id: "dry_run_syntax_repair".to_string(),
            target_scope: "current_file".to_string(),
            operation: "repair_syntax_without_structure_move".to_string(),
            before: "File does not parse cleanly".to_string(),
            after: "Apply the smallest parse-restoring edit set, then stop and rerun validate".to_string(),
            safety_checks,
            file_patch_intent: FilePatchIntent {
                target_file: target_file.to_string(),
                patch_kind: "in_place_repair".to_string(),
                intent_summary: "Restore parseability without moving ownership boundaries".to_string(),
                anchor_strategy: "syntax_error_site".to_string(),
            },
        }],
        "refs.resolution" => vec![DryRunDiffCandidate {
            id: "dry_run_reference_repair".to_string(),
            target_scope: "repo_local_import_edges".to_string(),
            operation: "repair_import_targets_or_paths".to_string(),
            before: "Repo-local import graph contains unresolved edge(s)".to_string(),
            after: "Retarget imports or restore missing local modules before structural movement".to_string(),
            safety_checks,
            file_patch_intent: FilePatchIntent {
                target_file: target_file.to_string(),
                patch_kind: "in_place_repair".to_string(),
                intent_summary: "Repair import statements or restore local module files".to_string(),
                anchor_strategy: "ast_import_edge".to_string(),
            },
        }],
        "owner.singularity" => vec![DryRunDiffCandidate {
            id: "dry_run_owner_split".to_string(),
            target_scope: "top_level_units".to_string(),
            operation: "extract_owner_group_into_new_module".to_string(),
            before: "Different top-level units are owned by different concerns inside one file".to_string(),
            after: "Preview moving one foreign-owner unit group behind a thin facade while preserving imports/call sites".to_string(),
            safety_checks,
            file_patch_intent: FilePatchIntent {
                target_file: target_file.to_string(),
                patch_kind: "extract_and_rewire".to_string(),
                intent_summary: "Extract foreign-owner units into a new module and leave a compatibility facade".to_string(),
                anchor_strategy: "top_level_unit_boundary".to_string(),
            },
        }],
        "arch.layer_boundary" => vec![DryRunDiffCandidate {
            id: "dry_run_layer_rehome".to_string(),
            target_scope: "foreign_layer_calls".to_string(),
            operation: "move_foreign_concern_to_declared_owner_layer".to_string(),
            before: "Declared owner and observed owner-map disagree".to_string(),
            after: "Preview replacing direct foreign-layer work with a call into the owning boundary".to_string(),
            safety_checks,
            file_patch_intent: FilePatchIntent {
                target_file: target_file.to_string(),
                patch_kind: "rehome_and_delegate".to_string(),
                intent_summary: "Move foreign-layer logic behind the declared owner boundary".to_string(),
                anchor_strategy: "owner_map_call_root".to_string(),
            },
        }],
        "structure.extractability" => vec![DryRunDiffCandidate {
            id: "dry_run_seam_introduction".to_string(),
            target_scope: "current_file_structure".to_string(),
            operation: "introduce_facade_or_helper_boundary".to_string(),
            before: "Current file shape does not expose a safe extraction seam".to_string(),
            after: "Preview a no-regression seam introduction before any actual split".to_string(),
            safety_checks,
            file_patch_intent: FilePatchIntent {
                target_file: target_file.to_string(),
                patch_kind: "seam_introduction".to_string(),
                intent_summary: "Insert a stable helper/facade boundary before decomposition".to_string(),
                anchor_strategy: "top_level_structure_scan".to_string(),
            },
        }],
        "refactor.proof_closure" => vec![DryRunDiffCandidate {
            id: "dry_run_proof_anchor".to_string(),
            target_scope: "tests_or_snapshots".to_string(),
            operation: "add_or_refresh_proof_anchor".to_string(),
            before: "No nearby proof anchor closes automated refactor risk".to_string(),
            after: "Preview adding a targeted test or golden snapshot before any write path claims safety".to_string(),
            safety_checks,
            file_patch_intent: FilePatchIntent {
                target_file: target_file.to_string(),
                patch_kind: "adjacent_artifact_update".to_string(),
                intent_summary: "Add or refresh a nearby proof artifact without changing core behavior yet".to_string(),
                anchor_strategy: "proof_anchor_search".to_string(),
            },
        }],
        _ => vec![DryRunDiffCandidate {
            id: "dry_run_manual_plan".to_string(),
            target_scope: "current_target".to_string(),
            operation: "manual_preview_only".to_string(),
            before: blocker.summary.clone(),
            after: blocker.hint.clone(),
            safety_checks,
            file_patch_intent: FilePatchIntent {
                target_file: target_file.to_string(),
                patch_kind: "manual_preview".to_string(),
                intent_summary: "No machine-derived patch intent available beyond manual preview".to_string(),
                anchor_strategy: "manual".to_string(),
            },
        }],
    }
}

fn build_apply_plan_artifact(
    target_file: &str,
    mode: &str,
    diff_candidates: &[DryRunDiffCandidate],
    proof_obligations: &[ProofObligation],
) -> ApplyPlanArtifact {
    ApplyPlanArtifact {
        schema_version: "validate.apply_plan.v0".to_string(),
        target_file: target_file.to_string(),
        mode: mode.to_string(),
        steps: diff_candidates
            .iter()
            .map(|candidate| ApplyPlanStep {
                step_id: candidate.id.clone(),
                operation: candidate.operation.clone(),
                target_scope: candidate.target_scope.clone(),
                proof_anchor: proof_obligations.first().map(|item| item.id.clone()),
            })
            .collect(),
    }
}

fn infer_touched_owners(blocker: &InvariantOutcome) -> Vec<String> {
    if !blocker.touched_owners.is_empty() {
        return blocker.touched_owners.clone();
    }

    match blocker.invariant_id.as_str() {
        "syntax.parseability" => vec!["current_file".to_string()],
        "refs.resolution" => vec![
            "current_file".to_string(),
            "repo_local_module_boundary".to_string(),
        ],
        "owner.singularity" => vec!["multi_owner_file".to_string()],
        "arch.layer_boundary" => vec![
            "declared_owner_layer".to_string(),
            "foreign_owner_layer".to_string(),
        ],
        "structure.extractability" => vec!["current_file_structure".to_string()],
        "refactor.proof_closure" => vec!["tests_or_snapshots".to_string()],
        _ => vec!["current_target".to_string()],
    }
}

fn infer_estimated_blast_radius(blocker: &InvariantOutcome) -> Option<String> {
    if blocker.estimated_blast_radius.is_some() {
        return blocker.estimated_blast_radius.clone();
    }

    Some(
        match blocker.invariant_id.as_str() {
            "syntax.parseability" => "single_file_repair",
            "refs.resolution" => "local_reference_repair",
            "owner.singularity" => "multi_unit_refactor",
            "arch.layer_boundary" => "cross_layer_rehome",
            "structure.extractability" => "single_file_structure_change",
            "refactor.proof_closure" => "adjacent_proof_artifacts",
            _ => "target_local_preview",
        }
        .to_string(),
    )
}

fn build_operator_stimulus(
    dominant: Option<&InvariantOutcome>,
    previews: &[GatePreview],
) -> String {
    match dominant.map(|d| d.invariant_id.as_str()) {
        Some("syntax.parseability") => {
            let srp_preview = previews.iter().any(|p| p.invariant_id == "owner.singularity");
            if srp_preview {
                "지금은 우선 문법이 막혀 있다. 다만 병렬 분석상 이 파일은 문법만 복구해도 곧바로 owner 혼재와 SRP 압력이 다음 관문으로 올라올 가능성이 높다. 이번 수정은 임시 복구로 끝내지 말고 이후 분리 seam을 해치지 않는 방향으로 신중하게 고친 뒤 다시 validate하라.".to_string()
            } else {
                "지금은 구조 판단 이전에 문법 자체가 막혀 있다. 우선 parseable 상태를 회복하고 다시 validate하라.".to_string()
            }
        }
        Some("refs.resolution") => {
            let boundary_preview = previews.iter().any(|p| p.invariant_id == "arch.layer_boundary");
            if boundary_preview {
                "지금은 참조 무결성이 먼저 막혀 있다. 하지만 병렬 검증상 더 깊은 문제는 boundary leak일 가능성이 높다. import만 억지로 잇는 봉합으로 끝내지 말고 경계를 더 흐리지 않는 방향으로 고친 뒤 다시 validate하라.".to_string()
            } else {
                "지금은 문법보다 연결 무결성이 더 큰 문제다. 깨진 import와 symbol 경로를 복구한 뒤 다시 validate하라.".to_string()
            }
        }
        Some("owner.singularity") => "지금 파일은 단순히 긴 수준이 아니라 여러 owner가 섞여 있다. 솔직히 유지보수성에 손해가 큰 편이다. 회귀 없이 안전한 seam을 먼저 파악한 뒤 구조적으로 분리할지 검토하고 다시 validate하라.".to_string(),
        Some("arch.layer_boundary") => "지금 핵심 문제는 크기보다 owner 레이어 오염이다. 아무 데나 평평하게 찢지 말고, 누가 이 책임을 가져야 하는지 먼저 확정한 다음 그 owner 경계로 다시 배치하고 validate를 다시 돌려라.".to_string(),
        Some("structure.extractability") => "지금은 무턱대고 쪼개기 좋은 상태가 아니다. 먼저 어디를 seam으로 삼아도 회귀가 없을지 구조적으로 보이는 추출 경계를 만들고 다시 validate하라.".to_string(),
        Some("refactor.proof_closure") => "지금 남은 문제는 코드 그 자체보다 증명 부족이다. 자동 적용을 막는 이유는 근거가 비어 있기 때문이다. golden snapshot이나 targeted test로 proof를 닫고 다시 validate하라.".to_string(),
        Some(_) => "현재 dominant blocker를 먼저 닫고 다시 validate하라.".to_string(),
        None => "현재 활성 blocker는 보이지 않는다. 필요하면 더 깊은 profile로 validate를 다시 돌려라.".to_string(),
    }
}

fn build_rerun_directive(dominant: Option<&InvariantOutcome>) -> String {
    match dominant.map(|d| d.invariant_id.as_str()) {
        Some(id) => format!(
            "Fix {}, then rerun validate to reveal the next active gate.",
            id
        ),
        None => "All active gates passed in this run.".to_string(),
    }
}
