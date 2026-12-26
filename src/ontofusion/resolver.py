"""Hybrid entity resolution: blocking, Fellegi-Sunter scorer, and optional Ollama tie-breaker."""

from __future__ import annotations

import json
import re
import time
from typing import Any

import httpx

from ontofusion.models import (
    AccountRecord,
    EntityCandidatePair,
    FeatureBreakdown,
    ResolutionDecision,
)

LEGAL_SUFFIXES = {
    "inc",
    "incorporated",
    "llc",
    "ltd",
    "limited",
    "corp",
    "corporation",
    "co",
    "company",
    "group",
    "holdings",
    "systems",
    "sys",
    "industries",
    "ind",
}

DIVISION_TOKENS = {
    "north",
    "south",
    "east",
    "west",
    "midwest",
    "pacific",
    "atlantic",
    "central",
    "northeast",
    "northwest",
    "southeast",
    "southwest",
}

UNIT_TOKENS = {
    "logistics",
    "fabrication",
    "hydraulics",
    "automation",
    "controls",
    "packaging",
    "robotics",
    "marine",
    "plastics",
}

COUNTRY_TOKENS = {
    "us",
    "usa",
    "canada",
    "ca",
    "mexico",
    "mx",
    "uk",
    "gb",
}

GENERIC_DOMAIN_STEMS = {"example", "com", "net", "org", "co", "io", "mail", "gmail"}

DEFAULT_GREY_LOW = 0.32
DEFAULT_GREY_HIGH = 0.72


def normalize_name(name: str) -> str:
    """Lowercase, strip punctuation and legal suffixes."""
    text = name.lower().replace("&", " and ")
    text = re.sub(r"[^a-z0-9\s]", " ", text)
    tokens = [t for t in text.split() if t and t not in LEGAL_SUFFIXES]
    return " ".join(tokens)


def normalize_phone(phone: str) -> str:
    digits = re.sub(r"\D", "", phone)
    return digits[-10:] if len(digits) >= 7 else digits


def domain_stem(domain: str) -> str:
    if not domain:
        return ""
    host = domain.lower().strip().removeprefix("https://").removeprefix("http://").split("/")[0]
    parts = [p for p in host.split(".") if p and p not in GENERIC_DOMAIN_STEMS]
    return parts[-1] if parts else host


def jaro_winkler(s1: str, s2: str) -> float:
    """Pure-Python Jaro-Winkler similarity in [0, 1]."""
    if s1 == s2:
        return 1.0
    len1, len2 = len(s1), len(s2)
    if len1 == 0 or len2 == 0:
        return 0.0

    match_dist = max(len1, len2) // 2 - 1
    match_dist = max(match_dist, 0)
    s1_matches = [False] * len1
    s2_matches = [False] * len2
    matches = 0

    for i in range(len1):
        start = max(0, i - match_dist)
        end = min(i + match_dist + 1, len2)
        for j in range(start, end):
            if s2_matches[j] or s1[i] != s2[j]:
                continue
            s1_matches[i] = True
            s2_matches[j] = True
            matches += 1
            break

    if matches == 0:
        return 0.0

    t = 0
    k = 0
    for i in range(len1):
        if not s1_matches[i]:
            continue
        while not s2_matches[k]:
            k += 1
        if s1[i] != s2[k]:
            t += 1
        k += 1
    transpositions = t / 2.0

    jaro = (matches / len1 + matches / len2 + (matches - transpositions) / matches) / 3.0
    prefix = 0
    for c1, c2 in zip(s1[:4], s2[:4], strict=False):
        if c1 == c2:
            prefix += 1
        else:
            break
    return jaro + prefix * 0.1 * (1.0 - jaro)


def token_overlap(a: str, b: str) -> float:
    ta = set(a.split())
    tb = set(b.split())
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def _distinct_conflict(raw_a: str, raw_b: str, vocab: set[str]) -> float:
    ta = {t for t in re.sub(r"[^a-z0-9\s]", " ", raw_a.lower()).split() if t in vocab}
    tb = {t for t in re.sub(r"[^a-z0-9\s]", " ", raw_b.lower()).split() if t in vocab}
    if ta and tb and ta != tb:
        return 1.0
    return 0.0


