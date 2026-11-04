"""Offline checks: device isolation, forwarding, command errors and pull paths."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch, MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'platforms/common'))
import control
import adb_transport


class ControlTests(unittest.TestCase):
    def invoke(self, args, response=b'{"ok":true}', adb_code=0):
        request = MagicMock()
        request.return_value.__enter__.return_value.read.return_value = response
        result = subprocess.CompletedProcess([], adb_code, 'ok', 'offline error')
        with tempfile.TemporaryDirectory() as root, \
                patch.object(sys, 'argv', ['monitor', *args]), \
                patch.object(control, 'run_adb', return_value=result) as adb, \
                patch.object(control.urllib.request, 'urlopen', request), \
                patch('builtins.print'):
            control.main(serial='phone', env='TEST_CRAWLANDROID_SERIAL', local_port=18777,
                         remote_dir='/sdcard/only-this-platform', root=root, repair=True)
        return adb, request

    def invoke_with_forwards(self, args, forward_list):
        request = MagicMock()
        request.return_value.__enter__.return_value.read.return_value = b'{"ok":true}'
        forward_result = subprocess.CompletedProcess([], 0, forward_list, '')
        adb_result = subprocess.CompletedProcess([], 0, '', '')
        with tempfile.TemporaryDirectory() as root, \
                patch.object(sys, 'argv', ['monitor', *args]), \
                patch.object(control, 'run_adb', side_effect=[forward_result, adb_result]) as adb, \
                patch.object(control.urllib.request, 'urlopen', request), \
                patch('builtins.print'):
            try:
                control.main(serial='phone', env='TEST_CRAWLANDROID_SERIAL', local_port=18777,
                             remote_dir='/sdcard/only-this-platform', root=root, repair=True)
                exit_code = 0
            except SystemExit as exc:
                exit_code = exc.code
        return adb, request, exit_code

    def test_serial_and_port_override(self):
        adb, request = self.invoke(['screen', '--serial', 'tablet', '--local-port', '28777'])
        self.assertEqual(adb.call_args_list[0].args,
                         ('tablet', 'forward', '--list'))
        self.assertEqual(adb.call_args_list[1].args,
                         ('tablet', 'forward', 'tcp:28777', 'tcp:8777'))
        request.assert_called_once_with('http://127.0.0.1:28777/screen', timeout=8)

    def test_existing_matching_forward_is_reused(self):
        adb, request, exit_code = self.invoke_with_forwards(
            ['status'], 'phone\ttcp:18777\ttcp:8777\n')
        self.assertEqual(exit_code, 0)
        adb.assert_called_once()
        request.assert_called_once_with('http://127.0.0.1:18777/status', timeout=8)

    def test_forward_collision_is_not_silently_rebound(self):
        adb, request, exit_code = self.invoke_with_forwards(
            ['status'], 'tablet\ttcp:18777\ttcp:8777\n')
        self.assertEqual(exit_code, 1)
        adb.assert_called_once()
        request.assert_not_called()

    def test_wrong_target_forward_is_not_rebound(self):
        adb, request, exit_code = self.invoke_with_forwards(
            ['status'], 'phone\ttcp:18777\ttcp:9999\n')
        self.assertEqual(exit_code, 1)
        adb.assert_called_once()
        request.assert_not_called()

    def test_repair_endpoint(self):
        _, request = self.invoke(['repair'])
        self.assertIn('/start?mode=repair', request.call_args.args[0])

    def test_pull_does_not_call_http(self):
        adb, request = self.invoke(['pull'])
        self.assertEqual(adb.call_args.args[:3], ('phone', 'pull', '/sdcard/only-this-platform'))
        self.assertEqual(Path(adb.call_args.args[3]).name, 'output')
        request.assert_not_called()

    def test_adb_failure_returns_nonzero(self):
        with self.assertRaises(SystemExit) as caught:
            self.invoke(['start'], adb_code=1)
        self.assertEqual(caught.exception.code, 1)

    def test_android_rejection_returns_nonzero(self):
        with self.assertRaises(SystemExit) as caught:
            self.invoke(['start'], response=b'{"ok":false,"error":"service not connected"}')
        self.assertEqual(caught.exception.code, 1)

    def test_watch_cannot_repeat_start(self):
        with self.assertRaises(SystemExit) as caught:
            self.invoke(['start', '--watch'])
        self.assertEqual(caught.exception.code, 2)

    def test_transport_never_uses_default_device(self):
        with patch.object(adb_transport.subprocess, 'run') as run:
            adb_transport.run_adb('tablet', 'devices')
        self.assertEqual(run.call_args.args[0], ['adb', '-s', 'tablet', 'devices'])


if __name__ == '__main__':
    unittest.main()
