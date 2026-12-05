"""Run a portable EvalSuiteManifest against a reviewed local adapter or frozen outputs.

No model/provider is installed or selected here. Reports are analysis evidence,
never a release authorization. Uses Python standard library only.
"""
import argparse
import hashlib
import json
import math
from pathlib import Path
import subprocess
import sys


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(',', ':')).encode()).hexdigest()


def local_file(root, value):
    path = (root / value).resolve()
    if not path.is_relative_to(root.resolve()) or not path.is_file():
        raise ValueError('资源必须是评测包内存在的文件')
    return path


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def lookup(value, pointer):
    if pointer == '':
        return value
    if not pointer.startswith('/'):
        raise ValueError('断言路径必须是 JSON Pointer')
    for key in pointer[1:].split('/'):
        key = key.replace('~1', '/').replace('~0', '~')
        value = value[int(key)] if isinstance(value, list) else value[key]
    return value


def rule_check(output, rule):
    try:
        value = lookup(output, rule['path'])
        if rule['op'] == 'equals':
            return value == rule['value']
        if rule['op'] == 'length':
            return len(value) == rule['value']
        if rule['op'] == 'contains':
            return rule['value'] in value
        if rule['op'] == 'absent':
            return False
        raise ValueError('未知断言操作')
    except (KeyError, IndexError, TypeError):
        return rule['op'] == 'absent'


def call_script(path, request, timeout):
    result = subprocess.run([sys.executable, '-X', 'utf8', str(path)], input=json.dumps(request),
                            text=True, encoding='utf-8', capture_output=True,
                            timeout=timeout, cwd=path.parent, check=True)
    return json.loads(result.stdout)


