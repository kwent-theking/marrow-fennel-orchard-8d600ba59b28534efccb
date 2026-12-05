"""Common process and control helpers for isolated Horizon stand scenarios."""

import json
import re
import subprocess
import time


def ctl_client(bin_dir, env, game):
    """Bind horizon-ctl to the stand client's working directory and socket."""
    def ctl(*args, timeout=15):
        result = subprocess.run(
            [bin_dir / 'horizon-ctl', '--timeout', str(timeout), *map(str, args)],
            env=env, cwd=game, text=True, capture_output=True, timeout=timeout + 10,
        )
        if result.returncode:
            detail = result.stderr.strip() or result.stdout.strip()
            raise ValueError(f'{args[0]}: {detail}')
        return json.loads(result.stdout)

    return ctl


def wait_control(client, evidence, label, read, predicate, timeout=90, *,
                 interval=0.5, timeout_filename=None):
    """Wait for a control response and retain the last response on timeout."""
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        if client.poll() is not None:
            raise RuntimeError(f'Horizon stopped before {label}: {client.returncode}')
        try:
            value = read()
        except (ValueError, subprocess.TimeoutExpired) as error:
            if last is None:
                last = str(error)
        else:
            last = value
            if predicate(value):
                return value
        time.sleep(interval)
    path = evidence / (timeout_filename or f'timeout-{label}.json')
    path.write_text(json.dumps(last, indent=2), encoding='utf-8')
    raise RuntimeError(f'Horizon did not reach {label}')


def wait_status(ctl, client, evidence, label, predicate, timeout=90):
    return wait_control(client, evidence, label, lambda: ctl('status', timeout=5),
                        predicate, timeout)


class ServerConsole:
    """Send NeoForge commands and collect replies through the fixture's server log."""
    def __init__(self, server, log_path):
        self.server = server
        self.log_path = log_path

    def tell(self, *commands):
        self.server.stdin.write(('\n'.join(commands) + '\n').encode())
        self.server.stdin.flush()

    def reply(self, *commands, label, timeout=15):
        start = self.log_path.stat().st_size
        marker = f'HORIZON_PORT_DONE_{label}'
        token = re.compile(rf'(?<!\w){re.escape(marker)}(?!\w)')
        self.tell(*commands, f'say {marker}')
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self.log_path.open('rb') as log:
                log.seek(start)
                lines = log.read().decode('utf-8', 'replace')
            if token.search(lines):
                return lines
            if self.server.poll() is not None:
                break
            time.sleep(0.5)
        raise RuntimeError(f'No reply from the NeoForge server for {label}')


def server_console(server, log_path):
    return ServerConsole(server, log_path)


def stop_process(process, *, timeout=10):
    if process.poll() is None:
        process.terminate()
    try:
        process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()