def blocking_keys(account: AccountRecord) -> set[str]:
    """Generate blocking keys to avoid full O(N^2) pairwise comparison."""
    keys: set[str] = set()
    norm = normalize_name(account.name)
    if norm:
        first_tok = norm.split()[0]
        if len(first_tok) >= 3:
            keys.add(f"tok:{first_tok[:5]}")
    for alias in [account.former_name, *account.aliases]:
        anorm = normalize_name(alias)
        if anorm:
            keys.add(f"tok:{anorm.split()[0][:5]}")
    phone = normalize_phone(account.phone)
    if len(phone) >= 7:
        keys.add(f"ph:{phone[-7:]}")
    if account.tax_id_suffix:
        keys.add(f"tax:{account.tax_id_suffix.strip()}")
    if account.erp_code:
        keys.add(f"erp:{account.erp_code.strip().lower()}")
    dom = domain_stem(account.domain)
    if dom:
        keys.add(f"dom:{dom}")
    return keys


def generate_candidate_pairs(
    erp_accounts: list[AccountRecord],
    crm_accounts: list[AccountRecord],
) -> list[EntityCandidatePair]:
    """Block ERP x CRM account records into deduplicated candidate pairs."""
    crm_index: dict[str, list[AccountRecord]] = {}
    for c in crm_accounts:
        for k in blocking_keys(c):
            crm_index.setdefault(k, []).append(c)

    seen_pairs: set[tuple[str, str]] = set()
    pairs: list[EntityCandidatePair] = []
    for erp in erp_accounts:
        candidates: list[AccountRecord] = []
        for k in blocking_keys(erp):
            candidates.extend(crm_index.get(k, []))
        for crm in candidates:
            key = (erp.record_id, crm.record_id)
            if key in seen_pairs:
                continue
            seen_pairs.add(key)
            pairs.append(
                EntityCandidatePair(
                    pair_id=f"{erp.record_id}__{crm.record_id}",
                    bucket="ambiguous_match",
                    left=erp,
                    right=crm,
                    label=False,
                )
            )
    return pairs


def compute_features(left: AccountRecord, right: AccountRecord) -> FeatureBreakdown:
    ln = normalize_name(left.name)
    rn = normalize_name(right.name)
    jw = jaro_winkler(ln, rn)
    to = token_overlap(ln, rn)

    former_candidates_l = [left.former_name, *left.aliases]
    former_candidates_r = [right.former_name, *right.aliases]
    former_hit = 0.0
    for fl in former_candidates_l:
        if fl and jaro_winkler(normalize_name(fl), rn) >= 0.88:
            former_hit = 1.0
    for fr in former_candidates_r:
        if fr and jaro_winkler(normalize_name(fr), ln) >= 0.88:
            former_hit = 1.0

    ld = domain_stem(left.domain)
    rd = domain_stem(right.domain)
    dom_match = 1.0 if (ld and rd and ld == rd) else 0.0

    lp = normalize_phone(left.phone)
    rp = normalize_phone(right.phone)
    phone_match = 1.0 if (len(lp) >= 7 and lp == rp) else 0.0

    if left.tax_id_suffix and right.tax_id_suffix:
        tax_match = 1.0 if left.tax_id_suffix == right.tax_id_suffix else -1.0
    else:
        tax_match = 0.0

    if left.erp_code and right.erp_code:
        erp_match = 1.0 if left.erp_code.lower() == right.erp_code.lower() else -1.0
    else:
        erp_match = 0.0

    if left.city and right.city and left.state and right.state:
        loc_match = (
            1.0
            if (
                left.city.lower() == right.city.lower()
                and left.state.lower() == right.state.lower()
            )
            else -0.5
        )
    else:
        loc_match = 0.0

    div_conflict = _distinct_conflict(left.name, right.name, DIVISION_TOKENS)
    country_conflict = (
        1.0
        if (left.country and right.country and left.country.upper() != right.country.upper())
        else _distinct_conflict(left.name, right.name, COUNTRY_TOKENS)
    )
    unit_conflict = _distinct_conflict(left.name, right.name, UNIT_TOKENS)

    return FeatureBreakdown(
        name_jaro_winkler=round(jw, 4),
        name_token_overlap=round(to, 4),
        former_name_match=former_hit,
        domain_match=dom_match,
        phone_match=phone_match,
        tax_id_match=tax_match,
        erp_code_match=erp_match,
        location_match=loc_match,
        division_conflict=div_conflict,
        country_conflict=country_conflict,
        unit_conflict=unit_conflict,
    )


