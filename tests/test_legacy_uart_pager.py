"""Exercise the 2.1.1 firmware pager through the live serial PTY."""
import os
from pathlib import Path
import re
import select
import subprocess
import sys
import time

import pytest

tty = pytest.importorskip("tty")

ROOT = Path(__file__).resolve().parents[1]
PROMPT = b'Strike a key when ready . . . '
RESULT = re.compile(rb'\r\n(?:OK|ERROR)\r\n')


@pytest.mark.skipif(os.name != 'posix', reason='PTY required')
def test_211_pager_keystrokes_are_not_collected_as_at_commands(tmp_path):
    firmware = ROOT / 'main211.xmf'
    if not firmware.is_file():
        pytest.skip('optional 2.1.1 firmware unavailable')
    stderr_path = tmp_path / 'modem.stderr'
    with stderr_path.open('wb') as stderr, (tmp_path / 'modem.json').open('wb') as report:
        child = subprocess.Popen([
            sys.executable, '-m', 'courier_emu', 'run', str(firmware),
            '--serial-pty', '--dte-framing', '8N1', '--summary',
        ], cwd=ROOT, stderr=stderr, stdout=report,
            env=dict(os.environ, COURIER_EMU_SYNC='0'))
        fd = None
        try:
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                match = re.search(r'serial console on (\S+)', stderr_path.read_text())
                if match:
                    break
                assert child.poll() is None
                time.sleep(.05)
            else:
                pytest.fail('serial PTY not opened')
            fd = os.open(match[1], os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
            tty.setraw(fd)

            def command(cmd, key=None):
                os.write(fd, cmd + b'\r')
                response = bytearray()
                prompts = 0
                deadline = time.monotonic() + 20
                while time.monotonic() < deadline:
                    if select.select([fd], [], [], .1)[0]:
                        response.extend(os.read(fd, 8192))
                        if key and response.count(PROMPT) > prompts:
                            prompts += 1
                            os.write(fd, key)
                        if RESULT.search(response):
                            return bytes(response), prompts
                    assert child.poll() is None
                pytest.fail(f'{cmd!r}: stopped after {prompts} prompts: {response[-120:]!r}')

            assert command(b'ATE0Q0V1')[0].endswith(b'\r\nOK\r\n')
            full, prompts = command(b'ATI10', b'q')
            assert prompts == 8
            assert [int(i) for i in re.findall(rb'#(\d+)\s+\[NO PSW\]', full)] == list(range(80))
            assert full.endswith(b'\r\nOK\r\n')
            assert command(b'AT%V')[0] == b'\r\nERROR\r\n'
            aborted, prompts = command(b'ATI10', b'\x03')
            assert prompts == 1
            assert [int(i) for i in re.findall(rb'#(\d+)\s+\[NO PSW\]', aborted)] == list(range(10))
            assert aborted.endswith(b'^C\r\nOK\r\n')
            assert b'USRobotics Courier V.Everything EXT' in command(b'ATI3')[0]
        finally:
            if fd is not None:
                os.close(fd)
            child.terminate()
            try:
                child.wait(15)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
