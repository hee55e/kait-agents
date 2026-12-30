pub mod analysis;
pub mod arch_layer_boundary;
pub mod owner_map;
pub mod owner_singularity;
pub mod python_analysis;
pub mod refactor_proof_closure;
pub mod reference_resolution;
pub mod rust_analysis;
pub mod script_analysis;
pub mod structure_extractability;
pub mod syntax_parseability;
pub mod target_resolution;

use validate_core::InvariantRegistry;

pub use arch_layer_boundary::ArchLayerBoundaryInvariant;
pub use owner_singularity::OwnerSingularityInvariant;
pub use refactor_proof_closure::RefactorProofClosureInvariant;
pub use reference_resolution::ReferenceResolutionInvariant;
pub use structure_extractability::StructureExtractabilityInvariant;
pub use syntax_parseability::SyntaxParseabilityInvariant;
pub use target_resolution::TargetResolutionInvariant;

pub fn default_registry() -> InvariantRegistry {
    let mut registry = InvariantRegistry::new();
    registry.register(TargetResolutionInvariant);
    registry.register(SyntaxParseabilityInvariant);
    registry.register(ReferenceResolutionInvariant);
    registry.register(OwnerSingularityInvariant);
    registry.register(ArchLayerBoundaryInvariant);
    registry.register(StructureExtractabilityInvariant);
    registry.register(RefactorProofClosureInvariant);
    registry
}
