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
    result = {"tests": 0, "skipped": 0, "covered": False, "failures": [], "probes": []}
    def observe(frame, event, _arg):
        if event == "call" and frame.f_code.co_filename == target and frame.f_code.co_qualname == name:
            result["covered"] = True

    class Outcomes(unittest.TestResult):
        def record(self, test, err):
            trace = err[2]
            matched = False
            while trace:
                code = trace.tb_frame.f_code
                matched |= code.co_filename == target and code.co_qualname == name
                trace = trace.tb_next
            result["failures"].append({"test": test.id()[:180], "error": err[0].__name__, "target": matched})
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
                result["probes"].append({"ok": True, "type": type(value).__name__,
                                         "hash": hashlib.sha256(packed.encode()).hexdigest()})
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
