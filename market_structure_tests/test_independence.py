import ast
import unittest
from pathlib import Path


class IndependenceTest(unittest.TestCase):
    def test_package_does_not_import_parmtrade_or_network_modules(self):
        package = Path(__file__).resolve().parents[1] / "market_structure"
        forbidden_roots = {
            "main",
            "candidate_variants",
            "tp_sl",
            "backtest_lab",
            "api_quota",
            "parallel_profiles",
            "requests",
        }
        violations = []
        for path in package.rglob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        root = alias.name.split(".")[0]
                        if root in forbidden_roots:
                            violations.append((path.name, alias.name))
                elif isinstance(node, ast.ImportFrom) and node.module:
                    root = node.module.split(".")[0]
                    if root in forbidden_roots:
                        violations.append((path.name, node.module))
        self.assertEqual(violations, [])


if __name__ == "__main__":
    unittest.main()
