"""Probe the selected Mihomo AI node; scan its group only on confirmed failure."""
import argparse
import ctypes
from ctypes import wintypes
import datetime
import email.utils
import json
import os
import pathlib
import re
import subprocess
import time
import urllib.parse

import yaml

GROUP = '\U0001f916 AI \u4f18\u9009'
HERE = pathlib.Path(__file__).resolve().parent
ROOT = pathlib.Path(os.environ['APPDATA']) / 'io.github.clash-verge-rev.clash-verge-rev'


def win_process_names():
    """Return lowercase executable names of active processes without spawning a console."""
    if os.name != 'nt':
        return set()
    TH32CS_SNAPPROCESS = 0x00000002
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ('dwSize', wintypes.DWORD),
            ('cntUsage', wintypes.DWORD),
            ('th32ProcessID', wintypes.DWORD),
            ('th32DefaultHeapID', ctypes.c_size_t),
            ('th32ModuleID', wintypes.DWORD),
            ('cntThreads', wintypes.DWORD),
            ('th32ParentProcessID', wintypes.DWORD),
            ('pcPriClassBase', ctypes.c_long),
            ('dwFlags', wintypes.DWORD),
            ('szExeFile', wintypes.WCHAR * 260),
        ]

    kernel32 = ctypes.windll.kernel32
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snap == INVALID_HANDLE_VALUE or snap is None:
        raise OSError('CreateToolhelp32Snapshot failed')
    names = set()
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        if kernel32.Process32FirstW(snap, ctypes.byref(entry)):
            while True:
                names.add(entry.szExeFile.lower())
                if not kernel32.Process32NextW(snap, ctypes.byref(entry)):
                    break
    finally:
        kernel32.CloseHandle(snap)
    return names


def win_is_shutting_down():
    if os.name != 'nt':
        return False
    SM_SHUTTINGDOWN = 0x2000
    return bool(ctypes.windll.user32.GetSystemMetrics(SM_SHUTTINGDOWN))


