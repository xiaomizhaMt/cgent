"""固定验证入口，仅在离线沙箱内读取合成重放数据和项目原有测试。"""

import contextlib
import importlib
import json
import os
import sys
import unittest
from pathlib import Path


def run(spec):
    workspace = Path.cwd()
    sys.path[:0] = [str(workspace), str(workspace / "tests")]
    file, name = spec["file"], spec["function"]
    target = (workspace / file).as_posix()
    result = {
        "python": sys.version.split()[0],
        "platform": sys.platform,
        "tests": 0,
        "skipped": 0,
        "covered": False,
        "failures": [],
        "probes": [],
    }
    covered_tests = set()

    def observe(frame, event, _arg):
        if event == "call" and frame.f_code.co_filename == target and frame.f_code.co_qualname == name:
            result["covered"] = True
            covered_tests.add(outcomes.current)

    class Outcomes(unittest.TestResult):
        current = ""

        def startTest(self, test):
            super().startTest(test)
            self.current = test.id()

        def record(self, test, err):
            trace = err[2]
            matched = False
            while trace:
                code = trace.tb_frame.f_code
                matched |= code.co_filename == target and code.co_qualname == name
                trace = trace.tb_next
            result["failures"].append(
                {
                    "test": test.id()[:180],
                    "error": err[0].__name__,
                    "target": matched,
                    "covered": test.id() in covered_tests,
                }
            )

        addError = addFailure = record

    suite = unittest.TestLoader().loadTestsFromNames(spec["tests"])
    outcomes = Outcomes()
    sys.setprofile(observe)
    try:
        suite.run(outcomes)
    finally:
        sys.setprofile(None)
    result.update(tests=outcomes.testsRun, skipped=len(outcomes.skipped))
    if spec["inputs"]:
        module = importlib.import_module(file[:-3].replace("/", "."))
        fn = getattr(module, name)
        for args in spec["inputs"]:
            try:
                value = fn(**args)
                packed = json.dumps(value, ensure_ascii=True, sort_keys=True, allow_nan=False)
                if len(packed) > 8192:
                    raise ValueError("回放结果过长")
                import hashlib

                checked = {
                    "ok": True,
                    "type": type(value).__name__,
                    "hash": hashlib.sha256(packed.encode()).hexdigest(),
                }
                if "expected" in spec and not result["probes"]:
                    expected = spec["expected"]
                    checked["matches_expected"] = value == expected and isinstance(
                        value, bool
                    ) == isinstance(expected, bool)
                result["probes"].append(checked)
            except Exception as exc:
                result["probes"].append({"ok": False, "error": type(exc).__name__})
    return result


if __name__ == "__main__":
    with open(os.devnull, "w") as sink, contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
        try:
            summary = run(json.load(sys.stdin))
        except Exception as exc:
            summary = {"unavailable": type(exc).__name__}
    print(json.dumps(summary))
