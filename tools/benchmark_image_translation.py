"""Measure the warm visual-translation SLA on a real Windows workstation."""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lingo.core.image_translator import (  # noqa: E402
    ImageTranslationOptions,
    TranslationUnavailableError,
    translate_image_buffer,
)
from lingo.core.translate_providers import GoogleProvider, build_visual_translation_provider  # noqa: E402


PHASE_BUDGETS = {
    "ocr": 1.8,
    "layout": 0.2,
    "translate": 2.5,
    "render": 0.5,
    "total": 5.0,
}


def _percentile_95(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, int((len(ordered) - 1) * 0.95 + 0.999999)))
    return ordered[index]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", default=str(ROOT / "test_images" / "input" / "Input.png"))
    parser.add_argument("--runs", type=int, default=20)
    parser.add_argument("--warmup", type=int, default=2)
    parser.add_argument("--source", default="en")
    parser.add_argument("--target", default="ru")
    parser.add_argument("--interval", type=float, default=0.5)
    args = parser.parse_args()

    with Image.open(args.input) as opened:
        source_image = opened.convert("RGB")
    provider = build_visual_translation_provider(GoogleProvider())
    warmup_started = time.perf_counter()
    warmup_ok = provider.warm_up(timeout_seconds=1.5)
    warmup_seconds = time.perf_counter() - warmup_started
    samples: dict[str, list[float]] = {phase: [] for phase in PHASE_BUDGETS}
    diagnostics: list[dict] = []
    functional_failures: list[dict] = []

    external_blocker = ""
    for run_index in range(max(0, args.warmup) + max(1, args.runs)):
        options = ImageTranslationOptions(
            use_translation_cache=False,
            allow_easyocr_fallback=False,
        )
        try:
            result = translate_image_buffer(
                source_image.copy(), args.source, args.target, provider, options,
            )
        except TranslationUnavailableError as exc:
            if exc.retryable and options.translation_requests_used < options.max_translation_requests:
                time.sleep(0.1)
                try:
                    result = translate_image_buffer(
                        source_image.copy(), args.source, args.target, provider, options,
                    )
                except TranslationUnavailableError as retry_error:
                    external_blocker = retry_error.reason
                    break
            else:
                external_blocker = exc.reason
                break
        if run_index < args.warmup:
            continue
        for phase in samples:
            samples[phase].append(float(result.phase_timings.get(phase, 0.0)))
        diagnostics.append(result.diagnostics)
        translation = result.diagnostics.get("translation", {})
        if int(translation.get("translated_region_count", 0)) <= 0:
            functional_failures.append(
                {
                    "run": run_index - args.warmup + 1,
                    "errors": translation.get("errors", {}),
                }
            )
        if args.interval > 0 and run_index + 1 < args.warmup + args.runs:
            time.sleep(args.interval)

    report = {
        "runs": args.runs,
        "warmup_runs": args.warmup,
        "provider_warmup": {
            "ok": warmup_ok,
            "seconds": round(warmup_seconds, 4),
        },
        "external_blocker": external_blocker,
        "budgets": PHASE_BUDGETS,
        "phases": {
            phase: {
                "median": round(statistics.median(values), 4),
                "p95": round(_percentile_95(values), 4),
                "budget": PHASE_BUDGETS[phase],
                "pass": _percentile_95(values) <= PHASE_BUDGETS[phase],
            }
            for phase, values in samples.items()
        },
        "last_diagnostics": diagnostics[-1] if diagnostics else {},
        "functional_pass": not functional_failures,
        "functional_failures": functional_failures,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if external_blocker:
        return 2
    return 0 if report["functional_pass"] and all(item["pass"] for item in report["phases"].values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