class AppRelauncher:
    """Relaunch Clash Verge silently after involuntary session-ending exits or crashes."""
    APP_READY_MARKER = 'INFO [System] \u5e94\u7528\u5c31\u7eea'
    MANUAL_QUIT_MARKERS = (
        'Executing quit function',
        'Stopping core for interactive quit or restart',
        '\u542f\u52a8\u9000\u51fa\u6d41\u7a0b',
    )
    SESSION_END_MARKERS = (
        'Starting bounded session-ending best-effort cleanup',
        'Unpreventable session-ending best-effort cleanup',
    )
    UPDATE_MARKERS = (
        'Installing cached update',
        'Update splash window shown',
    )
    UPDATER_RE = re.compile(r'^clash[.\-_ ]?verge.*(?:setup|install|update).*\.exe$', re.I)

    def __init__(self, config=None, log_path=None, list_processes=win_process_names,
                 is_shutting_down=win_is_shutting_down, spawner=None,
                 clock=time.monotonic, wall_time=time.time, sleep=time.sleep):
        cfg = config or {}
        self.enabled = bool(cfg.get('enabled', False))
        exe = cfg.get('executable') or os.path.expandvars(r'%LOCALAPPDATA%\Programs\Clash Verge\clash-verge.exe')
        self.executable = pathlib.Path(exe)
        self.exe_name = self.executable.name.lower()
        self.delay_seconds = max(0, float(cfg.get('delay_seconds', 3)))
        self.cooldown_seconds = max(5, float(cfg.get('cooldown_seconds', 60)))
        self.ready_timeout_seconds = max(1, float(cfg.get('ready_timeout_seconds', 15)))
        self.update_grace_seconds = max(30, float(cfg.get('update_grace_seconds', 180)))
        self.respect_manual_quit = bool(cfg.get('respect_manual_quit', True))
        self.log_path = pathlib.Path(log_path) if log_path else (ROOT / 'logs' / 'latest.log')
        self.list_processes = list_processes
        self.is_shutting_down = is_shutting_down
        self._spawner = spawner
        self.clock = clock
        self.wall_time = wall_time
        self.sleep = sleep
        self.next_relaunch = 0.0
        self.relaunches = 0

    def _running_state(self):
        names = {n.lower() for n in self.list_processes()}
        if self.exe_name in names:
            return 'app_running'
        if any(self.UPDATER_RE.match(n) for n in names):
            return 'updater_running'
        return None

    def inspect_latest_log(self):
        state = {'updating': False, 'manual_quit': False, 'exit_reason': 'unexpected_exit'}
        try:
            if not self.log_path.exists():
                return state
            stat = self.log_path.stat()
            with self.log_path.open('rb') as f:
                if stat.st_size > 16384:
                    f.seek(stat.st_size - 16384)
                tail = f.read().decode('utf-8', errors='replace')
        except OSError:
            return state
        idx = tail.rfind(self.APP_READY_MARKER)
        session_tail = tail[idx:] if idx >= 0 else tail
        age = max(0.0, self.wall_time() - stat.st_mtime)
        if any(m in session_tail for m in self.UPDATE_MARKERS) and age <= self.update_grace_seconds:
            state['updating'] = True
        last_manual = max((session_tail.rfind(m) for m in self.MANUAL_QUIT_MARKERS), default=-1)
        last_session_end = max((session_tail.rfind(m) for m in self.SESSION_END_MARKERS), default=-1)
        if last_session_end >= 0 and last_session_end >= last_manual:
            state['exit_reason'] = 'session_ending'
        elif last_manual >= 0:
            state['manual_quit'] = True
            state['exit_reason'] = 'manual_quit'
        return state

    def spawn(self):
        if self._spawner is not None:
            return self._spawner(self.executable)
        base_flags = getattr(subprocess, 'DETACHED_PROCESS', 0) | getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0)
        breakaway = getattr(subprocess, 'CREATE_BREAKAWAY_FROM_JOB', 0x01000000) if os.name == 'nt' else 0
        for flags in ((base_flags | breakaway, base_flags) if breakaway else (base_flags,)):
            try:
                subprocess.Popen(
                    [str(self.executable)],
                    cwd=str(self.executable.parent),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    close_fds=True,
                    creationflags=flags,
                )
                return
            except PermissionError:
                if flags == base_flags:
                    raise

    def ensure_running(self, api_check=None):
        if not self.enabled:
            return None
        running = self._running_state()
        if running == 'app_running':
            return None
        if self.is_shutting_down():
            return ('paused_system_shutting_down', {})
        if running == 'updater_running':
            return ('paused_app_updating', {'source': 'process'})
        log_state = self.inspect_latest_log()
        if log_state['updating']:
            return ('paused_app_updating', {'source': 'log'})
        if self.respect_manual_quit and log_state['manual_quit']:
            return ('paused_manual_quit', {})
        if not self.executable.exists():
            return ('relaunch_executable_missing', {})
        remaining = self.next_relaunch - self.clock()
        if remaining > 0:
            return ('relaunch_cooldown', {
                'remaining_seconds': int(remaining),
                'exit_reason': log_state['exit_reason'],
            })
        if self.delay_seconds > 0:
            self.sleep(self.delay_seconds)
        if self.is_shutting_down():
            return ('paused_system_shutting_down', {})
        running = self._running_state()
        if running == 'app_running':
            return None
        if running == 'updater_running':
            return ('paused_app_updating', {'source': 'process'})
        started = self.clock()
        self.next_relaunch = started + self.cooldown_seconds
        self.relaunches += 1
        self.spawn()
        ready = False
        if api_check is not None:
            deadline = self.clock() + self.ready_timeout_seconds
            while self.clock() < deadline:
                self.sleep(1)
                try:
                    api_check()
                    ready = True
                    break
                except Exception:
                    pass
        return ('clash_verge_relaunched', {
            'exit_reason': log_state['exit_reason'],
            'controller_ready': ready,
            'startup_seconds': round(self.clock() - started, 2),
            'relaunches': self.relaunches,
        })


