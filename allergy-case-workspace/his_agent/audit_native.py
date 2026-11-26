"""Offline contract/source audit; never logs in or submits HIS operations."""
import argparse
import json
import subprocess
from collections import Counter
from pathlib import Path

from .build_hospital_catalog import build, methods


CORE = (
    'whale-web/src/main/java/com/openhis/whale/web/api/AppServiceControllerRegistrar.java',
    'whale-web/src/main/java/com/openhis/whale/web/config/DynamicOpenApiCustomizer.java',
    'whale-core/src/main/java/com/openhis/whale/core/infrastructure/transaction/AppServiceAspect.java',
    'whale-core/src/main/java/com/openhis/whale/core/infrastructure/transaction/ReadOnlyTransactionAspect.java',
    'whale-core/src/main/java/com/openhis/whale/core/infrastructure/permission/PermissionAspect.java',
    'whale-permission/src/main/java/com/openhis/whale/permission/infrastructure/PermissionChecker.java',
)


def audit(document, repo, catalog_path):
    catalog = json.loads(catalog_path.read_text())
    module_root = repo / 'openhis-health-opensource'
    regenerated = build(document, module_root)
    operations = catalog['operations']
    enabled = {k: v for k, v in operations.items() if not v['excluded']}
    mismatches = [k for k in set(operations) | set(regenerated['operations'])
                  if operations.get(k) != regenerated['operations'].get(k)]
    schemas = document.get('components', {}).get('schemas', {})
    missing_routes, missing_refs, missing_parameters = [], [], []
    for key, op in enabled.items():
        native = document['paths'].get('/api/app/' + op['route'], {}).get('post')
        if native is None:
            missing_routes.append(key)
            continue
        request = native.get('requestBody', {}).get('content', {}).get('application/json', {}).get('schema', {})
        ref = request.get('$ref', '').split('/')[-1]
        if ref and ref not in schemas:
            missing_refs.append(key)
        if not op['parameter_variants']:
            missing_parameters.append(key)

    # Compare the actual original checkout revision as well as today's source.
    original_methods, absent_original = {}, []
    for key, op in enabled.items():
        source = op.get('source')
        if source not in original_methods:
            result = subprocess.run(['git', 'show', 'HEAD:openhis-health-opensource/' + source], cwd=repo,
                                    capture_output=True, text=True, check=True)
            original_methods[source] = methods(result.stdout)
        name = op['route'].split('/')[-1]
        if not any(m['visibility'] == 'public' for m in original_methods[source].get(name, [])):
            absent_original.append(key)

    framework = 'openhis-health-opensource/whale-framework/'
    core = [framework + p for p in CORE]
    for path in core:
        if not (repo / path).is_file():
            raise ValueError('Missing original framework source: ' + path)
    changed_core = subprocess.run(['git', 'diff', 'HEAD', '--name-only', '--', *core],
                                  cwd=repo, capture_output=True, text=True, check=True).stdout.splitlines()
    revision = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=repo, capture_output=True,
                              text=True, check=True).stdout.strip()
    return {
        'passed': not any((mismatches, missing_routes, missing_refs, missing_parameters,
                           absent_original, changed_core)),
        'original_revision': revision,
        'registered_operations': len(operations), 'enabled': len(enabled),
        'excluded': len(operations) - len(enabled),
        'catalog_rebuild_mismatches': sorted(mismatches),
        'missing_live_routes': missing_routes, 'missing_top_level_schema_refs': missing_refs,
        'missing_public_signatures': missing_parameters,
        'enabled_methods_absent_from_original_revision': absent_original,
        'modified_original_framework_files': changed_core,
        'read_basis': dict(Counter(op['read_basis'] for op in enabled.values() if op['mode'] == 'read')),
        'operations_with_native_permission_gates': sum(bool(op['native_required_permissions']) for op in enabled.values()),
        'operations_with_native_capability_gates': sum(bool(op['native_required_capabilities']) for op in enabled.values()),
        'binding_warnings': {k: op['binding_warning'] for k, op in enabled.items() if op.get('binding_warning')},
        'limits': 'Static route, source and request-contract coverage. No business writes or end-to-end workflow certification.',
    }


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--openapi', type=Path, required=True)
    parser.add_argument('--repo', type=Path, required=True)
    parser.add_argument('--catalog', type=Path, default=Path(__file__).with_name('hospital_routes.json'))
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    result = audit(json.loads(args.openapi.read_text()), args.repo, args.catalog)
    rendered = json.dumps(result, ensure_ascii=False, indent=2) + '\n'
    if args.output:
        args.output.write_text(rendered)
    print(rendered, end='')
    raise SystemExit(0 if result['passed'] else 1)
