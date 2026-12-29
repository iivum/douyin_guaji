#!/usr/bin/env python3
import argparse
import ast
import contextlib
import io
import json
import os
import sys
import time
import unittest

sys.dont_write_bytecode = True
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"


def discover_repo_root(explicit_repo=None):
    candidates = []
    if explicit_repo:
        candidates.append(os.path.abspath(explicit_repo))
    cwd = os.path.abspath(os.getcwd())
    cur = cwd
    while True:
        candidates.append(cur)
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    script_dir = os.path.dirname(os.path.abspath(__file__))
    cur = script_dir
    while True:
        candidates.append(cur)
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent

    seen = set()
    for path in candidates:
        if path in seen:
            continue
        seen.add(path)
        if os.path.isfile(os.path.join(path, "douyin_fudai.py")) and os.path.isfile(
            os.path.join(path, "Underlying_Operations.py")
        ):
            return path
    return None


def check_production_contracts(src):
    tree = ast.parse(src)
    violations = []
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.module and node.module.split(".")[0] == "paddleocr":
            violations.append(f"top-level import from {node.module}")
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] == "paddleocr":
                    violations.append(f"top-level import {alias.name}")
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if (
                node.func.attr == "system"
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "os"
            ):
                violations.append(f"os.system call at line {node.lineno}")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and "findstr" in node.value.lower():
            violations.append(f"findstr string constant at line {node.lineno}")
    return violations


