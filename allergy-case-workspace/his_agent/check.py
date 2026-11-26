"""Reproducible isolated verification; never authenticates to real HIS."""
import argparse
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


def run():
    base = Path(__file__).resolve().parent
    suite = unittest.defaultTestLoader.discover(str(base / 'tests'), pattern='test_*.py', top_level_dir=str(base.parent))
    # Route-level role gates live in the real review HTTP handler, not in the
    # native-service fixture. Always exercise that boundary in adapter checks.
    sys.path.insert(0,str(base.parent/'review_app'))
    suite.addTests(unittest.defaultTestLoader.loadTestsFromName('test_capture_role_routing'))
    # These read-only bridge boundaries feed actual model tasks and the two
    # specialty modules; keep their existing synthetic checks in this command.
    for module in ('clinic_app.test_agent_context','clinic_app.test_agent_test_state',
                   'clinic_app.test_timeline','clinic_app.test_specialty_register'):
        suite.addTests(unittest.defaultTestLoader.loadTestsFromName(module))
    result = unittest.TextTestRunner(verbosity=1, stream=sys.stderr).run(suite)
    messages = [
        {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {'protocolVersion': '2025-11-25', 'capabilities': {}, 'clientInfo': {'name': 'isolated-check', 'version': '1'}}},
        {'jsonrpc': '2.0', 'method': 'notifications/initialized'},
        {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'},
        {'jsonrpc': '2.0', 'id': 3, 'method': 'tools/call', 'params': {'name': 'connection', 'arguments': {}}},
    ]
    with tempfile.TemporaryDirectory(prefix='openhis-mcp-smoke-') as runtime:
        env = {**os.environ, 'PYTHONPATH': str(base.parent), 'PYTHONNOUSERSITE': '1'}
        process = subprocess.run([sys.executable, '-m', 'his_agent', '--runtime', runtime],
            input=''.join(json.dumps(m) + '\n' for m in messages), text=True, capture_output=True, env=env, timeout=12)
    replies = [json.loads(line) for line in process.stdout.splitlines()]
    protocol_ok = process.returncode == 0 and len(replies) == 3 and replies[0].get('result', {}).get('serverInfo', {}).get('name') == 'openhis-simulation-adapter' and not replies[-1].get('result', {}).get('isError', True)
    return {'passed': result.wasSuccessful() and protocol_ok,
            'isolated_tests': result.testsRun, 'failures': len(result.failures), 'errors': len(result.errors),
            'mcp_subprocess_handshake_and_connection': protocol_ok,
            'mcp_tool_count': len(replies[1].get('result', {}).get('tools', [])) if len(replies) > 1 else 0,
            'real_patient_writes': 0, 'real_inventory_or_payment_writes': 0,
            'note': 'Synthetic native/HTTP workflows, capture role gates, task-shaped retries/restarts, history filtering and specialty projections; not live end-to-end acceptance.'}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    report = run()
    text = json.dumps(report, ensure_ascii=False, indent=2) + '\n'
    if args.output:
        args.output.write_text(text, encoding='utf8')
    print(text, end='')
    sys.exit(0 if report['passed'] else 1)
