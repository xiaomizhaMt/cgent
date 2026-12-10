"""架构约束：防止新适配器反向进入用例、入口或配置，保持模块依赖无环。"""

import ast
import importlib.util
import unittest
from pathlib import Path


class DependencyRulesTests(unittest.TestCase):
    def test_layer_boundaries_and_no_import_cycle(self):
        root = Path(__file__).resolve().parents[1]
        modules = {}
        for path in (root / "llm_app").rglob("*.py"):
            name = ".".join(path.relative_to(root).with_suffix("").parts)
            if path.name == "__init__.py":
                name = name.removesuffix(".__init__")
            modules[name] = (path, ast.parse(path.read_text(encoding="utf-8-sig")))
        graph = {name: set() for name in modules}
        for name, (path, tree) in modules.items():
            package = name if path.name == "__init__.py" else name.rpartition(".")[0]
            dependencies = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    dependencies.update(alias.name for alias in node.names)
                elif isinstance(node, ast.ImportFrom):
                    target = (importlib.util.resolve_name("." * node.level + (node.module or ""), package)
                              if node.level else node.module or "")
                    dependencies.add(target)
                    dependencies.update(target + "." + alias.name for alias in node.names
                                        if target + "." + alias.name in modules)
            self.assertFalse(dependencies & {"chat", "qq_bot", "config"}, name)
            if name == "llm_app.contracts":
                self.assertFalse(any(dep.startswith("llm_app.") for dep in dependencies), name)
            if name.startswith("llm_app.application."):
                self.assertFalse(any(dep.startswith(("llm_app.adapters", "llm_app.presentation", "llm_app.bootstrap"))
                                     for dep in dependencies), name)
            if name.startswith("llm_app.adapters."):
                self.assertFalse(any(dep.startswith(("llm_app.application", "llm_app.presentation", "llm_app.bootstrap"))
                                     for dep in dependencies), name)
            if name.startswith("llm_app.presentation."):
                self.assertFalse(any(dep.startswith(("llm_app.adapters", "llm_app.bootstrap"))
                                     for dep in dependencies), name)
            graph[name].update(dep for dep in dependencies if dep in modules)
        visited, visiting = set(), set()

        def visit(name):
            self.assertNotIn(name, visiting, f"循环依赖：{name}")
            if name in visited:
                return
            visiting.add(name)
            for dependency in graph[name]:
                visit(dependency)
            visiting.remove(name)
            visited.add(name)

        for name in graph:
            visit(name)


if __name__ == "__main__":
    unittest.main()
