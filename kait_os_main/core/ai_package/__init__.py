"""Pure AI package layer (``ai_blueprint_pack`` extension packages).

Everything under ``kait_os_main.core.ai_package`` is pure: no database, no
``kait_os_main.services``, ``db_models`` or ``crud`` imports. It owns the package
format concerns that do not need runtime state. Database-backed work (export,
preflight, adoption) belongs to a separate services layer that is not
implemented yet, and nothing here may import it.

Modules:
    findings -- the Finding model, the finding-code registry, publisher-declared
                finding coercion, and the generated ``finding_codes.json``.
"""
