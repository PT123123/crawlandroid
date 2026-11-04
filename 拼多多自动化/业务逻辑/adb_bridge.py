"""电脑端和平板之间的一条线：adb forward + 只绑回环的 HTTP 控制口。

所有命令都显式带 -s，绝不 kill-server；端口被别的设备占了就报错，不抢。
"""
import json
import os
import shutil
import subprocess
import sys
import urllib.request

REMOTE_PORT = 8778
LOCAL_PORT = 18778
DEVICE_DIR = '/sdcard/Android/data/com.ted.pddauto/files/Documents/pdd_auto'


def adb_path():
    return os.environ.get('ADB') or shutil.which('adb') or 'adb'


def run_adb(serial, *parts, timeout=30):
    cmd = [adb_path(), '-s', serial, *parts]
    return subprocess.run(cmd, capture_output=True, timeout=timeout,
                          text=True, encoding='utf-8', errors='replace')


class Bridge:
    def __init__(self, serial, local_port=LOCAL_PORT):
        if not serial or not serial.strip():
            raise SystemExit('必须用 --serial 指定一台 adb devices 里的设备')
        self.serial = serial.strip()
        self.local = f'tcp:{local_port}'
        self.local_port = local_port

    def ensure_forward(self):
        result = run_adb(self.serial, 'forward', '--list')
        if result.returncode:
            raise RuntimeError(f'adb forward --list 失败：{result.stderr.strip()}')
        for line in result.stdout.splitlines():
            fields = line.split()
            if len(fields) < 3 or fields[1] != self.local:
                continue
            if fields[0] == self.serial and fields[2] == f'tcp:{REMOTE_PORT}':
                return
            raise RuntimeError(
                f'{self.local} 已被 {fields[0]} 转发到 {fields[2]}；换一个 --local-port'
            )
        added = run_adb(self.serial, 'forward', self.local, f'tcp:{REMOTE_PORT}')
        if added.returncode:
            raise RuntimeError(f'建立转发失败：{added.stderr.strip() or added.stdout.strip()}')

    def request(self, path, body=None):
        self.ensure_forward()
        url = f'http://127.0.0.1:{self.local_port}{path}'
        data = body.encode('utf-8') if body is not None else None
        with urllib.request.urlopen(urllib.request.Request(url, data=data), timeout=12) as response:
            return response.read().decode('utf-8')

    def json_request(self, path, body=None):
        text = self.request(path, body)
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return {'raw': text}

    def pull(self, remote_relative, local_dir):
        """把设备暂存目录里的一个文件拉到本地；目录不存在就创建。"""
        os.makedirs(local_dir, exist_ok=True)
        target = os.path.join(local_dir, os.path.basename(remote_relative))
        result = run_adb(self.serial, 'pull', f'{DEVICE_DIR}/{remote_relative}', target, timeout=180)
        if result.returncode:
            raise RuntimeError(f'拉取 {remote_relative} 失败：{result.stderr.strip() or result.stdout.strip()}')
        return target

    def list_files(self):
        """列出暂存目录里的文件名；设备端没目录时返回空表。"""
        result = run_adb(self.serial, 'shell', f'ls {DEVICE_DIR}', timeout=30)
        if result.returncode:
            return []
        return [name.strip() for name in result.stdout.splitlines() if name.strip() and 'No such file' not in name]


def print_json(payload):
    text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False, indent=2)
    try:
        print(text, flush=True)
    except UnicodeEncodeError:
        # 控制台代码页是 GBK（PowerShell 默认）时中文直接抛异常，整条命令看不出结果；
        # 退回写 UTF-8 字节流，终端认 UTF-8 就正常显示，认不了也比报错强。
        sys.stdout.buffer.write(text.encode('utf-8', 'replace') + b'\n')
        sys.stdout.buffer.flush()


def require_python():
    if sys.version_info < (3, 9):
        raise SystemExit('需要 Python 3.9+')
