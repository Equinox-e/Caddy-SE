from contextlib import redirect_stdout
import hashlib
import io
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch


class ToolExecTest(unittest.TestCase):
    def test_renamed_linker_has_canonical_unique_version(self):
        with tempfile.TemporaryDirectory() as directory:
            linker = Path(directory) / 'link-r60'
            outputs = []
            for contents in (b'first linker', b'changed linker'):
                linker.write_bytes(contents)
                output = io.StringIO()
                with patch('sys.argv', ['toolexec.py', str(linker), '/sdk/link', '-V=full']), patch('subprocess.check_output', return_value='link-r60 version go1.27.2\n'), redirect_stdout(output):
                    with self.assertRaises(SystemExit) as stop:
                        runpy.run_path(str(Path(__file__).with_name('toolexec.py')), run_name='__main__')
                    self.assertEqual(stop.exception.code, 0)
                result = output.getvalue().strip()
                self.assertEqual(result.split()[:3], ['link', 'version', 'go1.27.2'])
                self.assertTrue(result.endswith(hashlib.sha256(contents).hexdigest()))
                outputs.append(result)
            self.assertNotEqual(*outputs, 'Distinct linker contents must not share a build-cache identity')

    def test_only_linker_is_substituted(self):
        class Executed(Exception):
            pass
        for tool, arguments, want in [('/sdk/compile', ['-o', 'object'], '/sdk/compile'), ('/sdk/link', ['-o', 'program'], '/custom/link-r60')]:
            with self.subTest(tool=tool), patch('sys.platform', 'linux'), patch('sys.argv', ['toolexec.py', '/custom/link-r60', tool, *arguments]), patch('os.execv', side_effect=Executed) as execute:
                with self.assertRaises(Executed):
                    runpy.run_path(str(Path(__file__).with_name('toolexec.py')), run_name='__main__')
                execute.assert_called_once_with(want, [want, *arguments])

    def test_windows_waits_for_exact_child_and_returns_its_exit_code(self):
        for tool, expect in [('link.exe', 'selected.exe'), ('compile.exe', 'compile.exe')]:
            argv = ['toolexec.py', 'selected.exe', tool, '-o', 'file with spaces']
            with self.subTest(tool=tool), patch('sys.platform', 'win32'), patch('sys.argv', argv), \
                    patch('subprocess.call', return_value=17) as call:
                with self.assertRaises(SystemExit) as result:
                    runpy.run_path(str(Path(__file__).with_name('toolexec.py')), run_name='__main__')
                self.assertEqual(result.exception.code, 17)
                call.assert_called_once_with([expect, '-o', 'file with spaces'])


if __name__ == '__main__':
    unittest.main()
