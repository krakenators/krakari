"""Shared plugin & registry bootstrap invoked by both API (`app.main`) and Worker (`app.worker`).

Ensures every process registers the exact same built-in `CaptureDomainSpec` entries,
domain handlers, and LLM tools regardless of import order. Adding a new specialized
workspace (`health`, `finance`, `research`) only requires adding its module path to
`BUILTIN_DOMAIN_MODULES` below.
"""

from __future__ import annotations

import importlib
import logging

logger = logging.getLogger(__name__)

# Specialized workspace modules that self-register tools and/or `CaptureDomainSpec` handlers on import.
BUILTIN_DOMAIN_MODULES: tuple[str, ...] = (
    "app.services.kitchen_deals",
    "app.services.kitchen_recipes",
)


def bootstrap_domain_plugins() -> None:
    """Idempotently register core capture domains and import all built-in domain plugin modules."""
    from app.services.capture_router import register_core_capture_domains

    # 1. Register specialized domain plugins first so they appear before the default `household` fallback
    #    in classifier prompts and keyword matching.
    for mod_path in BUILTIN_DOMAIN_MODULES:
        try:
            mod = importlib.import_module(mod_path)
            registrar = getattr(mod, "register_capture_domain", None)
            if callable(registrar):
                registrar()
        except Exception:
            logger.exception("Failed to bootstrap domain plugin module %s", mod_path)

    # 2. Register core document-backed domains (`kitchen`, `household` fallback) and default handler.
    register_core_capture_domains(include_household_fallback=True)
