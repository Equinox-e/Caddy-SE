"""Validate the frozen2026-10-10 paced HTTP diagnostic; never qualify the product."""
import argparse
import hashlib
import json
from pathlib import Path
import statistics

IMAGES = {
    'native-r11': 'sha256:9952a7e9bfdb162354adb7f04880ea744b94f4b30f7d9ebca55ce01ad9bdeecb',
    'caddy-source': 'sha256:f1f65edf76753fa4438f5ca32d0d3e2f2831da0e5cee7c89cf91719e206a7a96',
    'nginx': 'sha256:552e7481ca93ffccd046aa658dbbed22caefbc09c66fa7cd247cbb90b8a5c609',
}
EXECUTABLES = {
    'native-r11': '203ea27d20d3fc60f694fffb9313783c291518c1f95a412c7a27cc43c6cd8f6a',
    'caddy-source': 'dc41033acfc619b1b164941bd5ef9a436f44f1aa93cffff334a36037d733f6d8',
    'nginx': '7b9544766afdaf9674cf139bea598d5f14fae36b69182e03acb1d0f1587da9bd',
}
TOOL = '0fcf91c477e389b062bce5cec24c7f9d183a9a8246a317c21612d0b2e4cfe435'


def require(test, message):
    if not test:
        raise ValueError(message)


def workload(result, rate, seconds):
    require(result['requests'] == rate * seconds and result['concurrency'] == 64, 'workload counts')
    require(result['warmup_requests'] == 1000 and result['concurrent_preparation_requests'] == 64, 'preparation')
    require(result['offered_requests_per_second'] == rate and result['offered_schedule_seconds'] == seconds, 'schedule')
    require(result['response_bytes'] == 1024 and result['http'] == 'HTTP/1.1 keep-alive, no TLS', 'HTTP fixture')
    require(all(result[key] == 0 for key in ('errors', 'fetch_errors', 'body_errors', 'status_errors', 'payload_errors')), 'delivery error')
    require(result['seconds'] >= (rate * seconds - 1) / rate, 'schedule duration')
    require(abs(result['requests_per_second'] - result['requests'] / result['seconds']) < .01, 'RPS arithmetic')
    require(0 <= result['service_p99_ms'] <= result['scheduled_p99_ms'] <= result['scheduled_max_ms'], 'latency order')
    require(0 <= result['queue_p99_ms'] <= result['scheduled_p99_ms'], 'queue order')


def core_headroom(cores):
    require(set(cores) == {'cpu0', 'cpu1'}, 'core scope')
    for record in cores.values():
        ticks = record['ticks']
        require(len(ticks) == 8 and all(t >= 0 for t in ticks) and sum(ticks) > 0, 'core ticks')
        busy = 100 * (sum(ticks) - ticks[3] - ticks[4]) / sum(ticks)
        steal = 100 * ticks[7] / sum(ticks)
        require(abs(busy - record['busy_percent']) < 1e-7 and abs(steal - record['steal_percent']) < 1e-7, 'core arithmetic')
    return cores['cpu0']['busy_percent'] < 75 and all(core['steal_percent'] < 1 for core in cores.values())