def stamp():
    return datetime.datetime.now().astimezone().isoformat(timespec='seconds')


class ControllerError(Exception):
    def __init__(self, status):
        self.status = status
        super().__init__('Controller HTTP ' + str(status))


class PipeAPI:
    def __init__(self, settings):
        self.settings = settings

    def __call__(self, path, method='GET', timeout=12):
        # Reload controller metadata every time: restarts and profile updates may change it.
        cfg = yaml.safe_load((ROOT / 'clash-verge.yaml').read_text(encoding='utf-8'))
        pipe = cfg['external-controller-pipe'].replace('sidecar-release', 'production')
        request = {'socket': pipe, 'secret': cfg.get('secret', ''), 'path': path,
                   'method': method, 'timeout': timeout * 1000}
        result = subprocess.run([self.settings['node'], str(HERE / 'clash-api.cjs')],
                                input=json.dumps(request), capture_output=True, encoding='utf-8',
                                timeout=timeout + 3, creationflags=subprocess.CREATE_NO_WINDOW)
        if result.returncode:
            raise ConnectionError('Controller unavailable')
        response = json.loads(result.stdout)
        if response['status'] >= 300:
            raise ControllerError(response['status'])
        return response.get('data')


class CurlProbe:
    """Check public response headers through the actual local proxy route."""
    def __init__(self, settings):
        self.settings = settings

    def __call__(self, url, expected):
        cfg = yaml.safe_load((ROOT / 'clash-verge.yaml').read_text(encoding='utf-8'))
        port = cfg.get('mixed-port') or cfg.get('port')
        if not port:
            raise ValueError('Local HTTP proxy listener unavailable')
        args = [self.settings['curl'], '--head', '--proxy', 'http://127.0.0.1:' + str(port),
                '--noproxy', '', '--max-time', '5', '--connect-timeout', '4', '--silent',
                '--dump-header', '-', '--output', os.devnull,
                '--write-out', '\nAI_PROBE_METRIC %{http_code} %{time_total}', url]
        result = subprocess.run(args, capture_output=True, encoding='utf-8', errors='replace',
                                timeout=8, creationflags=subprocess.CREATE_NO_WINDOW)
        return self.parse(result.returncode, result.stdout)

    @staticmethod
    def parse(exit_code, output):
        headers, _, metrics = output.rpartition('\nAI_PROBE_METRIC ')
        fields = metrics.split()
        status = int(fields[0]) if fields and fields[0].isdigit() else 0
        seconds = float(fields[1]) if len(fields) > 1 else None
        # Never expose response headers, cookies or bodies to status files or logs.
        data = {'http_status': status, 'seconds': seconds}
        if exit_code or status == 0:
            # A transient TLS reset can happen on a node that is otherwise healthy.
            # Keep exit 35 distinct so the watchdog retries it before changing groups.
            kind = 'transient_tls_error' if exit_code == 35 else 'network_error'
            return {'kind': kind, 'curl_exit': exit_code, **data}
        if status == 200:
            return {'kind': 'ok', **data}
        retry_after = 0
        values = re.findall(r'^retry-after:\s*([^\r\n]+)', headers, re.I | re.M)
        if values:
            try:
                retry_after = max(0, int(values[-1]))
            except ValueError:
                try:
                    retry_after = max(0, int(email.utils.parsedate_to_datetime(values[-1]).timestamp() - time.time()))
                except (ValueError, TypeError, OverflowError):
                    pass
        if status == 429:
            return {'kind': 'rate_limited', 'backoff_seconds': max(300, retry_after), **data}
        if status in (401, 403):
            return {'kind': 'endpoint_refused', 'backoff_seconds': max(600, retry_after), **data}
        return {'kind': 'endpoint_error', 'backoff_seconds': max(300, retry_after), **data}