def score_fellegi_sunter(features: FeatureBreakdown) -> float:
    """Weighted Fellegi-Sunter-style probability-like score clamped to [0, 1]."""
    score = 0.12
    score += 0.28 * features.name_jaro_winkler
    score += 0.14 * features.name_token_overlap
    score += 0.26 * features.former_name_match
    score += 0.18 * features.domain_match
    score += 0.24 * features.phone_match
    score += 0.30 * features.tax_id_match
    score += 0.25 * features.erp_code_match
    score += 0.08 * features.location_match
    # Explicit subsidiary/division conflict penalties
    score -= 0.42 * features.division_conflict
    score -= 0.45 * features.country_conflict
    score -= 0.30 * features.unit_conflict
    return round(max(0.0, min(1.0, score)), 4)


def resolve_exact(pair: EntityCandidatePair) -> ResolutionDecision:
    """Simple exact-key baseline: exact normalized name or exact tax ID suffix."""
    t0 = time.perf_counter()
    ln = normalize_name(pair.left.name)
    rn = normalize_name(pair.right.name)
    exact_name = bool(ln and rn and ln == rn)
    exact_tax = bool(
        pair.left.tax_id_suffix
        and pair.right.tax_id_suffix
        and pair.left.tax_id_suffix == pair.right.tax_id_suffix
    )
    matched = exact_name or exact_tax
    return ResolutionDecision(
        pair_id=pair.pair_id,
        left_id=pair.left.record_id,
        right_id=pair.right.record_id,
        method="exact",
        model="exact-key",
        score=1.0 if matched else 0.0,
        decision="match" if matched else "no_match",
        predicted_match=matched,
        latency_ms=round((time.perf_counter() - t0) * 1000, 3),
    )


def resolve_fuzzy(
    pair: EntityCandidatePair,
    grey_low: float = DEFAULT_GREY_LOW,
    grey_high: float = DEFAULT_GREY_HIGH,
    binary_threshold: float = 0.55,
) -> ResolutionDecision:
    """Deterministic weighted fuzzy scorer baseline (Fellegi-Sunter-style)."""
    t0 = time.perf_counter()
    feats = compute_features(pair.left, pair.right)
    score = score_fellegi_sunter(feats)
    in_grey = grey_low < score < grey_high
    predicted = score >= binary_threshold
    if score >= grey_high:
        decision = "match"
    elif score <= grey_low:
        decision = "no_match"
    else:
        decision = "review"
    return ResolutionDecision(
        pair_id=pair.pair_id,
        left_id=pair.left.record_id,
        right_id=pair.right.record_id,
        method="fuzzy",
        model="fellegi-sunter-rules",
        score=score,
        decision=decision,
        predicted_match=predicted,
        grey_zone=in_grey,
        latency_ms=round((time.perf_counter() - t0) * 1000, 3),
        features=feats,
    )


def _build_llm_prompt(pair: EntityCandidatePair, feats: FeatureBreakdown, score: float) -> str:
    left = pair.left.model_dump(
        include={
            "name",
            "former_name",
            "domain",
            "city",
            "state",
            "country",
            "phone",
            "tax_id_suffix",
            "parent_name",
            "notes",
        }
    )
    right = pair.right.model_dump(
        include={
            "name",
            "former_name",
            "domain",
            "city",
            "state",
            "country",
            "phone",
            "tax_id_suffix",
            "parent_name",
            "notes",
        }
    )
    return (
        "You are an enterprise entity resolution adjudicator.\n"
        "Decide whether Account A and Account B represent the SAME legal billing entity.\n"
        "Watch out for sister subsidiaries (different regional divisions like North/South, "
        "East/West, US/Canada, or different operating units under the same parent brand). "
        "Sister subsidiaries MUST be classified as no_match.\n"
        "Rebrands, abbreviations, typos, or DBA renames sharing phone, tax ID, former name, "
        "or domain in the same city are usually match.\n\n"
        f"Account A: {json.dumps(left)}\n"
        f"Account B: {json.dumps(right)}\n"
        f"Rule score: {score:.3f} (grey zone)\n"
        f"Signals: {json.dumps(feats.model_dump())}\n\n"
        'Respond strictly with valid JSON: {"decision": "match" | "no_match", '
        '"confidence": 0.0-1.0, "reason": "short sentence"}'
    )


