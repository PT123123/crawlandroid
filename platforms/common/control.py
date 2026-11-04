"""Shared PC control over a per-device, loopback-only adb forward."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import urllib.request

from adb_transport import run_adb


def main(*, serial, env, local_port, remote_dir, root, repair=False):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = ['status', 'start', 'stop', 'screen', 'log', 'pull']
    if repair:
        commands.append('repair')
    parser.add_argument('command', nargs='?', default='status', choices=commands)
    parser.add_argument('--serial', default=os.environ.get(env, serial))
    parser.add_argument('--local-port', type=int, default=local_port)
    parser.add_argument('--watch', action='store_true', help='Watch status; repair adb forward on each poll')
    args = parser.parse_args()
    if not args.serial.strip():
        parser.error('--serial must name one device from adb devices')
    if not 1 <= args.local_port <= 65535:
        parser.error('--local-port must be in 1..65535')
    if args.watch and args.command != 'status':
        parser.error('--watch is only supported for status')

    def adb(*parts):
        result = run_adb(args.serial, *parts, timeout=30)
        if result.returncode:
            raise RuntimeError(result.stderr.strip() or result.stdout.strip() or 'adb failed')
        return result.stdout

    def ensure_forward():
        local = f'tcp:{args.local_port}'
        expected_remote = 'tcp:8777'
        forwards = adb('forward', '--list')
        for line in forwards.splitlines():
            fields = line.split()
            if len(fields) < 3 or fields[1] != local:
                continue
            if fields[0] == args.serial and fields[2] == expected_remote:
                return
            owner = fields[0] or 'unknown device'
            target = fields[2] or 'unknown target'
            raise RuntimeError(
                f'adb local port {local} is already forwarded by {owner} to {target}; '
                'choose another --local-port'
            )
        adb('forward', local, expected_remote)

    def request():
        ensure_forward()
        path = {'status': '/status', 'start': '/start', 'stop': '/stop',
                'screen': '/screen', 'log': '/tail?n=80', 'repair': '/start?mode=repair'}[args.command]
        with urllib.request.urlopen(f'http://127.0.0.1:{args.local_port}{path}', timeout=8) as response:
            data = response.read().decode('utf-8')
        if args.command in ('status', 'start', 'stop', 'repair'):
            state = json.loads(data)
            if state.get('ok') is False:
                raise RuntimeError(state.get('error', data))
        print(data, flush=True)

    try:
        if args.command == 'pull':
            target = Path(root) / 'output'
            target.mkdir(parents=True, exist_ok=True)
            print(adb('pull', remote_dir, str(target)))
        elif args.watch:
            while True:
                try:
                    request()
                except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
                    print(f'{args.serial}: {exc}; retry in 4s', file=sys.stderr, flush=True)
                time.sleep(4)
        else:
            request()
    except KeyboardInterrupt:
        return
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        parser.exit(1, f'{args.serial}: {exc}\n')
