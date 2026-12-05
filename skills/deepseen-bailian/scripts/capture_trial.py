"""Capture declared trial evidence and file fingerprints; never run or certify a host."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path


def fingerprint(root, paths):
    if not isinstance(paths, list) or any(not isinstance(p, str) or not p for p in paths):
        raise ValueError('文件列表必须由非空路径组成')
    rows = []
    for value in paths:
        path = (root / value).resolve()
        row = {'path': str(path)}
        try:
            digest = hashlib.sha256()
            size = 0
            with path.open('rb') as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b''):
                    digest.update(block)
                    size += len(block)
            row.update(status='PRESENT', bytes=size, sha256=digest.hexdigest())
        except OSError as exc:
            row.update(status='UNREADABLE', errorType=type(exc).__name__)
        rows.append(row)
    return rows


def capture(spec_path):
    spec_path = Path(spec_path).resolve()
    spec = json.loads(spec_path.read_text(encoding='utf-8-sig'))
    if spec.get('schemaVersion') != 'bailian-trial-v1' or not spec.get('caseId'):
        raise ValueError('需要有效记录版本和案例编号')
    if spec.get('comparisonKind') not in ('none', 'without_skill', 'previous_version'):
        raise ValueError('需要区分无技能、旧版或无对照')
    if spec.get('variant') not in ('baseline', 'candidate'):
        raise ValueError('需要标明基线或候选')
    env = spec.get('environment', {})
    if any(not isinstance(env.get(k), str) or not env[k] for k in ('host', 'hostVersion', 'model')):
        raise ValueError('需要宿主、宿主版本和模型；未知应显式填写 unknown')
    execution = spec.get('execution', {})
    if execution.get('mode') not in ('HOST_UI', 'HOST_API', 'ADAPTER', 'REPLAY', 'SIMULATION', 'STATIC'):
        raise ValueError('执行方式无效')
    if execution.get('status') not in ('COMPLETED', 'FAILED', 'TIMEOUT', 'PENDING'):
        raise ValueError('执行状态无效')
    checks = spec.get('checks', [])
    if not isinstance(checks, list) or any(
        not isinstance(c, dict) or not c.get('criterion')
        or (c.get('passed') is not None and type(c['passed']) is not bool) for c in checks
    ):
        raise ValueError('检查项需明确标准，passed 仅支持 true/false/null')
    files = {key: fingerprint(spec_path.parent, spec.get(key, []))
             for key in ('inputFiles', 'skillFiles', 'evidenceFiles', 'artifacts')}
    gaps = [key + ': unreadable file' for key, rows in files.items()
            if any(r['status'] != 'PRESENT' for r in rows)]
    for key in ('inputFiles', 'evidenceFiles', 'artifacts'):
        if not files[key]:
            gaps.append(key + ': no files declared')
    if not files['skillFiles'] and not (spec['comparisonKind'] == 'without_skill' and spec['variant'] == 'baseline'):
        gaps.append('skillFiles: no target skill declared')
    if not checks or any(c.get('passed') is None for c in checks):
        gaps.append('checks: incomplete or pending')
    if any(v.lower() in ('unknown', '未知', '待确认') for v in env.values() if isinstance(v, str)):
        gaps.append('environment: incomplete; comparison requires review')
    if execution['status'] != 'COMPLETED' or any(c.get('passed') is False for c in checks):
        gaps.append('execution or checks did not pass')
    return {
        'schemaVersion': 'bailian-trial-capture-v1',
        'capturedAt': datetime.now(timezone.utc).isoformat(),
        'specHash': hashlib.sha256(spec_path.read_bytes()).hexdigest(),
        'caseId': spec['caseId'], 'comparisonKind': spec['comparisonKind'],
        'variant': spec['variant'], 'environment': env, 'executionDeclaration': execution,
        'files': files, 'checkDeclarations': checks, 'gaps': gaps,
        'captureStatus': 'HAS_GAPS' if gaps else 'CAPTURED',
        'evidenceScope': 'FILE_FINGERPRINTS_AND_DECLARATIONS',
        'hostExecutionVerified': False, 'releaseAuthorized': False,
        'limitations': spec.get('limitations', []),
        'noticeZh': '仅收集文件指纹与声明；真实调用、加载、检查结果和比较有效性须回读宿主证据，不证明独立评审或质量提升。',
    }


def main():
    parser = argparse.ArgumentParser(description='保存试跑文件指纹；不调用模型或操作宿主')
    parser.add_argument('--spec', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    try:
        result = capture(args.spec)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open('x', encoding='utf-8') as stream:
            json.dump(result, stream, ensure_ascii=False, indent=2)
        print(json.dumps({'report': str(args.output), 'status': result['captureStatus'],
                          'noticeZh': result['noticeZh']}, ensure_ascii=False))
        return 0 if result['captureStatus'] == 'CAPTURED' else 2
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        print(json.dumps({'status': 'ERROR', 'errorType': type(exc).__name__,
                          'noticeZh': '记录配置或新输出路径无效，未覆盖已有回执。'}, ensure_ascii=False))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