def resolve_hybrid(
    pair: EntityCandidatePair,
    model: str = "llama3.2:latest",
    ollama_url: str = "http://127.0.0.1:11434",
    grey_low: float = DEFAULT_GREY_LOW,
    grey_high: float = DEFAULT_GREY_HIGH,
    timeout_s: float = 45.0,
) -> ResolutionDecision:
    """Hybrid deterministic + local Ollama LLM grey-zone tie-breaker."""
    t0 = time.perf_counter()
    feats = compute_features(pair.left, pair.right)
    score = score_fellegi_sunter(feats)

    if score >= grey_high:
        return ResolutionDecision(
            pair_id=pair.pair_id,
            left_id=pair.left.record_id,
            right_id=pair.right.record_id,
            method="hybrid",
            model=model,
            score=score,
            decision="match",
            predicted_match=True,
            grey_zone=False,
            latency_ms=round((time.perf_counter() - t0) * 1000, 3),
            features=feats,
        )

    if score <= grey_low:
        return ResolutionDecision(
            pair_id=pair.pair_id,
            left_id=pair.left.record_id,
            right_id=pair.right.record_id,
            method="hybrid",
            model=model,
            score=score,
            decision="no_match",
            predicted_match=False,
            grey_zone=False,
            latency_ms=round((time.perf_counter() - t0) * 1000, 3),
            features=feats,
        )

    # Grey zone: escalate to local Ollama
    prompt = _build_llm_prompt(pair, feats, score)
    payload: dict[str, Any] = {
        "model": model,
        "prompt": prompt,
        "stream": False,
        "format": "json",
        "options": {"temperature": 0.0, "num_predict": 120},
    }
    try:
        with httpx.Client(timeout=timeout_s) as client:
            resp = client.post(f"{ollama_url.rstrip('/')}/api/generate", json=payload)
            resp.raise_for_status()
            data = resp.json()
    except Exception as exc:
        return ResolutionDecision(
            pair_id=pair.pair_id,
            left_id=pair.left.record_id,
            right_id=pair.right.record_id,
            method="hybrid",
            model=model,
            score=score,
            decision="review",
            predicted_match=score >= 0.55,
            grey_zone=True,
            llm_called=True,
            llm_parse_ok=False,
            latency_ms=round((time.perf_counter() - t0) * 1000, 3),
            error=str(exc),
            features=feats,
        )

    raw_text = str(data.get("response", "")).strip()
    prompt_tokens = int(data.get("prompt_eval_count") or 0)
    completion_tokens = int(data.get("eval_count") or 0)
    llm_dec: str | None = None
    llm_conf: float | None = None
    llm_reason: str | None = None
    parse_ok = False
    error_msg: str | None = None

    try:
        parsed = json.loads(raw_text)
        raw_d = str(parsed.get("decision", "")).strip().lower()
        if raw_d in {"match", "no_match"}:
            llm_dec = raw_d
            parse_ok = True
        elif raw_d == "review":
            llm_dec = "review"
            parse_ok = True
        else:
            error_msg = f"Invalid decision value: {raw_d!r}"
        if "confidence" in parsed:
            llm_conf = max(0.0, min(1.0, float(parsed["confidence"])))
        llm_reason = str(parsed.get("reason", ""))[:240]
    except Exception as exc:
        error_msg = f"JSON parse error: {exc}"

    if parse_ok and llm_dec == "match":
        decision: Any = "match"
        predicted = True
    elif parse_ok and llm_dec == "no_match":
        decision = "no_match"
        predicted = False
    else:
        decision = "review"
        predicted = score >= 0.55

    return ResolutionDecision(
        pair_id=pair.pair_id,
        left_id=pair.left.record_id,
        right_id=pair.right.record_id,
        method="hybrid",
        model=model,
        score=score,
        decision=decision,
        predicted_match=predicted,
        grey_zone=True,
        llm_called=True,
        llm_raw_decision=llm_dec,
        llm_confidence=llm_conf,
        llm_reason=llm_reason,
        llm_parse_ok=parse_ok,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        latency_ms=round((time.perf_counter() - t0) * 1000, 3),
        error=error_msg,
        features=feats,
    )
