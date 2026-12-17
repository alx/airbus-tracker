#!/usr/bin/env python3
"""Verdict semantics for claim validation (org-fbw3.34.7).

This module exists because the dangerous failure mode of a validation tool is
implying a published claim is FALSE because this project did not observe it.
Absence of observation is not absence of activity, so "we saw nothing" must be
distinguishable from "the claim is wrong".

Verdicts are exhaustive and each means something specific:

  SUPPORTED       observed evidence meets the predicate
  CONTRADICTED    observed evidence actively conflicts WITH POSITIVE COVERAGE
  INCONCLUSIVE    coverage exists but the evidence is too thin to decide
  NOT_OBSERVABLE  the claim cannot be tested with this dataset at all

The two rules that keep this honest:

1. A site outside observation coverage yields NOT_OBSERVABLE, NEVER CONTRADICTED.
2. A forward TARGET ("rate 12/month in 2028") is not a claim about observed
   activity, so it is NOT_OBSERVABLE for achievement, whatever we count.

Pure functions only: no I/O, no DuckDB, so the rules are unit-testable without
touching the archive.
"""
from __future__ import annotations

from enum import StrEnum


class Verdict(StrEnum):
    SUPPORTED = "SUPPORTED"
    CONTRADICTED = "CONTRADICTED"
    INCONCLUSIVE = "INCONCLUSIVE"
    NOT_OBSERVABLE = "NOT_OBSERVABLE"


# Claim kinds this project can test, and what makes each testable.
KIND_SITE_LINKAGE = "site_linkage"
KIND_SITE_ACTIVITY = "site_activity"
KIND_ROUTE_PERSISTENCE = "route_persistence"
KIND_CONCENTRATION = "concentration"
KIND_DELIVERY_RECONCILIATION = "delivery_reconciliation"

# claim_type: what the claim asserts about time.
TYPE_ACHIEVEMENT = "ACHIEVEMENT"
TYPE_TARGET = "TARGET"
TYPE_CAPABILITY = "CAPABILITY"


def is_testable(claim: dict, covered: str = "LFBO") -> tuple[bool, str]:
    """Can this claim be tested with this dataset at all?

    Returns (testable, reason). A claim that is not testable must produce
    NOT_OBSERVABLE, and the reason must be recorded so the output explains
    itself rather than silently saying "unverified".

    `covered` is the ICAO of the site this run can actually observe. It is a
    parameter rather than a constant so the module stays pure (no config read)
    and so a second site can pass its own.
    """
    if claim.get("observable") is False:
        return False, "claim is marked not observable by the register"

    ctype = (claim.get("claim_type") or "").upper()
    if ctype == TYPE_TARGET:
        return False, (
            "a forward production target is not a claim about observed "
            "activity; it cannot be confirmed or refuted by observations")

    site = (claim.get("params") or {}).get("site")
    if site and not _site_in_coverage(site, covered):
        return False, (
            f"site {site} is outside this dataset's observation coverage; "
            "absence of observation proves nothing")

    return True, "claim is testable"


def _site_in_coverage(site: str, covered: str = "LFBO") -> bool:
    """Is `site` inside the area this project can actually observe?

    Only the observed site sits inside its 30 km circle. Other Airbus sites are
    visible only when an aircraft's trace happens to cover a departure or
    arrival there, so a site is treated as covered only if the evidence says
    so - never assumed.
    """
    return site.upper() == covered.upper()


def evaluate(claim: dict, evidence: dict | None = None,
             covered: str = "LFBO") -> dict:
    """Return {verdict, reason, evidence} for one claim.

    `evidence` is caller-supplied counts (for example observed movements
    touching a site). It is never inferred here: this function does not decide
    what was observed, only what the numbers mean.
    """
    evidence = evidence or {}
    testable, why = is_testable(claim, covered)
    if not testable:
        return {"verdict": Verdict.NOT_OBSERVABLE, "reason": why,
                "evidence": evidence}

    observed = evidence.get("observed_count")
    min_sample = int((claim.get("params") or {}).get("min_sample", 3))
    kind = claim.get("kind")

    if kind == KIND_CONCENTRATION:
        share = evidence.get("share_pct")
        threshold = float((claim.get("params") or {}).get("threshold_pct", 0))
        if share is None:
            return _inconclusive(claim, evidence, "no concentration measured")
        if share >= threshold:
            return {"verdict": Verdict.SUPPORTED,
                    "reason": f"observed share {share}% >= threshold {threshold}%",
                    "evidence": evidence}
        return {"verdict": Verdict.CONTRADICTED,
                "reason": f"observed share {share}% < threshold {threshold}%",
                "evidence": evidence}

    # Presence-style claims: did the evidence show any movement at all?
    if observed is None:
        return _inconclusive(claim, evidence, "no observation available")

    if observed >= min_sample:
        return {"verdict": Verdict.SUPPORTED,
                "reason": f"{observed} observations >= minimum {min_sample}",
                "evidence": evidence}

    # Below the minimum sample we cannot decide either way. Reaching CONTRADICTED
    # here would assert the claim is wrong purely because our sample is small.
    if observed == 0 and _has_positive_coverage(evidence):
        return {"verdict": Verdict.CONTRADICTED,
                "reason": (
                    "zero observations while the site had full coverage in the "
                    "window, which conflicts with the claim"),
                "evidence": evidence}

    return _inconclusive(claim, evidence,
                         f"only {observed} observations (minimum {min_sample})")


def _has_positive_coverage(evidence: dict) -> bool:
    """Did we actually look? CONTRADICTED requires proof of coverage.

    Without this, an empty result from a day with no data would read as "the
    claim is false", which is the exact failure this module exists to prevent.
    """
    days = evidence.get("coverage_days")
    return bool(days) and int(days) > 0


def _inconclusive(claim: dict, evidence: dict, reason: str) -> dict:
    return {"verdict": Verdict.INCONCLUSIVE, "reason": reason,
            "evidence": evidence}
