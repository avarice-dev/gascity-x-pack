#!/usr/bin/env python3
"""Schema and consistency validators for the research workflow.

Supports six YAML-frontmatter markdown schemas:
  - research.scope.v1    (scope -> scope.md)
  - research.evidence.v1 (light/deep investigation lanes -> evidence-*.md)
  - research.spike.v1    (deep-spike -> spike.md)
  - research.gap_fill.v1 (deep-review gap-fill -> gap-fill.md)
  - research.dossier.v1  (synthesize / revise / finalize -> dossier.md)
  - research.review.v1   (light-verify / fact-check / adversarial-critique -> review-*.md)
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import re
import sys
from pathlib import Path
from typing import Any

_PARENT_DIR = str(Path(__file__).resolve().parent.parent)
if _PARENT_DIR not in sys.path:
    sys.path.insert(0, _PARENT_DIR)

from gc_ops import YamlError, parse_yaml_strict

SLUG_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$")
CITATION_RE = re.compile(
    r"("
    r"https?://\S+"
    r"|commit\s+[0-9a-fA-F]{7,40}\b"
    r"|(?:[A-Za-z0-9_.-]+/)+[A-Za-z0-9_.-]+\.[A-Za-z][A-Za-z0-9]{0,7}(?::\d+(?:-\d+)?)?\b"
    r"|(?:^|[\s(`\"',;])\.[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*(?::\d+(?:-\d+)?)?(?=$|[\s)`\"',;])"
    r"|\b[A-Za-z0-9_.-]+\.(?:md|toml|yaml|yml|json|jsonl|py|sh|bash|go|rs|ts|tsx|js|jsx|c|h|cpp|hpp|sql|txt|cfg|ini|lock|xml|html|css|tf|hcl|proto|graphql)(?::\d+(?:-\d+)?)?\b"
    r"|\b(?:Makefile|Dockerfile|AGENTS\.md|README\.md)(?::\d+(?:-\d+)?)?\b"
    r")"
)
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")

VALID_OUTPUT_MODES = ("report", "grill-me")

DOSSIER_REPORT_SECTIONS = [
    "Executive Summary",
    "Verified Findings & Evidence",
    "Analysis & Synthesis",
    "Caveats, Limitations & Related Context",
    "Open Unknowns & Assumptions",
    "Sources & Citations",
]

DOSSIER_GRILL_ME_SECTIONS = [
    "Executive Summary",
    "Verified Findings & Evidence",
    "Decision Matrix",
    "Risks, Constraints & Non-Goals",
    "Open Unknowns & Assumptions",
    "Sources & Citations",
]


def is_strict_int(val: Any) -> bool:
    return type(val) is int


def is_strict_bool(val: Any) -> bool:
    return type(val) is bool


def is_nonempty_str(val: Any) -> bool:
    return isinstance(val, str) and bool(val.strip())


def parse_frontmatter(path: Path) -> tuple[dict[str, Any], str]:
    if not path.is_file():
        raise ValueError(f"{path}: artifact file does not exist")
    text = path.read_text(encoding="utf-8")
    if not text.startswith("---\n") and not text.startswith("---\r\n"):
        raise ValueError(f"{path}: missing opening YAML frontmatter delimiter '---'")
    lines = text.splitlines()
    end_idx = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    if end_idx is None:
        raise ValueError(f"{path}: missing closing YAML frontmatter delimiter '---'")
    fm_raw = "\n".join(lines[1:end_idx])
    body = "\n".join(lines[end_idx + 1 :])
    try:
        data = parse_yaml_strict(fm_raw)
    except YamlError as exc:
        raise ValueError(f"{path}: invalid YAML frontmatter: {exc}") from exc
    if not isinstance(data, dict):
        raise TypeError(f"{path}: YAML frontmatter must be a mapping")
    return data, body


def extract_h2_sections(body: str) -> dict[str, str]:
    """Extract top-level '## Heading' sections while ignoring fenced code blocks."""
    sections: dict[str, list[str]] = {}
    current: str | None = None
    in_fence = False
    fence_char = ""
    fence_len = 0

    for line in body.splitlines():
        stripped = line.lstrip()
        if not in_fence:
            m_open = re.match(r"^(`{3,}|~{3,})", stripped)
            if m_open:
                in_fence = True
                fence_char = m_open.group(1)[0]
                fence_len = len(m_open.group(1))
                if current is not None:
                    sections[current].append(line)
                continue
        else:
            m_close = re.match(rf"^{re.escape(fence_char)}{{{fence_len},}}\s*$", stripped)
            if m_close:
                in_fence = False
            if current is not None:
                sections[current].append(line)
            continue

        if line.startswith("## "):
            heading = line[3:].strip()
            current = heading
            sections.setdefault(current, [])
        elif current is not None:
            sections[current].append(line)

    return {k: "\n".join(v).strip() for k, v in sections.items()}


def validate_str_list(
    val: Any, field: str, errors: list[str], *, min_items: int = 0
) -> list[str]:
    if not isinstance(val, list):
        errors.append(f"{field} must be a list")
        return []
    if len(val) < min_items:
        errors.append(f"{field} must contain at least {min_items} item(s)")
    out: list[str] = []
    for idx, item in enumerate(val):
        if not is_nonempty_str(item):
            errors.append(f"{field}[{idx}] must be a non-empty string")
        else:
            out.append(item.strip())
    return out


def validate_claims_list(
    val: Any, field: str, errors: list[str], *, allow_empty: bool = False
) -> list[dict[str, Any]]:
    if not isinstance(val, list):
        errors.append(f"{field} must be a list")
        return []
    if not allow_empty and len(val) == 0:
        errors.append(f"{field} must contain at least 1 claim")
    out: list[dict[str, Any]] = []
    for idx, item in enumerate(val):
        if not isinstance(item, dict):
            errors.append(f"{field}[{idx}] must be a mapping")
            continue
        if not is_nonempty_str(item.get("claim")):
            errors.append(f"{field}[{idx}].claim must be a non-empty string")
        conf = item.get("confidence")
        if conf not in ("high", "medium", "low"):
            errors.append(f"{field}[{idx}].confidence must be high|medium|low, got {conf!r}")
        src = item.get("source")
        if not is_nonempty_str(src):
            errors.append(f"{field}[{idx}].source must be a non-empty string")
        elif not CITATION_RE.search(src):
            errors.append(
                f"{field}[{idx}].source must cite a URL (https://...), repo file path, or git commit SHA, got {src!r}"
            )
        out.append(item)
    return out


def validate_scope(
    path: Path,
    expected_depth: str,
    expected_slug: str,
    run_spike: str,
    expected_output_mode: str = "",
) -> list[str]:
    errors: list[str] = []
    try:
        fm, body = parse_frontmatter(path)
    except (OSError, UnicodeDecodeError, ValueError, TypeError) as exc:
        return [str(exc)]

    if fm.get("schema") != "research.scope.v1":
        errors.append(f"schema must be 'research.scope.v1', got {fm.get('schema')!r}")
    if not is_nonempty_str(fm.get("topic")):
        errors.append("topic must be a non-empty string")

    depth = fm.get("depth")
    if depth not in ("light", "deep"):
        errors.append(f"depth must be light|deep, got {depth!r}")
    elif expected_depth and depth != expected_depth:
        errors.append(f"depth mismatch: expected {expected_depth!r}, got {depth!r}")

    output_mode = fm.get("output_mode")
    if output_mode not in VALID_OUTPUT_MODES:
        errors.append(f"output_mode must be report|grill-me, got {output_mode!r}")
    elif expected_output_mode and output_mode != expected_output_mode:
        errors.append(
            f"output_mode mismatch: expected {expected_output_mode!r}, got {output_mode!r}"
        )
    effective_mode = (
        expected_output_mode
        if expected_output_mode in VALID_OUTPUT_MODES
        else (output_mode if output_mode in VALID_OUTPUT_MODES else "report")
    )

    slug = fm.get("slug")
    if not is_nonempty_str(slug) or not SLUG_RE.match(slug):
        errors.append(f"slug must be kebab-case [a-z0-9-] (1-64 chars), got {slug!r}")
    elif expected_slug and slug != expected_slug:
        errors.append(f"slug mismatch: expected {expected_slug!r}, got {slug!r}")

    validate_str_list(fm.get("questions"), "questions", errors, min_items=1)
    if effective_mode == "grill-me":
        validate_str_list(fm.get("decision_axes"), "decision_axes", errors, min_items=1)
    elif "decision_axes" in fm and fm.get("decision_axes") is not None:
        validate_str_list(fm.get("decision_axes"), "decision_axes", errors, min_items=0)

    spike_needed = fm.get("spike_needed")
    if not is_strict_bool(spike_needed):
        errors.append(f"spike_needed must be a boolean, got {spike_needed!r}")
    else:
        if depth == "light" and spike_needed:
            errors.append("spike_needed must be false when depth is 'light'")
        if depth == "deep":
            if run_spike == "always" and not spike_needed:
                errors.append("spike_needed must be true when run_spike is 'always'")
            if run_spike == "never" and spike_needed:
                errors.append("spike_needed must be false when run_spike is 'never'")
        if spike_needed:
            spec = fm.get("spike_spec")
            if not isinstance(spec, dict):
                errors.append("spike_spec mapping is required when spike_needed is true")
            else:
                spike_errors = [
                    f"spike_spec.{key} must be a non-empty string"
                    for key in ("hypothesis", "method", "success_signal")
                    if not is_nonempty_str(spec.get(key))
                ]
                errors.extend(spike_errors)

    if len(body.strip()) < 50:
        errors.append("scope body must be at least 50 characters of markdown")

    return errors


def validate_evidence(path: Path, expected_depth: str, expected_lane: str) -> list[str]:
    errors: list[str] = []
    try:
        fm, body = parse_frontmatter(path)
    except (OSError, UnicodeDecodeError, ValueError, TypeError) as exc:
        return [str(exc)]

    if fm.get("schema") != "research.evidence.v1":
        errors.append(f"schema must be 'research.evidence.v1', got {fm.get('schema')!r}")

    lane = fm.get("lane")
    if not is_nonempty_str(lane):
        errors.append("lane must be a non-empty string")
    elif expected_lane and lane != expected_lane:
        errors.append(f"lane mismatch: expected {expected_lane!r}, got {lane!r}")

    depth = fm.get("depth")
    if depth not in ("light", "deep"):
        errors.append(f"depth must be light|deep, got {depth!r}")
    elif expected_depth and depth != expected_depth:
        errors.append(f"depth mismatch: expected {expected_depth!r}, got {depth!r}")

    unknowns = validate_str_list(fm.get("unknowns"), "unknowns", errors, min_items=0)
    claims = validate_claims_list(fm.get("claims"), "claims", errors, allow_empty=True)
    if len(claims) == 0 and len(unknowns) == 0:
        errors.append("claims may only be empty when unknowns explains why no evidence was found")

    if len(body.strip()) < 100:
        errors.append("evidence body must be at least 100 characters of markdown")

    return errors


def validate_spike(path: Path, scope_path: str) -> list[str]:
    errors: list[str] = []
    try:
        fm, body = parse_frontmatter(path)
    except (OSError, UnicodeDecodeError, ValueError, TypeError) as exc:
        return [str(exc)]

    if fm.get("schema") != "research.spike.v1":
        errors.append(f"schema must be 'research.spike.v1', got {fm.get('schema')!r}")

    status = fm.get("status")
    if status not in ("ran", "skipped"):
        errors.append(f"status must be ran|skipped, got {status!r}")

    verdict = fm.get("verdict")
    if verdict not in ("confirmed", "refuted", "inconclusive", "skipped"):
        errors.append(
            f"verdict must be confirmed|refuted|inconclusive|skipped, got {verdict!r}"
        )

    if not isinstance(fm.get("hypothesis"), str):
        errors.append("hypothesis must be a string")

    if status == "ran":
        if not is_nonempty_str(fm.get("hypothesis")):
            errors.append("hypothesis must be non-empty when status is 'ran'")
        if verdict == "skipped":
            errors.append("verdict cannot be 'skipped' when status is 'ran'")
        if not is_nonempty_str(fm.get("command_or_env")):
            errors.append("command_or_env must be non-empty when status is 'ran'")
        if not is_nonempty_str(fm.get("result_summary")):
            errors.append("result_summary must be non-empty when status is 'ran'")
    elif status == "skipped" and verdict != "skipped":
        errors.append("verdict must be 'skipped' when status is 'skipped'")

    if scope_path:
        sp = Path(scope_path)
        if sp.is_file():
            with contextlib.suppress(OSError, UnicodeDecodeError, ValueError, TypeError):
                sfm, _ = parse_frontmatter(sp)
                needed = sfm.get("spike_needed")
                if needed is True and status == "skipped":
                    errors.append("spike status is 'skipped' but scope.md has spike_needed: true")
                elif needed is False and status == "ran":
                    errors.append("spike status is 'ran' but scope.md has spike_needed: false")

    if len(body.strip()) < 30:
        errors.append("spike body must be at least 30 characters of markdown")

    return errors


def _binding_errors(fm: dict[str, Any], workflow_id: str, attempt: int) -> list[str]:
    """Deep-review artifacts count only for the workflow and attempt they name."""
    errors: list[str] = []
    got_workflow = fm.get("workflow_id")
    if not is_nonempty_str(got_workflow) or got_workflow != workflow_id:
        errors.append(f"workflow_id {got_workflow!r} does not match {workflow_id!r}")
    got_attempt = fm.get("attempt")
    if not is_strict_int(got_attempt) or got_attempt < 1 or got_attempt != attempt:
        errors.append(f"attempt {got_attempt!r} does not match the current attempt {attempt}")
    return errors


def validate_gap_fill(path: Path, dossier_path: str, workflow_id: str, attempt: int) -> list[str]:
    errors: list[str] = []
    try:
        fm, body = parse_frontmatter(path)
    except (OSError, UnicodeDecodeError, ValueError, TypeError) as exc:
        return [str(exc)]

    if fm.get("schema") != "research.gap_fill.v1":
        errors.append(f"schema must be 'research.gap_fill.v1', got {fm.get('schema')!r}")

    status = fm.get("status")
    if status not in ("ran", "skipped"):
        errors.append(f"status must be ran|skipped, got {status!r}")

    gaps = validate_str_list(fm.get("gaps_addressed"), "gaps_addressed", errors, min_items=0)
    unknowns = validate_str_list(
        fm.get("remaining_unknowns"), "remaining_unknowns", errors, min_items=0
    )
    claims = validate_claims_list(fm.get("claims"), "claims", errors, allow_empty=True)

    if status == "ran" and not gaps and not claims and not unknowns:
        errors.append(
            "when status is 'ran', at least one of gaps_addressed, claims, or remaining_unknowns must be non-empty"
        )
    if status == "skipped" and (gaps or claims):
        errors.append("when status is 'skipped', gaps_addressed and claims must be empty []")

    errors.extend(_binding_errors(fm, workflow_id, attempt))
    if status == "skipped":
        # Skipping is allowed only when both reviews approved exactly this dossier in this attempt.
        for stage, name in (("fact-check", "review-fact-check.md"), ("adversarial-critique", "review-adversarial.md")):
            errors.extend(
                f"skipped gap-fill needs an approved {name}: {err}"
                for err in validate_review(path.parent / name, stage, True, dossier_path, workflow_id, attempt)
            )

    if len(body.strip()) < 20:
        errors.append("gap-fill body must be at least 20 characters of markdown")

    return errors


def validate_dossier(
    path: Path,
    expected_depth: str,
    expected_slug: str,
    expected_output_mode: str = "",
) -> list[str]:
    errors: list[str] = []
    try:
        fm, body = parse_frontmatter(path)
    except (OSError, UnicodeDecodeError, ValueError, TypeError) as exc:
        return [str(exc)]

    if fm.get("schema") != "research.dossier.v1":
        errors.append(f"schema must be 'research.dossier.v1', got {fm.get('schema')!r}")
    if not is_nonempty_str(fm.get("topic")):
        errors.append("topic must be a non-empty string")

    depth = fm.get("depth")
    if depth not in ("light", "deep"):
        errors.append(f"depth must be light|deep, got {depth!r}")
    elif expected_depth and depth != expected_depth:
        errors.append(f"depth mismatch: expected {expected_depth!r}, got {depth!r}")

    output_mode = fm.get("output_mode")
    if output_mode not in VALID_OUTPUT_MODES:
        errors.append(f"output_mode must be report|grill-me, got {output_mode!r}")
    elif expected_output_mode and output_mode != expected_output_mode:
        errors.append(
            f"output_mode mismatch: expected {expected_output_mode!r}, got {output_mode!r}"
        )
    effective_mode = (
        expected_output_mode
        if expected_output_mode in VALID_OUTPUT_MODES
        else (output_mode if output_mode in VALID_OUTPUT_MODES else "report")
    )

    slug = fm.get("slug")
    if not is_nonempty_str(slug) or not SLUG_RE.match(slug):
        errors.append(f"slug must be kebab-case [a-z0-9-] (1-64 chars), got {slug!r}")
    elif expected_slug and slug != expected_slug:
        errors.append(f"slug mismatch: expected {expected_slug!r}, got {slug!r}")

    sources_count = fm.get("sources_count")
    if not is_strict_int(sources_count) or sources_count < 1:
        errors.append(f"sources_count must be an integer >= 1, got {sources_count!r}")

    dps = fm.get("decision_points")
    if effective_mode == "grill-me":
        if not isinstance(dps, list) or len(dps) < 1:
            errors.append("decision_points must be a non-empty list in grill-me mode")
    elif dps is not None and not isinstance(dps, list):
        errors.append("decision_points must be a list when present")

    if isinstance(dps, list):
        for idx, dp in enumerate(dps):
            if not isinstance(dp, dict):
                errors.append(f"decision_points[{idx}] must be a mapping")
                continue
            errors.extend(
                f"decision_points[{idx}].{key} must be a non-empty string"
                for key in ("id", "title", "recommendation")
                if not is_nonempty_str(dp.get(key))
            )
            opts = dp.get("options")
            if not isinstance(opts, list) or len(opts) < 2:
                errors.append(f"decision_points[{idx}].options must be a list with >= 2 options")
            else:
                for oidx, opt in enumerate(opts):
                    if not is_nonempty_str(opt):
                        errors.append(
                            f"decision_points[{idx}].options[{oidx}] must be a non-empty string"
                        )

    required_sections = (
        DOSSIER_GRILL_ME_SECTIONS if effective_mode == "grill-me" else DOSSIER_REPORT_SECTIONS
    )
    sections = extract_h2_sections(body)
    for req in required_sections:
        if req not in sections:
            errors.append(f"missing required section heading: '## {req}'")
        elif len(sections[req]) < 20:
            errors.append(f"section '## {req}' must have at least 20 characters of content")

    return errors


def validate_review(
    path: Path,
    expected_stage: str,
    require_approved: bool,
    dossier_path: str,
    workflow_id: str,
    attempt: int,
) -> list[str]:
    errors: list[str] = []
    try:
        fm, body = parse_frontmatter(path)
    except (OSError, UnicodeDecodeError, ValueError, TypeError) as exc:
        return [str(exc)]

    if fm.get("schema") != "research.review.v1":
        errors.append(f"schema must be 'research.review.v1', got {fm.get('schema')!r}")

    stage = fm.get("stage")
    if not is_nonempty_str(stage):
        errors.append("stage must be a non-empty string")
    elif expected_stage and stage != expected_stage:
        errors.append(f"stage mismatch: expected {expected_stage!r}, got {stage!r}")

    errors.extend(_binding_errors(fm, workflow_id, attempt))
    status = fm.get("status")
    if status not in ("approved", "gaps_found"):
        errors.append(f"status must be approved|gaps_found, got {status!r}")

    blocking = validate_str_list(fm.get("blocking_gaps"), "blocking_gaps", errors, min_items=0)
    unverified = validate_str_list(
        fm.get("unverified_claims"), "unverified_claims", errors, min_items=0
    )

    if status == "approved" and (blocking or unverified):
        errors.append(
            "status is 'approved' but blocking_gaps or unverified_claims is non-empty"
        )
    if status == "gaps_found" and not blocking and not unverified:
        errors.append(
            "status is 'gaps_found' but both blocking_gaps and unverified_claims are empty"
        )
    if require_approved and status != "approved":
        errors.append(f"terminal review requires status 'approved', got {status!r}")

    if dossier_path:
        dp = Path(dossier_path)
        if not dp.is_file():
            errors.append(f"referenced dossier does not exist: {dossier_path}")
        else:
            expected_sha = hashlib.sha256(dp.read_bytes()).hexdigest()
            got_sha = fm.get("dossier_sha256")
            if not is_nonempty_str(got_sha) or not SHA256_RE.match(got_sha):
                errors.append(
                    f"dossier_sha256 must be a 64-char lowercase hex sha256, got {got_sha!r}"
                )
            elif got_sha != expected_sha:
                errors.append(
                    f"dossier_sha256 mismatch: review has {got_sha}, actual dossier is {expected_sha}"
                )

    if len(body.strip()) < 20:
        errors.append("review body must be at least 20 characters of markdown")

    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate research workflow artifacts")
    parser.add_argument("--schema", required=True)
    parser.add_argument("--artifact", required=True)
    parser.add_argument("--depth", default="")
    parser.add_argument("--output-mode", default="")
    parser.add_argument("--slug", default="")
    parser.add_argument("--lane", default="")
    parser.add_argument("--stage", default="")
    parser.add_argument("--run-spike", default="auto")
    parser.add_argument("--scope-path", default="")
    parser.add_argument("--dossier-path", default="")
    parser.add_argument("--require-approved", action="store_true")
    parser.add_argument("--workflow-id", default="")
    parser.add_argument("--attempt", type=int, default=0)
    args = parser.parse_args()

    artifact = Path(args.artifact)
    schema = args.schema

    if schema == "research.scope.v1":
        errors = validate_scope(
            artifact, args.depth, args.slug, args.run_spike, args.output_mode
        )
    elif schema == "research.evidence.v1":
        errors = validate_evidence(artifact, args.depth, args.lane)
    elif schema == "research.spike.v1":
        errors = validate_spike(artifact, args.scope_path)
    elif schema == "research.gap_fill.v1":
        errors = validate_gap_fill(artifact, args.dossier_path, args.workflow_id, args.attempt)
    elif schema == "research.dossier.v1":
        errors = validate_dossier(artifact, args.depth, args.slug, args.output_mode)
    elif schema == "research.review.v1":
        errors = validate_review(
            artifact, args.stage, args.require_approved, args.dossier_path, args.workflow_id, args.attempt
        )
    else:
        print(f"ERROR: unsupported schema: {schema}", file=sys.stderr)
        return 2

    if errors:
        print(f"VALIDATION FAILED ({schema}) on {artifact}:", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    print(f"OK ({schema}): {artifact}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
