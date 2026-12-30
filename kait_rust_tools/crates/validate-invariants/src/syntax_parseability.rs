use rustpython_parser::{Parse, ast};
use validate_core::{FailureSpec, Invariant, InvariantOutcome, RunContext};
use validate_schema::{EvidenceMode, GateBand, Severity};

use crate::analysis::language_label;
use crate::rust_analysis::parse_rust_file;
use crate::script_analysis::parse_script_program;

#[derive(Debug, Default, Clone)]
pub struct SyntaxParseabilityInvariant;

impl Invariant for SyntaxParseabilityInvariant {
    fn id(&self) -> &'static str {
        "syntax.parseability"
    }

    fn gate(&self) -> GateBand {
        GateBand::SafetyFloor
    }

    fn rank(&self) -> u16 {
        10
    }

    fn evaluate(&self, ctx: &RunContext) -> InvariantOutcome {
        if !ctx.facts.is_file {
            return InvariantOutcome::skip(
                self.id(),
                self.gate(),
                self.rank(),
                "Syntax parseability currently applies to file targets only",
            );
        }

        let text = ctx.facts.content.as_deref().unwrap_or_default();
        let language = language_label(&ctx.facts.language);
        match ctx.facts.language.as_str() {
            "json" => {
                if serde_json::from_str::<serde_json::Value>(text).is_ok() {
                    InvariantOutcome::pass(
                        self.id(),
                        self.gate(),
                        self.rank(),
                        "JSON parses successfully",
                    )
                } else {
                    let mut outcome = InvariantOutcome::fail(
                        self.id(),
                        self.gate(),
                        self.rank(),
                        FailureSpec {
                            severity: Severity::Hard,
                            confidence: 0.99,
                            evidence_mode: EvidenceMode::Strict,
                        },
                        "JSON file is not parseable",
                        "Recover parseability before trusting deeper structural conclusions.",
                    );
                    outcome.proof_obligations.push("syntax_reparse".to_string());
                    outcome
                }
            }
            "python" => {
                if ast::Suite::parse(text, "<validate>").is_ok() {
                    InvariantOutcome::pass(
                        self.id(),
                        self.gate(),
                        self.rank(),
                        "Python file parses successfully with rustpython-parser",
                    )
                } else {
                    let error = ast::Suite::parse(text, "<validate>")
                        .err()
                        .map(|err| err.to_string())
                        .unwrap_or_else(|| "unknown parse failure".to_string());
                    let mut outcome = InvariantOutcome::fail(
                        self.id(),
                        self.gate(),
                        self.rank(),
                        FailureSpec {
                            severity: Severity::Hard,
                            confidence: 0.99,
                            evidence_mode: EvidenceMode::Strict,
                        },
                        format!("Python file is not parseable: {error}"),
                        "Recover syntax before trusting deeper structural previews.",
                    );
                    outcome.proof_obligations.push("syntax_reparse".to_string());
                    outcome
                }
            }
            "rust" => match parse_rust_file(text) {
                Ok(_) => InvariantOutcome::pass(
                    self.id(),
                    self.gate(),
                    self.rank(),
                    "Rust file parses successfully with syn",
                ),
                Err(error) => {
                    let mut outcome = InvariantOutcome::fail(
                        self.id(),
                        self.gate(),
                        self.rank(),
                        FailureSpec {
                            severity: Severity::Hard,
                            confidence: 0.99,
                            evidence_mode: EvidenceMode::Strict,
                        },
                        format!("Rust file is not parseable: {error}"),
                        "Recover syntax before trusting deeper structural previews.",
                    );
                    outcome.proof_obligations.push("syntax_reparse".to_string());
                    outcome
                }
            },
            "typescript" | "javascript" => {
                match parse_script_program(&ctx.facts.target_path, text) {
                    Ok(_) => InvariantOutcome::pass(
                        self.id(),
                        self.gate(),
                        self.rank(),
                        format!("{language} file parses successfully with swc"),
                    ),
                    Err(error) => {
                        let mut outcome = InvariantOutcome::fail(
                            self.id(),
                            self.gate(),
                            self.rank(),
                            FailureSpec {
                                severity: Severity::Hard,
                                confidence: 0.99,
                                evidence_mode: EvidenceMode::Strict,
                            },
                            format!("{language} file is not parseable: {error}"),
                            "Recover syntax before trusting deeper structural previews.",
                        );
                        outcome.proof_obligations.push("syntax_reparse".to_string());
                        outcome
                    }
                }
            }
            "toml" => match text.parse::<toml::Table>() {
                Ok(_) => InvariantOutcome::pass(
                    self.id(),
                    self.gate(),
                    self.rank(),
                    "TOML parses successfully",
                ),
                Err(error) => {
                    let mut outcome = InvariantOutcome::fail(
                        self.id(),
                        self.gate(),
                        self.rank(),
                        FailureSpec {
                            severity: Severity::Hard,
                            confidence: 0.99,
                            evidence_mode: EvidenceMode::Strict,
                        },
                        format!("TOML file is not parseable: {error}"),
                        "Recover syntax before trusting deeper structural previews.",
                    );
                    outcome.proof_obligations.push("syntax_reparse".to_string());
                    outcome
                }
            },
            "yaml" => match serde_yaml::from_str::<serde_yaml::Value>(text) {
                Ok(_) => InvariantOutcome::pass(
                    self.id(),
                    self.gate(),
                    self.rank(),
                    "YAML parses successfully",
                ),
                Err(error) => {
                    let mut outcome = InvariantOutcome::fail(
                        self.id(),
                        self.gate(),
                        self.rank(),
                        FailureSpec {
                            severity: Severity::Hard,
                            confidence: 0.99,
                            evidence_mode: EvidenceMode::Strict,
                        },
                        format!("YAML file is not parseable: {error}"),
                        "Recover syntax before trusting deeper structural previews.",
                    );
                    outcome.proof_obligations.push("syntax_reparse".to_string());
                    outcome
                }
            },
            _ => InvariantOutcome::pass(
                self.id(),
                self.gate(),
                self.rank(),
                "No language-specific strict parser is wired yet; syntax gate passed conservatively",
            ),
        }
    }
}
