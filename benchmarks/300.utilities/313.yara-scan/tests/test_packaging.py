import ast
from enum import Enum
import glob
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[2]
sys.path.insert(0, str(ROOT))
from python import build_rules

Language = Enum("Language", {name: name.lower() for name in ("PYTHON", "NODEJS", "JAVA", "CPP")})


def sebs_method(relative, klass, method):
    tree = ast.parse((REPO / relative).read_text())
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == klass)
    node = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == method)
    node.decorator_list = []
    module = ast.Module(body=[ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0), node], type_ignores=[])
    scope = {"os": os, "shutil": shutil, "glob": glob, "hashlib": __import__("hashlib"),
             "Language": Language, "get_resource_path": lambda *parts: REPO.joinpath(*parts),
             "execute": lambda cmd, **kwargs: subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, **kwargs)}
    exec(compile(ast.fix_missing_locations(module), str(REPO / relative), "exec"), scope)
    return scope[method]


class PackagingTests(unittest.TestCase):
    def test_real_copy_hash_and_aws_zip(self):
        copying = sebs_method("sebs/benchmark.py", "Benchmark", "copy_code")
        hashing = sebs_method("sebs/benchmark.py", "Benchmark", "hash_directory")
        packaging = sebs_method("sebs/aws/aws.py", "AWS", "package_code")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "benchmark"
            shutil.copytree(ROOT / "python", source / "python")
            output = root / "package"
            output.mkdir()
            stub = SimpleNamespace(benchmark_path=str(source), language=Language.PYTHON,
                                   language_name="python", language_version="3.11", _language_variant="default")
            copying(stub, str(output))
            self.assertTrue((output / "ruleset.py").exists())
            self.assertFalse((output / "generator.py").exists())
            before = hashing(str(source / "python"), "aws", Language.PYTHON)
            for name in ("function.py", "ruleset.py", "build_rules.py", "requirements.txt", "package.sh"):
                path = source / "python" / name
                original = path.read_text()
                path.write_text(original + "\n")
                self.assertNotEqual(before, hashing(str(source / "python"), "aws", Language.PYTHON))
                path.write_text(original)
            build_rules.build(output)
            shutil.copy2(REPO / "benchmarks/wrappers/aws/python/handler.py", output)
            shutil.copy2(REPO / "benchmarks/wrappers/aws/python/storage.py", output)
            stub.logging = SimpleNamespace(info=lambda *args: None)
            archive, size = packaging(stub, str(output), Language.PYTHON, "3.11", "x64", "yara-test", False)
            self.assertGreater(size, 0)
            with zipfile.ZipFile(archive) as zipped:
                for name in ("handler.py", "requirements.txt", "function/function.py",
                             "function/storage.py", "function/ruleset.py",
                             "function/compiled_rules.bin", "function/compiled_rules.json"):
                    self.assertIn(name, zipped.namelist())
                self.assertNotIn("function/generator.py", zipped.namelist())
                zipped.extractall(root / "extracted")
            script = "import sys, types\nsys.modules['function.storage'] = types.ModuleType('function.storage')\nfrom function import function\nfunction._initialize('load')\n"
            subprocess.run([sys.executable, "-c", script], cwd=root / "extracted", check=True)


if __name__ == "__main__":
    unittest.main()