def evaluate(manifest_path, adapter=None):
    root = manifest_path.resolve().parent
    manifest = read_json(manifest_path)
    if manifest.get('schemaVersion') != 'deepseen-eval-suite-v1':
        raise ValueError('不支持的 EvalSuiteManifest 版本')
    if not manifest.get('datasetVersion') or not manifest.get('skillId'):
        raise ValueError('评测必须有数据集版本和 Skill ID')
    cases = manifest['cases']
    ids = [case['id'] for case in cases]
    if not cases or len(set(ids)) != len(ids):
        raise ValueError('用例不能为空且编号必须唯一')
    timeout = manifest.get('timeoutSeconds', 60)
    if not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError('超时预算必须是正数')
    adapter_path = local_file(root, adapter) if adapter else None
    if adapter_path and manifest.get('maxAdapterCalls', 0) < len(cases) * 2:
        raise ValueError('适配器调用预算不足；请在已授权范围内声明 maxAdapterCalls')
    # Validate the whole package before invoking an adapter with possible costs.
    for case in cases:
        if case.get('partition') not in ('TRAIN', 'VALIDATION', 'TEST'):
            raise ValueError('用例必须声明数据分区')
        if not case.get('source') or not case.get('input'):
            raise ValueError('用例必须有输入和来源')
        if 'routing' in case:
            expected = case['routing'].get('expectedSkillIds')
            if not isinstance(expected, list) or any(not isinstance(x, str) or not x for x in expected) or len(set(expected)) != len(expected):
                raise ValueError('路由用例需要唯一的预期技能集合；不触发使用空数组')
        for variant in ('baseline', 'candidate'):
            local_file(root, manifest['variants'][variant])
            if not adapter_path:
                local_file(root, case['outputs'][variant])
        if not case.get('judges'):
            raise ValueError('用例必须声明判定器')
        for judge in case['judges']:
            if judge['type'] not in ('rule', 'script', 'paired'):
                raise ValueError('不支持的判定器')
            if judge['type'] == 'script':
                local_file(root, judge['file'])
            if judge['type'] == 'rule' and (not judge.get('rules') or any(
                r.get('op') not in ('equals', 'length', 'contains', 'absent')
                or not isinstance(r.get('path'), str)
                or (r['path'] != '' and not r['path'].startswith('/'))
                or (r['op'] != 'absent' and 'value' not in r)
                for r in judge['rules']
            )):
                raise ValueError('规则为空或格式无效')
    rows = []
    for case in cases:
        row = {'caseId': case['id'], 'partition': case['partition'],
               'inputHash': digest(case['input']), 'runs': {}}
        # Ground truth stays in the analysis report, never in the adapter request.
        if 'routing' in case:
            row['routing'] = case['routing']
        for variant in ('baseline', 'candidate'):
            try:
                skill_path = local_file(root, manifest['variants'][variant])
                request = {'caseId': case['id'], 'input': case['input'],
                           'variant': variant, 'skillPath': str(skill_path),
                           'inputHash': row['inputHash']}
                receipt = (call_script(adapter_path, request, timeout) if adapter_path
                           else read_json(local_file(root, case['outputs'][variant])))
                if not isinstance(receipt, dict) or 'output' not in receipt:
                    raise ValueError('执行回执缺少 output')
                output = receipt['output']
                checks = []
                for judge in case['judges']:
                    if judge['type'] == 'rule':
                        passed = all(rule_check(output, rule) for rule in judge['rules'])
                        if not judge['rules']:
                            raise ValueError('规则判定器不能为空')
                    elif judge['type'] == 'script':
                        verdict = call_script(local_file(root, judge['file']),
                                              {'input': case['input'], 'output': output}, timeout)
                        if type(verdict.get('passed')) is not bool:
                            raise ValueError('脚本判定器必须返回布尔 passed')
                        passed = verdict['passed']
                    else:
                        # Subjective judges are run independently on anonymized pairs.
                        passed = None
                    checks.append({'type': judge['type'], 'passed': passed})
                row['runs'][variant] = {
                    'status': ('FAIL' if any(c['passed'] is False for c in checks) else
                               'NEEDS_EVIDENCE' if any(c['passed'] is None for c in checks) else 'PASS'),
                    'checks': checks, 'outputHash': digest(output),
                    'skillHash': hashlib.sha256(skill_path.read_bytes()).hexdigest(),
                    'evidenceKind': 'ADAPTER_EXECUTION' if adapter_path else 'CONTRACT_REPLAY',
                    'receipt': receipt,
                }
            except (ValueError, KeyError, OSError, UnicodeError, subprocess.SubprocessError) as exc:
                row['runs'][variant] = {'status': 'ERROR', 'errorType': type(exc).__name__,
                                        'messageZh': '该用例执行或校验失败；保留其他用例结果。'}
        rows.append(row)
    return {'schemaVersion': 'deepseen-eval-report-v1', 'suiteHash': digest(manifest),
            'datasetVersion': manifest['datasetVersion'], 'skillId': manifest['skillId'],
            'evaluatorHash': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            'adapterHash': hashlib.sha256(adapter_path.read_bytes()).hexdigest() if adapter_path else None,
            'evidenceScope': 'ANALYSIS_ONLY', 'releaseAuthorized': False,
            'noticeZh': '报告仅证明所执行检查；契约回放不证明模型或成片质量，未决配对评审仍需取证。',
            'cases': rows}


def main():
    parser = argparse.ArgumentParser(description='执行 Skill 评测包；不自动安装引擎或发布')
    parser.add_argument('--manifest', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--adapter', help='包内已审核的 Python 执行适配器；省略时只回放冻结产物')
    args = parser.parse_args()
    try:
        report = evaluate(args.manifest, args.adapter)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        # Never overwrite a previous experiment receipt.
        with args.output.open('x', encoding='utf-8') as stream:
            json.dump(report, stream, ensure_ascii=False, indent=2)
        print(json.dumps({'report': str(args.output), 'noticeZh': report['noticeZh']}, ensure_ascii=False))
        baselines = [case['runs']['baseline'] for case in report['cases']]
        candidates = [case['runs']['candidate'] for case in report['cases']]
        # A failing baseline can demonstrate the problem a successful candidate fixes.
        # Missing baseline evidence and candidate failures remain non-success.
        if any(r['status'] == 'ERROR' for r in baselines) or any(r['status'] in ('FAIL', 'ERROR') for r in candidates):
            return 1
        return 2 if any(r['status'] == 'NEEDS_EVIDENCE' for r in baselines + candidates) else 0
    except (ValueError, KeyError, OSError) as exc:
        print(json.dumps({'status': 'ERROR', 'errorType': type(exc).__name__,
                          'messageZh': '评测配置或输出路径无效；未覆盖已有报告。'}, ensure_ascii=False))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