def check_prereqs(repo_root):
    checks = []

    def add(name, ok, detail):
        checks.append({"name": name, "ok": bool(ok), "detail": detail})

    add(
        "python_version",
        sys.version_info >= (3, 10),
        f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
    )

    try:
        import PIL
        from PIL import Image, ImageFont

        add("pillow", True, getattr(PIL, "__version__", "installed"))
    except Exception as exc:
        add("pillow", False, str(exc))
        return {"ok": False, "repo_root": repo_root, "checks": checks}

    if not repo_root:
        add("repo_root", False, "Could not locate douyin_fudai.py and Underlying_Operations.py")
        return {"ok": False, "repo_root": None, "checks": checks}
    add("repo_root", True, repo_root)

    if repo_root not in sys.path:
        sys.path.insert(0, repo_root)

    try:
        from tests.headless.screen_renderer import find_cjk_font

        font_path = find_cjk_font()
        if font_path:
            ImageFont.truetype(font_path, 24)
            add("cjk_font_freetype", True, font_path)
        else:
            add("cjk_font_freetype", False, "No CJK/TrueType font found")
    except Exception as exc:
        add("cjk_font_freetype", False, str(exc))

    try:
        import config_manager

        add("config_manager", True, "config_manager.py imported OK")
    except Exception as exc:
        add("config_manager", False, str(exc))
        config_manager = None

    cfg_path = os.path.join(repo_root, "config.json")
    try:
        if config_manager is not None:
            res = config_manager.validate_config(cfg_path)
            ok_cfg = bool(res["ok"])
            detail = cfg_path if ok_cfg else "; ".join(res["errors"])
            if ok_cfg and res.get("warnings"):
                detail += f" (warnings: {'; '.join(res['warnings'])})"
            add("config_json", ok_cfg, detail)
        else:
            with open(cfg_path, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            ok_cfg = all(k in cfg for k in ("contains_want", "contains_not_want", "video_comment", "device_offsets"))
            add("config_json", ok_cfg, cfg_path if ok_cfg else "Missing required config keys")
    except Exception as exc:
        add("config_json", False, str(exc))

    target_dir = os.path.join(repo_root, "target_pic")
    try:
        pngs = [f for f in os.listdir(target_dir) if f.lower().endswith(".png")]
        for name in pngs:
            with Image.open(os.path.join(target_dir, name)) as im:
                im.load()
        add("target_pic_assets", len(pngs) >= 1, f"{len(pngs)} valid PNG template(s)")
    except Exception as exc:
        add("target_pic_assets", False, str(exc))

    ops_path = os.path.join(repo_root, "Underlying_Operations.py")
    try:
        with open(ops_path, "r", encoding="utf-8") as f:
            src = f.read()
        violations = check_production_contracts(src)
        add(
            "production_contracts",
            not violations,
            "lazy OCR & cross-platform _run_adb OK" if not violations else "; ".join(violations),
        )
    except Exception as exc:
        add("production_contracts", False, str(exc))

    ok = all(c["ok"] for c in checks)
    return {"ok": ok, "repo_root": repo_root, "checks": checks}


def _iter_tests(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from _iter_tests(item)
        else:
            yield item


def _base_test_id(test_or_id):
    tid = test_or_id if isinstance(test_or_id, str) else test_or_id.id()
    return tid.split(" ", 1)[0]


def _layer_name(test_id):
    if "TestLayer1" in test_id:
        return "Layer1_StaticAndContracts"
    if "TestLayer2" in test_id:
        return "Layer2_FakeAdbProtocol"
    if "TestLayer3" in test_id:
        return "Layer3_PixelDetectorsAndOcrMeta"
    if "TestLayer4" in test_id:
        return "Layer4_EndToEndFlows"
    return "Other"


def summarize_results(selected_ids, result, mode="full", scenario=None, repo_root=None, elapsed=0.0, raw_output=""):
    # 归并 subTest 失败到基础测试 ID，防止同一测试多个子测试失败导致 passed 为负或层计数失真
    failed_base_ids = {_base_test_id(t) for t, _ in result.failures}
    error_base_ids = {_base_test_id(t) for t, _ in result.errors}
    skipped_base_ids = {_base_test_id(t) for t, _ in result.skipped}

    layers = {}
    passed = 0
    for tid in selected_ids:
        base_tid = _base_test_id(tid)
        lname = _layer_name(base_tid)
        bucket = layers.setdefault(lname, {"total": 0, "passed": 0, "failed": 0, "errors": 0, "skipped": 0})
        bucket["total"] += 1
        if base_tid in error_base_ids:
            bucket["errors"] += 1
        elif base_tid in failed_base_ids:
            bucket["failed"] += 1
        elif base_tid in skipped_base_ids:
            bucket["skipped"] += 1
        else:
            bucket["passed"] += 1
            passed += 1

    failed_details = [
        {"test": t.id(), "kind": "failure", "traceback": tb} for t, tb in result.failures
    ] + [
        {"test": t.id(), "kind": "error", "traceback": tb} for t, tb in result.errors
    ]

    total = len(selected_ids)
    report = {
        "ok": result.wasSuccessful() and total > 0,
        "mode": mode,
        "scenario": scenario,
        "repo_root": repo_root,
        "total": total,
        "passed": passed,
        "failures": len(result.failures),
        "errors": len(result.errors),
        "skipped": len(result.skipped),
        "elapsed_sec": elapsed,
        "layers": layers,
        "failed_tests": failed_details,
        "raw_output": raw_output,
    }
    if total == 0:
        report["error"] = f"No tests matched scenario {scenario!r}." if scenario else "No tests selected."
    return report


def run_suite(repo_root, mode="full", scenario=None, save_artifacts=None):
    if repo_root not in sys.path:
        sys.path.insert(0, repo_root)

    prev_art_env = os.environ.get("DOUYIN_VERIFY_ARTIFACT_DIR")
    if save_artifacts:
        abs_art = os.path.abspath(save_artifacts)
        os.makedirs(abs_art, exist_ok=True)
        os.environ["DOUYIN_VERIFY_ARTIFACT_DIR"] = abs_art

    try:
        loader = unittest.TestLoader()
        discovered = loader.discover(os.path.join(repo_root, "tests"), pattern="test_*.py")
        quick_allow = (
            "TestLayer1StaticAndContracts",
            "TestLayer2FakeAdbProtocol",
            "test_meta_negative_ocr_and_hitbox_checks",
            "test_guaji_entrypoint_no_device_and_single_device",
        )

        selected = unittest.TestSuite()
        for test in _iter_tests(discovered):
            tid = test.id()
            if scenario:
                if scenario.lower() not in tid.lower():
                    continue
            elif mode == "quick":
                if not any(tok in tid for tok in quick_allow):
                    continue
            selected.addTest(test)

        selected_ids = [t.id() for t in _iter_tests(selected)]
        stream = io.StringIO()
        start = time.time()
        runner = unittest.TextTestRunner(stream=stream, verbosity=2)
        saved_fd1 = os.dup(1)
        saved_fd2 = os.dup(2)
        devnull_fd = os.open(os.devnull, os.O_WRONLY)
        try:
            os.dup2(devnull_fd, 1)
            os.dup2(devnull_fd, 2)
            with contextlib.redirect_stdout(stream), contextlib.redirect_stderr(stream):
                result = runner.run(selected)
        finally:
            os.dup2(saved_fd1, 1)
            os.dup2(saved_fd2, 2)
            os.close(saved_fd1)
            os.close(saved_fd2)
            os.close(devnull_fd)
        elapsed = round(time.time() - start, 3)

        return summarize_results(
            selected_ids,
            result,
            mode=mode,
            scenario=scenario,
            repo_root=repo_root,
            elapsed=elapsed,
            raw_output=stream.getvalue(),
        )
    finally:
        if save_artifacts:
            if prev_art_env is None:
                os.environ.pop("DOUYIN_VERIFY_ARTIFACT_DIR", None)
            else:
                os.environ["DOUYIN_VERIFY_ARTIFACT_DIR"] = prev_art_env


def main():
    parser = argparse.ArgumentParser(description="Headless Android-free verification runner for douyin_guaji")
    parser.add_argument("--repo", help="Explicit path to douyin_guaji repository root")
    parser.add_argument("--check-prereqs", action="store_true", help="Check Python, Pillow, CJK font, and repo contracts")
    parser.add_argument("--mode", choices=("quick", "full"), default="full", help="Verification depth")
    parser.add_argument("--scenario", help="Run only tests matching this substring")
    parser.add_argument("--json", action="store_true", help="Emit structured JSON summary")
    parser.add_argument("--save-artifacts", help="Directory to dump rendered PNG screenshots and actions.json")
    args = parser.parse_args()

    repo_root = discover_repo_root(args.repo)
    if args.check_prereqs:
        report = check_prereqs(repo_root)
        if args.json:
            print(json.dumps(report, indent=2, ensure_ascii=False))
        else:
            print(f"Prerequisites check ({'PASS' if report['ok'] else 'FAIL'}):")
            for c in report["checks"]:
                print(f"  [{'OK' if c['ok'] else 'FAIL'}] {c['name']}: {c['detail']}")
        return 0 if report["ok"] else 1

    if not repo_root:
        msg = "Could not locate douyin_guaji repository root (pass --repo PATH)."
        if args.json:
            print(json.dumps({"ok": False, "error": msg}, ensure_ascii=False))
        else:
            print(msg, file=sys.stderr)
        return 1

    report = run_suite(repo_root, mode=args.mode, scenario=args.scenario, save_artifacts=args.save_artifacts)
    if args.json:
        public_report = {k: v for k, v in report.items() if k != "raw_output"}
        print(json.dumps(public_report, indent=2, ensure_ascii=False))
    else:
        status = "PASS" if report["ok"] else "FAIL"
        print(
            f"Headless verification [{status}] mode={report['mode']} "
            f"total={report['total']} passed={report['passed']} "
            f"failures={report['failures']} errors={report['errors']} "
            f"skipped={report['skipped']} elapsed={report['elapsed_sec']}s"
        )
        if report.get("error"):
            print(report["error"])
        for lname in sorted(report["layers"]):
            b = report["layers"][lname]
            print(
                f"  - {lname}: {b['passed']}/{b['total']} passed "
                f"(fail={b['failed']}, err={b['errors']}, skip={b['skipped']})"
            )
        if report["failed_tests"]:
            print("\nFailures/Errors:")
            for item in report["failed_tests"]:
                print(f"--- {item['kind'].upper()}: {item['test']} ---")
                print(item["traceback"])
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
