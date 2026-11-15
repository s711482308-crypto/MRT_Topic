"""The project launcher cannot install or run through a global interpreter."""

import importlib.util
import json
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

SERVER = Path(__file__).resolve().parents[1] / "server.py"
VENV = SERVER.parent / ".venv"
spec = importlib.util.spec_from_file_location("project_launcher", SERVER)
launcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launcher)


class LaunchEnvironmentTests(unittest.TestCase):
    def run_check(self, executable, isolated=True):
        command = [str(executable)] + (["-I"] if isolated else [])
        return subprocess.run(
            command + [str(SERVER), "--check-environment"],
            capture_output=True, text=True, timeout=15)

    def isolated_flags(self):
        values = {name: getattr(sys.flags, name) for name in dir(sys.flags) if not name.startswith("_")}
        return SimpleNamespace(**dict(values, isolated=1))

    def test_project_virtualenv_reports_only_local_installation_paths(self):
        completed = self.run_check(sys.executable)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        environment = json.loads(completed.stdout)
        self.assertEqual(Path(environment["prefix"]).resolve(), VENV.resolve())
        self.assertNotEqual(environment["prefix"], environment["base_prefix"])
        for key in ("purelib", "platlib", "scripts", "pip"):
            self.assertTrue(Path(environment[key]).resolve().is_relative_to(VENV.resolve()), key)

    def test_base_interpreter_is_rejected_before_importing_server_dependencies(self):
        completed = self.run_check(sys._base_executable)
        self.assertNotEqual(completed.returncode, 0)
        self.assertIn("Use this project's virtualenv Python", completed.stderr)
        self.assertEqual(completed.stdout, "")

    def test_virtualenv_without_python_isolation_is_rejected(self):
        completed = self.run_check(sys.executable, isolated=False)
        self.assertNotEqual(completed.returncode, 0)
        self.assertIn("with -I", completed.stderr)

    def test_redirected_installation_scheme_is_rejected(self):
        original = launcher.sysconfig.get_path

        def redirected(name):
            return str(SERVER.parent / "outside-site-packages") if name == "purelib" else original(name)

        with patch.object(launcher.sys, "flags", self.isolated_flags()), \
                patch.object(launcher.sysconfig, "get_path", side_effect=redirected):
            with self.assertRaisesRegex(RuntimeError, "installation paths"):
                launcher.verify_environment()

    def test_user_site_or_external_pip_is_rejected(self):
        with patch.object(launcher.sys, "flags", self.isolated_flags()):
            with patch.object(launcher.site, "ENABLE_USER_SITE", True):
                with self.assertRaisesRegex(RuntimeError, "system and user site-packages"):
                    launcher.verify_environment()
            with patch.object(launcher.importlib.util, "find_spec", return_value=SimpleNamespace(
                    origin=str(SERVER.parent / "external-pip" / "__init__.py"))):
                with self.assertRaisesRegex(RuntimeError, "pip must be installed inside"):
                    launcher.verify_environment()

    def test_dependency_inspection_detects_missing_and_incompatible_versions(self):
        version = launcher.importlib.metadata.version

        def installed(name):
            if name == "fastapi":
                return "0.1.0"
            if name == "torch":
                raise launcher.importlib.metadata.PackageNotFoundError(name)
            return version(name)

        with patch.object(launcher.importlib.metadata, "version", side_effect=installed):
            result = launcher.check_dependencies()
        self.assertFalse(result["ready"])
        self.assertIn("torch", result["missing"])
        self.assertTrue(any(item.startswith("fastapi") for item in result["missing"]))

    def test_dependency_inspection_checks_development_requirements_and_editable_location(self):
        with patch.object(launcher.importlib.util, "find_spec", return_value=None):
            result = launcher.check_dependencies(development=True)
        self.assertIn("editable:server", result["missing"])
        self.assertIn("editable:app", result["missing"])


if __name__ == "__main__":
    unittest.main()
