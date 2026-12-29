---
name: verify-douyin-guaji
description: >-
  Verifies the douyin_guaji repository end-to-end without any real Android
  device, Android emulator, or PaddleOCR installation by running a 4-layer
  headless harness (static contracts, real-subprocess Fake ADB CLI over TCP
  loopback, real Pillow UI rendering with Pixel-Verified OCR and Virtual Clock,
  and full hitbox-verified end-to-end lottery flows). Use this skill whenever
  verifying changes to config_manager.py, Underlying_Operations.py,
  douyin_fudai.py, douyin_guaji.py, or config.json, checking regressions,
  debugging state-machine/coordinate logic, or running CI checks on douyin_guaji.
---

# Verify `douyin_guaji` Without Android Devices or Emulators

Run this workflow to validate `douyin_guaji` deterministically on Linux/macOS/Windows using only Python 3 stdlib, Pillow, and a local CJK font—no phone, no emulator, no PaddleOCR required.

## Prerequisites Check

Verify the environment and repository prerequisite contracts first (including `config_manager.py` and full `config.json` validation):

```bash
python3 .agents/skills/verify-douyin-guaji/scripts/run_headless_verify.py --check-prereqs
```

## CLI Smoke Checks

Verify the user-facing CLI flags without a real device:

```bash
python3 -B douyin_guaji.py --help
python3 -B douyin_guaji.py --version
python3 -B douyin_guaji.py --doctor
```

(`--doctor` treats missing `paddleocr` / `numpy` / connected devices as `WARN`, not `FAIL`, so it exits `0` when Python, Pillow, `config.json`, and `adb` are healthy. Also supports `--list-devices`, `--init-config`, and `-i/--interactive`.)

## Quick Smoke Verification

Use `quick` mode after small edits to verify static contracts, Fake ADB protocol, OCR/hitbox negative checks, and the `douyin_guaji.fudai_guaji.guaji()` entrypoint:

```bash
python3 .agents/skills/verify-douyin-guaji/scripts/run_headless_verify.py --mode quick
```

## Full 4-Layer Verification

Run all 4 layers (static contracts, Fake ADB protocol, pixel detectors & OCR meta-verification, and end-to-end lottery/recovery/captcha/battery/night-reset/CLI flows):

```bash
python3 .agents/skills/verify-douyin-guaji/scripts/run_headless_verify.py --mode full
```

For machine-readable CI output:

```bash
python3 .agents/skills/verify-douyin-guaji/scripts/run_headless_verify.py --mode full --json
```

Alternatively, invoke `unittest` directly (keep `-B` to avoid `__pycache__/`):

```bash
python3 -B -m unittest discover -s tests -v
```

## Targeted Scenario Debugging & Visual Artifacts

Filter by test name substring and save every rendered PNG screenshot plus the JSON action log (`actions.json`) for inspection:

```bash
python3 .agents/skills/verify-douyin-guaji/scripts/run_headless_verify.py \
  --scenario win_flow \
  --save-artifacts /tmp/douyin_verify_artifacts
```

Remember to remove temporary artifact directories once inspected so the workspace stays clean.

## Optional Real PaddleOCR Check

The harness defaults to `PixelVerifiedOCR` (`tests/headless/pixel_ocr.py`). If you are on a machine with `paddleocr` and `paddlepaddle` installed and want to sanity-check real OCR accuracy against rendered screenshots, construct the engine with:

```python
from tests.headless.pixel_ocr import create_ocr_engine
ocr = create_ocr_engine(backend="paddle")
```

## Validation Criteria

- `--check-prereqs` exits `0` with all checks passing.
- `--mode full` exits `0` with `0` failures, `0` errors, and `0` skipped tests.
- `git status` shows no stray `pic/`, `logs/`, `*.log`, `__pycache__/`, or unintended changes to `config.json`.

## Verification Boundaries

- **Verified reliably headlessly**: cross-platform ADB command construction and parsing (`unauthorized`/`offline`/mDNS/emulator, `Override size`, `%s` text encoding, exact package priority), PaddleOCR 2.x/3.x response compatibility, screenshot fallback recovery, `config_manager.py` validation and upgrade, pixel-level color/edge/slider-distance detectors, binarization mode contracts (`change_color=1` vs `change_color=2`), coordinate scaling and clamping across `720x1600` / `1080x1920` / `1080x2400` / `1440x3200`, hitbox transitions, lottery/win/coupon/retry flows, `stats['wait_times']` room switching, brand-based `stop_charging` dismissal, anti-bot handlers (including multi-resolution slider unlock), custom `settings` (night-rest, low-battery pause/recovery), debug no-fudai screenshot tagging, `format_summary()`, and CLI flags (`--version`, `--list-devices`, `--doctor`, `--init-config`, `--interactive`, graceful `KeyboardInterrupt`).
- **Requires real device confirmation**: upstream Douyin app UI/layout/text changes, noisy live video stream OCR accuracy under real PaddleOCR models, and OEM-specific ROM popups (e.g., vendor charging notices).

## References

- Runner script: [run_headless_verify.py](./scripts/run_headless_verify.py)
- Architecture, coordinate contracts, adding scenarios, and V4.4 audit notes: [verification-guide.md](./references/verification-guide.md)
