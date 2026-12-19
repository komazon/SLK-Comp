"""Global launcher smoke tests (run from outside the repository)."""
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]


class GlobalLauncherTests(unittest.TestCase):
    def test_launcher_works_from_an_unrelated_working_directory(self):
        with tempfile.TemporaryDirectory() as work:
            source = pathlib.Path(work) / "hello.c"
            output = pathlib.Path(work) / "hello.silk"
            source.write_text(
                '#include <stdio.h>\nint main(void) { puts("global"); return 0; }\n',
                encoding="utf-8",
            )
            env = os.environ.copy()
            env["SILK_C_COMP_HOME"] = str(ROOT)
            env["PYTHON"] = sys.executable
            result = subprocess.run(
                [str(ROOT / "silkcc"), str(source), "-o", str(output)],
                cwd=work, env=env, text=True, capture_output=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(output.is_file())
            self.assertIn("target=silk-os", result.stderr)

    def test_bundled_include_directory_is_automatic(self):
        with tempfile.TemporaryDirectory() as work:
            source = pathlib.Path(work) / "gui.c"
            source.write_text(
                '#include <silk_os.h>\nint main(void) { return TVSIZE(); }\n',
                encoding="utf-8",
            )
            env = os.environ.copy()
            env["SILK_C_COMP_HOME"] = str(ROOT)
            env["PYTHON"] = sys.executable
            result = subprocess.run(
                [str(ROOT / "silkcc"), str(source), "-o", str(pathlib.Path(work) / "gui.silk")],
                cwd=work, env=env, text=True, capture_output=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
