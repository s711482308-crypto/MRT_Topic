"""The launcher owns interpreter isolation and a safely closing socket loop."""

import asyncio
import importlib.util
import json
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import uvicorn

SERVER = Path(__file__).resolve().parents[1] / "server.py"
VENV = SERVER.parent / ".venv"
spec = importlib.util.spec_from_file_location("project_launcher", SERVER)
launcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launcher)


class LaunchEnvironmentTests(unittest.TestCase):
    def launch_options(self, platform):
        with patch.object(launcher.sys, "argv", [str(SERVER)]), \
                patch.object(launcher.sys, "platform", platform), \
                patch.object(launcher, "verify_environment", return_value={}), \
                patch.object(uvicorn, "run") as run:
            launcher.main()
        return run.call_args.kwargs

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

    def test_dependency_inspection_applies_only_the_matching_python_aioice_branch(self):
        from pip._vendor.packaging import markers

        installed_version = launcher.importlib.metadata.version
        environment = markers.default_environment()
        for python_version, aioice_version, missing in (
                ("3.10", "0.10.2", False), ("3.10", "0.11.0", True),
                ("3.11", "0.10.2", True), ("3.11", "0.11.0", False),
                ("3.12", "0.12.0", False)):
            with self.subTest(python=python_version, aioice=aioice_version):
                selected = dict(environment, python_version=python_version,
                                python_full_version=f"{python_version}.0")

                def version(name):
                    return aioice_version if name == "aioice" else installed_version(name)

                with patch.object(markers, "default_environment", return_value=selected), \
                        patch.object(launcher.importlib.metadata, "version", side_effect=version) as inspect:
                    result = launcher.check_dependencies()
                self.assertEqual(any(item.startswith("aioice") for item in result["missing"]), missing)
                self.assertEqual(sum(call.args == ("aioice",) for call in inspect.call_args_list), 1)

    def test_launcher_selects_socket_loop_only_on_windows(self):
        for platform, expected in (("win32", "asyncio:SelectorEventLoop"), ("linux", "auto")):
            with self.subTest(platform=platform):
                self.assertEqual(self.launch_options(platform)["loop"], expected)

    @unittest.skipUnless(sys.platform == "win32", "Windows UDP shutdown regression")
    def test_windows_media_loop_closes_a_pending_udp_write(self):
        factory = uvicorn.Config("app.application:build_app", factory=True,
                                 loop=self.launch_options("win32")["loop"]).get_loop_factory()
        loop = factory()

        async def close_udp():
            class Protocol(asyncio.DatagramProtocol):
                def __init__(self):
                    self.closed = asyncio.Event()

                def connection_lost(self, error):
                    self.closed.set()

            receiver, _ = await loop.create_datagram_endpoint(
                asyncio.DatagramProtocol, local_addr=("127.0.0.1", 0))
            sender = None
            try:
                sender, protocol = await loop.create_datagram_endpoint(
                    Protocol, remote_addr=receiver.get_extra_info("sockname"))
                # Closing immediately after sendto used to strand aioice's
                # connection_lost waiter while its UDP write was still pending.
                sender.sendto(b"queued media datagram")
                sender.close()
                await asyncio.wait_for(protocol.closed.wait(), timeout=1)
            finally:
                if sender is not None:
                    sender.abort()
                receiver.abort()
                await asyncio.sleep(0)

        try:
            loop.run_until_complete(close_udp())
        finally:
            loop.close()


if __name__ == "__main__":
    unittest.main()
