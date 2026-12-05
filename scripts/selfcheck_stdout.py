#!/usr/bin/env python3
"""脚本 stdout 体检器 —— 检查工作脚本是否会把大块数据灌进上下文。
用法: python3 scripts/selfcheck_stdout.py [--json]
输出: 每个可疑点的 文件:行号 + 模式 + 风险等级
"""
import re, sys, os, glob

WS = '/vol2/YDL/.openclaw/workspace'

# 已知的机器接口（输出 JSON 供程序解析，不能改成摘要）
MACHINE_INTERFACES = {
    'scripts/ths_quote.py',     # ths_client.py 通过 SSH 调用
    'scripts/a2a_send.py',      # 协议层，需要原始响应
}

PATTERNS = [
    (r'print\(json\.dumps\([^)]*\[:\d+\]', 'HIGH', 'JSON 截断打印，大块数据进上下文'),
    (r'print\(json\.dumps\([^)]*indent\s*=\s*[12]', 'MED', 'JSON 多行美化打印（可能很大）'),
    (r'print\(json\.dumps\([^)]*\)\s*$', 'LOW', 'JSON 单行打印（大小取决于内容）'),
    (r'pprint\(', 'MED', 'pprint 打印'),
    (r'print\(d\)|print\(result\)|print\(data\)', 'HIGH', '直接 print 整个 dict'),
    (r'\.dump\(.*sys\.stdout', 'MED', 'dump 到 stdout'),
]


def is_gated_json(lines, idx):
    """判断这行 print(json.dumps(...indent=...)) 是否被 --json / want_json 开关包裹。"""
    for back in range(idx - 1, max(-1, idx - 12), -1):
        s = lines[back]
        if re.search(r'want_json|--json|\'json\' in|elif .*json|if .*json|if args\.(raw|verbose|debug|full)', s):
            return True
        # 一旦回退到函数定义或 main 保护，停止
        if re.match(r'^(def |class |if __name__)', s):
            return False
    return False


def main():
    want_json = '--json' in sys.argv
    rows = []
    for f in sorted(glob.glob(f'{WS}/scripts/*.py')):
        rel = os.path.relpath(f, WS)
        try:
            lines = open(f, encoding='utf-8', errors='replace').read().splitlines()
        except Exception:
            continue
        for i, line in enumerate(lines, 1):
            s = line.strip()
            if s.startswith('#'):
                continue
            for pat, lvl, desc in PATTERNS:
                if re.search(pat, s):
                    if lvl == 'MED' and 'indent' in s and is_gated_json(lines, i - 1):
                        break
                    rows.append({'file': rel, 'line': i, 'level': lvl,
                                 'desc': desc, 'code': s[:110],
                                 'machine_interface': rel in MACHINE_INTERFACES})
                    break

    if want_json:
        import json as _j
        print(_j.dumps({'findings': rows, 'total': len(rows)}, ensure_ascii=False, indent=1))
        return 0

    hi = [r for r in rows if r['level'] == 'HIGH' and not r['machine_interface']]
    med = [r for r in rows if r['level'] == 'MED' and not r['machine_interface']]
    skip = [r for r in rows if r['machine_interface']]
    print(f'[SCAN] {len(rows)} 处命中  HIGH={len(hi)} MED={len(med)} 机器接口豁免={len(skip)}')
    for r in hi:
        print(f'  [HIGH] {r["file"]}:{r["line"]}  {r["desc"]}')
        print(f'         {r["code"]}')
    for r in med[:12]:
        print(f'  [MED ] {r["file"]}:{r["line"]}  {r["desc"]}')
    if len(med) > 12:
        print(f'  [MED ] ... 另有 {len(med)-12} 处')
    if skip:
        print(f'[EXEMPT] 机器接口不改：' + ', '.join(sorted({r["file"] for r in skip})))
    print('[TIP] 需要明细加 --json')
    return 0


if __name__ == '__main__':
    sys.exit(main())
