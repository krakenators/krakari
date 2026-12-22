"""Centralized Access Control (`AccessScope`) enforcing circle visibility AND domain policies.

Replaces hand-copied SQL visibility clauses across services and enforces
`household_settings.domain_policies` consistently on both read and write paths.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.services.household import (
    get_household_config,
    normalize_circle,
    normalize_domain,
    shared_circles_for_sql,
    validate_target_circle,
)


@dataclass(frozen=True)
class AccessScope:
    username: str | None
    circles: tuple[str, ...] = ("household",)
    is_admin: bool = False

    @classmethod
    def from_user(
        cls,
        username: str | None,
        circles: list[str] | tuple[str, ...] | None = None,
        *,
        is_admin: bool = False,
    ) -> AccessScope:
        allowed = tuple(shared_circles_for_sql(list(circles) if circles else None))
        return cls(
            username=(username or "").strip() or None,
            circles=allowed,
            is_admin=bool(is_admin or ("admins" in allowed)),
        )

    @property
    def allowed_circles(self) -> list[str]:
        return list(self.circles)

    def domain_policy(self, domain: str | None) -> dict[str, Any]:
        dom = normalize_domain(domain, "household")
        policies = get_household_config().get("domain_policies") or {}
        pol = policies.get(dom)
        if isinstance(pol, dict):
            return pol
        return {"default_visibility": "household", "allowed_circles": ["household"]}

    def can_read_domain_shared(self, domain: str | None) -> bool:
        """Whether this user can read shared (non-private) records in `domain`."""
        if self.is_admin:
            return True
        pol = self.domain_policy(domain)
        policy_circles = shared_circles_for_sql(pol.get("allowed_circles") or ["household"])
        # If the domain explicitly restricts allowed_circles (e.g. finance -> ['parents']),
        # 'household' shouldn't bypass it unless 'household' is actually listed in the policy.
        raw_allowed = [
            normalize_circle(str(c), "")
            for c in (pol.get("allowed_circles") or ["household"])
            if str(c).strip()
        ]
        effective_policy = [c for c in raw_allowed if c and c != "private"] or ["household"]
        user_set = set(self.circles)
        return any(c in user_set for c in effective_policy)

    def shared_circles_for_domain(self, domain: str | None) -> list[str]:
        """Intersection of user's circles with the domain's allowed shared circles.

        Returns an empty list when the user cannot see shared records in this domain
        (they can still always see their own `private` / owned records).
        """
        if not domain or domain in ("", "all"):
            return self.allowed_circles
        if self.is_admin:
            return self.allowed_circles
        pol = self.domain_policy(domain)
        raw_allowed = [
            normalize_circle(str(c), "")
            for c in (pol.get("allowed_circles") or ["household"])
            if str(c).strip() and str(c).strip().lower() != "private"
        ]
        if not raw_allowed:
            return self.allowed_circles
        allowed_set = set(raw_allowed)
        # Note: if policy restricts e.g. finance -> ['parents'], a user with ['household']
        # gets [] so they only see their own private finance records, never shared ones.
        return [c for c in self.circles if c in allowed_set]

    def validate_write(
        self,
        *,
        visibility: str | None,
        domain: str | None = "household",
    ) -> tuple[str, str]:
        """Validate target (visibility, domain) against both user circles and domain_policies."""
        dom = normalize_domain(domain, "household")
        vis = validate_target_circle(visibility, self.allowed_circles, is_admin=self.is_admin)
        if vis == "private" or self.is_admin:
            return vis, dom

        pol = self.domain_policy(dom)
        raw_allowed = [
            normalize_circle(str(c), "")
            for c in (pol.get("allowed_circles") or ["household"])
            if str(c).strip() and str(c).strip().lower() != "private"
        ]
        if raw_allowed and vis not in raw_allowed:
            raise PermissionError(
                f"Domain '{dom}' only allows shared visibility in {raw_allowed} (got '{vis}')."
            )
        if raw_allowed and not any(c in self.circles for c in raw_allowed):
            raise PermissionError(f"You do not have permission to publish into the '{dom}' domain.")
        return vis, dom

    def can_mutate_or_delete(
        self,
        owner_user: str | None,
        ingested_by: str | None = None,
    ) -> bool:
        if self.is_admin:
            return True
        if not self.username:
            return False
        owner = (owner_user or ingested_by or "").strip().lower()
        return bool(owner) and owner == self.username.lower()

    def sql_read_predicate(
        self,
        alias: str = "",
        *,
        domain: str | None = None,
        owner_fallback: str | None = "ingested_by",
    ) -> tuple[str, tuple[Any, ...]]:
        """Build a parameterized SQL predicate for row-level read access."""
        prefix = f"{alias}." if alias else ""
        circles = self.shared_circles_for_domain(domain)
        if owner_fallback:
            owner_expr = f"COALESCE({prefix}owner_user, {prefix}{owner_fallback}, '')"
        else:
            owner_expr = f"COALESCE({prefix}owner_user, '')"
        sql = (
            f"({prefix}visibility = ANY(%s::text[]) "
            f"OR (%s::text IS NOT NULL AND lower({owner_expr}) = lower(%s)))"
        )
        return sql, (circles, self.username, self.username)