class Watchdog:
    def __init__(self, api, emit, retry_seconds=2, cooldown_seconds=60, services=None,
                 target_probe=None, relauncher=None, group_name=GROUP):
        self.api = api
        self.emit = emit
        self.retry_seconds = retry_seconds
        self.cooldown_seconds = cooldown_seconds
        self.next_full = 0
        self.single_checks = 0
        self.full_scans = 0
        self.group_name = group_name or GROUP
        self.group_path = '/proxies/' + urllib.parse.quote(self.group_name, safe='')
        self.services = services or []
        self.target_probe = target_probe
        self.relauncher = relauncher
        self.target_index = 0
        self.service_backoff = {}
        self.service_states = {}
        self.current_service = None

    def event(self, status, **values):
        result = {'at': stamp(), 'status': status, 'single_checks': self.single_checks,
                  'full_scans': self.full_scans, **values}
        if self.current_service:
            result.update(service=self.current_service, next_service=self.services[self.target_index % len(self.services)]['name'],
                          services=self.service_states)
        self.emit(result)
        return result

    def probe(self, node, url, expected):
        if self.target_probe:
            self.single_checks += 1
            result = self.target_probe(url, expected)
            self.last_probe = result
            if self.current_service and result['kind'] != 'transient_tls_error':
                self.service_states[self.current_service] = {'at': stamp(), **result}
            return result['kind'] == 'ok'
        path = '/proxies/' + urllib.parse.quote(node, safe='') + '/delay?'
        path += urllib.parse.urlencode({'url': url, 'timeout': 5000, 'expected': expected})
        self.single_checks += 1
        try:
            result = self.api(path)
            return result.get('delay', 0) > 0
        except ControllerError as error:
            if error.status in (503, 504):
                return False
            # Authentication, profile changes and controller errors are not node failures.
            raise

    def endpoint_backoff(self, node):
        if not self.target_probe or self.last_probe['kind'] == 'network_error':
            return None
        delay = self.last_probe.get('backoff_seconds', 300)
        self.service_backoff[self.current_service] = time.monotonic() + delay
        return self.event(self.last_probe['kind'], node=node, backoff_seconds=delay,
                          http_status=self.last_probe.get('http_status'))

    def tick(self):
        self.current_service = None
        if self.relauncher is not None:
            outcome = self.relauncher.ensure_running(api_check=lambda: self.api(self.group_path))
            if outcome is not None:
                status, fields = outcome
                return self.event(status, **fields)
        try:
            return self._probe_tick()
        except ConnectionError:
            if self.relauncher is not None:
                self.current_service = None
                outcome = self.relauncher.ensure_running(api_check=lambda: self.api(self.group_path))
                if outcome is not None:
                    status, fields = outcome
                    return self.event(status, **fields)
            raise

    def _probe_tick(self):
        group = self.api(self.group_path)
        if group.get('type') not in ('URLTest', 'Fallback') or group.get('fixed'):
            return self.event('paused_manual_or_other_group')
        node, url = group['now'], group['testUrl']
        expected = str(group.get('expectedStatus') or '200')
        if self.services:
            service = self.services[self.target_index % len(self.services)]
            self.target_index += 1
            self.current_service = service['name']
            url, expected = service['url'], str(service.get('expected', 200))
            remaining = self.service_backoff.get(self.current_service, 0) - time.monotonic()
            if remaining > 0:
                return self.event('service_backoff', node=node, remaining_seconds=int(remaining))
        if self.probe(node, url, expected):
            return self.event('healthy', node=node)
        backoff = self.endpoint_backoff(node)
        if backoff:
            return backoff
        time.sleep(self.retry_seconds)
        latest = self.api(self.group_path)
        if (latest.get('fixed') or latest.get('testUrl') != group['testUrl'] or
                node not in latest.get('all', [])):
            return self.event('configuration_changed_during_check')
        if self.probe(node, url, expected):
            return self.event('healthy_on_retry', node=node)
        backoff = self.endpoint_backoff(node)
        if backoff:
            return backoff
        if time.monotonic() < self.next_full:
            return self.event('failed_scan_cooldown', node=node)
        # Recheck manual pin immediately before the group API.
        if self.api(self.group_path).get('fixed'):
            return self.event('paused_manual_or_other_group')
        self.next_full = time.monotonic() + self.cooldown_seconds
        self.full_scans += 1
        query = urllib.parse.urlencode({'url': group['testUrl'], 'timeout': 5000,
                                       'expected': str(group.get('expectedStatus') or '200')})
        try:
            delays = self.api('/group/' + urllib.parse.quote(self.group_name, safe='') + '/delay?' + query,
                              timeout=15)
        except ControllerError as error:
            if error.status == 504:
                return self.event('no_healthy_candidate', node=node)
            raise
        if group.get('type') == 'Fallback':
            # Fallback orders nodes by configured priority, not lowest delay.
            # Remove a manual pin so the next connection resumes ordered failover.
            self.api(self.group_path, method='DELETE')
            selected = self.api(self.group_path)['now']
        else:
            latest = self.api(self.group_path)
            if latest.get('fixed'):
                return self.event('manual_selection_during_scan', node=node)
            # Discard the core's 10-second cached choice after all results have arrived.
            self.api(self.group_path, method='DELETE')
            selected = self.api(self.group_path)['now']
        if self.target_probe and not self.probe(selected, url, expected):
            backoff = max(300, self.last_probe.get('backoff_seconds', 0))
            self.service_backoff[self.current_service] = time.monotonic() + backoff
            return self.event('service_unavailable_after_scan', previous=node, selected=selected,
                              healthy_candidates=len(delays), backoff_seconds=backoff)
        return self.event('group_scanned', previous=node, selected=selected,
                          healthy_candidates=len(delays), selected_passed=selected in delays)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--once', action='store_true')
    args = parser.parse_args()
    settings = json.loads((HERE / 'settings.json').read_text(encoding='utf-8'))
    def emit(event):
        temp = HERE / 'status.tmp'
        temp.write_text(json.dumps(event, ensure_ascii=False, indent=2), encoding='utf-8')
        temp.replace(HERE / 'status.json')
        log = HERE / 'events.jsonl'
        if log.exists() and log.stat().st_size > 256 * 1024:
            log.replace(HERE / 'events.previous.jsonl')
        with log.open('a', encoding='utf-8') as f:
            f.write(json.dumps(event, ensure_ascii=False) + '\n')
        if args.once:
            print(json.dumps(event, ensure_ascii=False))
    # The task and any accidental second start must not perform duplicate probes.
    import msvcrt
    lock = open(HERE / 'watchdog.lock', 'a+b')
    # Reading another process's locked byte raises on Windows; use file metadata.
    if os.fstat(lock.fileno()).st_size == 0:
        lock.write(b'0')
        lock.flush()
    lock.seek(0)
    try:
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        return
    services = settings.get('services', [])
    relauncher = AppRelauncher(settings.get('auto_relaunch'))
    watcher = Watchdog(PipeAPI(settings), emit, services=services,
                       target_probe=CurlProbe(settings) if services else None,
                       relauncher=relauncher,
                       group_name=settings.get('group', GROUP))
    while True:
        started = time.monotonic()
        try:
            watcher.tick()
        except Exception as error:
            # Never include controller responses, credentials or raw exceptions in logs.
            watcher.event('controller_or_configuration_unavailable', error_type=type(error).__name__)
        if args.once:
            return
        time.sleep(max(1, settings['interval_seconds'] - (time.monotonic() - started)))


if __name__ == '__main__':
    main()