def audit(root, allow_partial=False):
    inputs = json.loads((root / 'inputs.json').read_text())
    require(inputs['images'] == IMAGES and inputs['tool_sha256'] == TOOL, 'frozen inputs')
    require(inputs['timed_schedule_seconds'] == 30 and inputs['repeats'] == 3 and inputs['concurrency'] == 64, 'series parameters')
    require(inputs['proxy_cpu'] == 1 and inputs['client_origin_cpu'] == 0, 'CPU assignment')
    rates = json.loads((root / 'selected-rates.json').read_text())
    require(rates == [5000, 10000], 'calibrated cohort rates')
    calibration = json.loads((root / 'calibration.json').read_text())
    require([r['rate'] for r in calibration] == [5000, 10000, 15000], 'calibration matrix')
    for row in calibration:
        rate = row['rate']
        workload(row['result'], rate, 5)
        good = core_headroom(row['host_cores']) and row['result']['requests_per_second'] >= rate * .99 and row['result']['queue_p99_ms'] < 5
        require(row['headroom_pass'] == good and good == (rate in rates), 'calibration headroom')
    raw = (root / 'results.json').read_bytes()
    rows = json.loads(raw)
    expected = {(rate, repeat, variant) for rate in rates for repeat in range(3) for variant in IMAGES}
    keys = [(row['rate'], row['repeat'], row['variant']) for row in rows]
    require(len(keys) == len(set(keys)) and set(keys) <= expected, 'duplicate/out-of-matrix case')
    terminal_path = root / 'terminal.json'
    complete = terminal_path.exists() and set(keys) == expected
    if terminal_path.exists():
        terminal = json.loads(terminal_path.read_text())
        require(terminal['complete'] is True and terminal['windows'] == len(rows), 'terminal failure/count')
        require(terminal['rates'] == rates and terminal['seconds'] == 30 and terminal['repeats'] == 3, 'terminal scope')
    require(complete or allow_partial, 'incomplete diagnostic')
    cases = []
    for row in rows:
        rate, repeat, variant = row['rate'], row['repeat'], row['variant']
        require(row['image'] == IMAGES[variant] and row['executable_sha256'] == EXECUTABLES[variant], 'actual runtime identity')
        label = '%d-%d-%s' % (rate, repeat, variant)
        runtime = json.loads((root / (label + '-runtime.json')).read_text())
        require(runtime['image'] == IMAGES[variant] and runtime['executable_sha256'] == EXECUTABLES[variant], 'runtime record')
        require(runtime['uid'] == ['10001'] * 4 and int(runtime['cap_eff'], 16) == 0 and runtime['nnp'] == '1', 'UID/capabilities/NNP')
        require(runtime['memory_max'] == '536870912' and runtime['swap_max'] == '0' and runtime['cpu_max'].split()[0] == 'max', 'resource policy')
        require(row['resource_scope'] == 'proxy complete invocation: warmup + concurrent preparation + measured schedule', 'resource window')
        workload(row['result'], rate, 30)
        require(row['observation_seconds'] >= row['result']['seconds'] and row['proxy_cpu_seconds'] > 0, 'CPU observation')
        require(row['origin_cpu_seconds'] >= 0 and row['generator_cpu_seconds'] >= 0, 'external CPU')
        samples = row['samples']
        require(len(samples) >= 100 and all(s['rss'] > 0 and s['memory_current'] > 0 for s in samples), 'RSS sampling')
        require(row['proxy_rss_peak_bytes'] == max(s['rss'] for s in samples), 'peak RSS arithmetic')
        events = dict(line.split() for line in row['memory_events'].splitlines())
        require(int(events['oom']) == 0 and int(events['oom_kill']) == 0, 'OOM')
        headroom = core_headroom(row['host_cores'])
        delivered = row['result']['requests_per_second'] >= rate * .99
        queue = row['result']['queue_p99_ms'] < 5
        cases.append({'rate': rate, 'repeat': repeat, 'variant': variant,
                      'headroom_and_dispatch_pass': headroom and delivered and queue,
                      'scheduled_p99_ms': row['result']['scheduled_p99_ms'],
                      'service_p99_ms': row['result']['service_p99_ms'],
                      'queue_p99_ms': row['result']['queue_p99_ms'],
                      'proxy_cpu_seconds': row['proxy_cpu_seconds'],
                      'rss_mb': row['proxy_rss_peak_bytes'] / 1e6})
    medians = []
    for rate in rates:
        for variant in IMAGES:
            group = [row for row in cases if row['rate'] == rate and row['variant'] == variant]
            if group:
                medians.append({'rate': rate, 'variant': variant, 'windows': len(group),
                                **{key: statistics.median(row[key] for row in group) for key in (
                                    'scheduled_p99_ms', 'service_p99_ms', 'queue_p99_ms', 'proxy_cpu_seconds', 'rss_mb')}})
    return {'complete': complete, 'windows': len(cases), 'raw_sha256': hashlib.sha256(raw).hexdigest(),
            'all_recorded_evidence_checks_passed': True,
            'all_client_origin_headroom_and_dispatch_checks_passed': bool(cases) and all(row['headroom_and_dispatch_pass'] for row in cases),
            'resource_scope_includes_warmup': True,
            'product_or_http_superiority_qualified': False, 'maximum_capacity_qualified': False,
            'cases': cases, 'medians': medians}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--allow-partial', action='store_true')
    args = parser.parse_args()
    result = audit(args.root, args.allow_partial)
    args.output.write_text(json.dumps(result, indent=2), encoding='utf-8')
    print(json.dumps({k: v for k, v in result.items() if k not in ('cases', 'medians')}, indent=2))
