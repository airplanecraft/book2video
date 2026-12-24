#!/usr/bin/env python3
"""RSI 状态机（P0-2）：课程13态 / 单集19态白名单迁移 + hash 绑定 + 审批失效矩阵。

每集状态落 episodes/<id>/state.json（原子写 tmp+rename），迁移追加
episodes/<id>/events.jsonl（只追加，不改写）。episodes.md 应由 state 生成，
本工具不改 episodes.md。

用法:
  python3 state.py init --ep ep02-1 --state PRE_RENDER_REVIEW --inferred --basis "有spec无mp4"
  python3 state.py init --ep ep01-1 --state PUBLISHED --bv BV1UNSbzKELK --published-at 2026-12-24
  python3 state.py init --kind course --id my-course --state DEBATING
  python3 state.py show --ep ep02-1        # 或 show --all
  python3 state.py transition --ep ep02-1 --to READY_RENDER --actor coordinator --reason "渲染前验收通过"
  python3 state.py transition --ep ep02-1 --to PUBLISHED --bv BVxxxx --actor publisher
  python3 state.py invalidate --ep ep02-1 --change narration --actor writer --reason "改了段3旁白"
  python3 state.py hash --ep ep02-1        # 只算当前 hash，不落盘

失效矩阵（invalidate --change）:
  narration|handout|code|demo|content  改内容 → SPEC_DRAFT，清渲染前/后/发布审批
  publish|cover                        改发布文案/封面 → 只清发布审批，回到 AWAITING_PUBLISH_APPROVAL
  template|voice|render                改模板/语音/渲染参数 → READY_RENDER，清渲染后/发布审批
  commit|source                        改仓库 commit/源稿 → PRECHECKING，清全部审批
已 PUBLISHED/RETRO_DONE 的集不允许 invalidate 回退（须新开版本集），直接报错。
发布幂等：已 PUBLISHED 且 BV 相同再 transition PUBLISHED 为 no-op 成功；BV 不同报错。
"""
import argparse, datetime, hashlib, json, os, sys, tempfile
from pathlib import Path

RSI = Path(__file__).resolve().parent.parent
SCHEMA_VERSION = 1

EPISODE_STATES = [
    'PLANNED', 'PRECHECKING', 'SPEC_DRAFT', 'SPEC_VALID', 'PRE_RENDER_REVIEW',
    'REWORK_PRE', 'READY_RENDER', 'RENDERING', 'RENDERED', 'POST_REVIEW',
    'REWORK_POST', 'QC_PASS', 'AWAITING_PUBLISH_APPROVAL', 'PUBLISHING',
    'PUBLISHED', 'RETRO_DONE', 'BLOCKED', 'FAILED', 'CANCELLED',
]  # 19
COURSE_STATES = [
    'PLANNED', 'SCOUTING', 'DESIGN_DRAFT', 'DEBATING', 'DESIGN_APPROVED',
    'PRODUCING', 'CHAPTER_REVIEW', 'PAUSED', 'BLOCKED', 'FAILED',
    'COMPLETED', 'RETRO_DONE', 'CANCELLED',
]  # 13
assert len(EPISODE_STATES) == 19 and len(COURSE_STATES) == 13

_RESUME = ['PLANNED', 'PRECHECKING', 'SPEC_DRAFT', 'SPEC_VALID', 'PRE_RENDER_REVIEW',
           'REWORK_PRE', 'READY_RENDER', 'RENDERED', 'POST_REVIEW', 'REWORK_POST',
           'QC_PASS', 'AWAITING_PUBLISH_APPROVAL']
EPISODE_TRANSITIONS = {
    'PLANNED': ['PRECHECKING', 'BLOCKED', 'CANCELLED'],
    'PRECHECKING': ['SPEC_DRAFT', 'BLOCKED', 'FAILED', 'CANCELLED'],
    'SPEC_DRAFT': ['SPEC_VALID', 'PRECHECKING', 'BLOCKED', 'FAILED', 'CANCELLED'],
    'SPEC_VALID': ['PRE_RENDER_REVIEW', 'SPEC_DRAFT', 'BLOCKED', 'CANCELLED'],
    'PRE_RENDER_REVIEW': ['READY_RENDER', 'REWORK_PRE', 'BLOCKED', 'CANCELLED'],
    'REWORK_PRE': ['SPEC_DRAFT', 'SPEC_VALID', 'PRE_RENDER_REVIEW', 'BLOCKED', 'FAILED', 'CANCELLED'],
    'READY_RENDER': ['RENDERING', 'PRE_RENDER_REVIEW', 'BLOCKED', 'CANCELLED'],
    'RENDERING': ['RENDERED', 'FAILED', 'BLOCKED'],
    'RENDERED': ['POST_REVIEW', 'BLOCKED'],
    'POST_REVIEW': ['QC_PASS', 'REWORK_POST', 'BLOCKED', 'CANCELLED'],
    'REWORK_POST': ['SPEC_DRAFT', 'READY_RENDER', 'RENDERING', 'POST_REVIEW', 'BLOCKED', 'FAILED', 'CANCELLED'],
    'QC_PASS': ['AWAITING_PUBLISH_APPROVAL', 'REWORK_POST', 'BLOCKED'],
    'AWAITING_PUBLISH_APPROVAL': ['PUBLISHING', 'QC_PASS', 'BLOCKED', 'CANCELLED'],
    'PUBLISHING': ['PUBLISHED', 'FAILED', 'BLOCKED'],
    'PUBLISHED': ['RETRO_DONE'],
    'RETRO_DONE': [],
    'BLOCKED': _RESUME + ['FAILED', 'CANCELLED'],
    'FAILED': ['PLANNED', 'PRECHECKING', 'SPEC_DRAFT', 'READY_RENDER',
               'AWAITING_PUBLISH_APPROVAL', 'CANCELLED'],
    'CANCELLED': [],
}
COURSE_TRANSITIONS = {
    'PLANNED': ['SCOUTING', 'BLOCKED', 'CANCELLED'],
    'SCOUTING': ['DESIGN_DRAFT', 'BLOCKED', 'FAILED', 'CANCELLED'],
    'DESIGN_DRAFT': ['DEBATING', 'BLOCKED', 'FAILED', 'CANCELLED'],
    'DEBATING': ['DESIGN_APPROVED', 'DESIGN_DRAFT', 'BLOCKED', 'FAILED', 'CANCELLED'],
    'DESIGN_APPROVED': ['PRODUCING', 'DEBATING', 'BLOCKED', 'CANCELLED'],
    'PRODUCING': ['CHAPTER_REVIEW', 'PAUSED', 'BLOCKED', 'FAILED', 'CANCELLED'],
    'CHAPTER_REVIEW': ['PRODUCING', 'COMPLETED', 'PAUSED', 'BLOCKED', 'CANCELLED'],
    'PAUSED': ['PRODUCING', 'CHAPTER_REVIEW', 'BLOCKED', 'CANCELLED'],
    'BLOCKED': ['SCOUTING', 'DESIGN_DRAFT', 'DEBATING', 'PRODUCING', 'CHAPTER_REVIEW',
                'FAILED', 'CANCELLED'],
    'FAILED': ['PLANNED', 'SCOUTING', 'DESIGN_DRAFT', 'CANCELLED'],
    'COMPLETED': ['RETRO_DONE'],
    'RETRO_DONE': [],
    'CANCELLED': [],
}
TRANSITIONS = {'episode': EPISODE_TRANSITIONS, 'course': COURSE_TRANSITIONS}
STATES = {'episode': EPISODE_STATES, 'course': COURSE_STATES}

# 变更类型 -> (目标状态或 None=不回退只清审批, 清除的审批, 说明)
INVALIDATION = {
    'narration': ('SPEC_DRAFT', ['pre_render', 'post_render', 'publish'], '改旁白：渲染前审批失效，须重新 validate+渲染前验收'),
    'handout': ('SPEC_DRAFT', ['pre_render', 'post_render', 'publish'], '改讲义：渲染前审批失效'),
    'code': ('SPEC_DRAFT', ['pre_render', 'post_render', 'publish'], '改演示代码/expected：渲染前审批失效'),
    'demo': ('SPEC_DRAFT', ['pre_render', 'post_render', 'publish'], '改演示：渲染前审批失效'),
    'content': ('SPEC_DRAFT', ['pre_render', 'post_render', 'publish'], '改内容：渲染前审批失效'),
    'publish': ('AWAITING_PUBLISH_APPROVAL', ['publish'], '改发布文案：只发布审批失效，须用户重新确认文案'),
    'cover': ('AWAITING_PUBLISH_APPROVAL', ['publish'], '改封面：只发布审批失效'),
    'template': ('READY_RENDER', ['post_render', 'publish'], '改模板：内容审批保留，须重渲染+渲染后验收'),
    'voice': ('READY_RENDER', ['post_render', 'publish'], '改语音：内容审批保留，须重渲染+渲染后验收'),
    'render': ('READY_RENDER', ['post_render', 'publish'], '改渲染参数：须重渲染+渲染后验收'),
    'commit': ('PRECHECKING', ['pre_render', 'post_render', 'publish'], '改仓库 commit：全部审批失效，须重新预检'),
    'source': ('PRECHECKING', ['pre_render', 'post_render', 'publish'], '改源稿：全部审批失效，须重新预检'),
}
# 失效回退只在已越过目标阶段时生效；未越过则保持当前状态（仍清审批）。
_STAGE_ORDER = {s: i for i, s in enumerate(EPISODE_STATES[:16])}


def now_iso():
    return datetime.datetime.now().astimezone().isoformat(timespec='seconds')


def state_path(kind, ident, override=None):
    if override:
        return Path(override)
    if kind == 'course':
        return RSI / 'courses' / ident / 'state.json'
    return RSI / 'episodes' / ident / 'state.json'


def events_path(kind, ident, override=None):
    p = state_path(kind, ident, override)
    return p.parent / 'events.jsonl'


def atomic_write_json(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + '.', suffix='.tmp')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(obj, f, ensure_ascii=False, indent=2)
            f.write('\n')
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)  # 同目录 rename，原子
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def append_event(kind, ident, event, override=None):
    p = events_path(kind, ident, override)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, 'a', encoding='utf-8') as f:
        f.write(json.dumps(event, ensure_ascii=False) + '\n')
        f.flush()
        os.fsync(f.fileno())
    return p


def load_state(kind, ident, override=None):
    p = state_path(kind, ident, override)
    if not p.exists():
        raise SystemExit(f'❌ 无 state.json: {p}（先 init）')
    return json.loads(p.read_text(encoding='utf-8')), p


# ---------- hash 绑定 ----------
def sha256_bytes(b):
    return 'sha256:' + hashlib.sha256(b).hexdigest()


def sha256_file(path):
    if not path or not Path(path).exists():
        return None
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return 'sha256:' + h.hexdigest()


def _load_spec(ep):
    p = RSI / 'specs' / f'{ep}.yaml'
    if not p.exists():
        return None, p
    try:
        import yaml  # rsi.py 同款依赖
        return yaml.safe_load(p.read_text(encoding='utf-8')), p
    except Exception:
        return None, p


def spec_hash(ep):
    """spec 文件全文 hash。"""
    return sha256_file(RSI / 'specs' / f'{ep}.yaml')


def content_hash(ep):
    """内容 hash：segments 的 narration+handout+scene（不含 publish/voice/render）。
    改旁白/讲义/画面即变；改发布文案不变。无 yaml 时退化为 spec 全文 hash。"""
    spec, _ = _load_spec(ep)
    if not isinstance(spec, dict) or 'segments' not in spec:
        return spec_hash(ep)
    parts = []
    for seg in spec.get('segments') or []:
        if isinstance(seg, dict):
            parts.append({k: seg.get(k) for k in ('num', 'title', 'narration', 'handout', 'scene')})
    canon = json.dumps({'episode': (spec.get('episode') or {}).get('id'),
                        'segments': parts}, ensure_ascii=False, sort_keys=True)
    return sha256_bytes(canon.encode('utf-8'))


def publish_hash(ep):
    """发布 hash：spec publish 段（标题/简介/标签/置顶）规范化 hash。"""
    spec, _ = _load_spec(ep)
    if not isinstance(spec, dict) or 'publish' not in spec:
        return None
    canon = json.dumps(spec.get('publish'), ensure_ascii=False, sort_keys=True)
    return sha256_bytes(canon.encode('utf-8'))


def render_hash(ep):
    """渲染产物 hash：episodes/<ep>/<ep>.mp4 字节 hash；无 mp4 为 None。"""
    return sha256_file(RSI / 'episodes' / ep / f'{ep}.mp4')


def compute_hashes(ep):
    return {'spec': spec_hash(ep), 'content': content_hash(ep),
            'publish': publish_hash(ep), 'render': render_hash(ep)}


# ---------- 失效矩阵 ----------
def invalidation_for(change, current_state):
    """返回 (目标状态, 清除审批列表, 说明)。纯函数，可单测。"""
    if change not in INVALIDATION:
        raise SystemExit(f'❌ 未知变更类型 {change}，可选: {", ".join(INVALIDATION)}')
    if current_state in ('PUBLISHED', 'RETRO_DONE', 'CANCELLED'):
        raise SystemExit(f'❌ {current_state} 不允许 invalidate 回退（{change}）：已发布内容改动须新开版本集')
    target, cleared, note = INVALIDATION[change]
    # 尚未越过目标阶段：不回退（也不前进），只清审批
    if current_state in _STAGE_ORDER and _STAGE_ORDER[current_state] < _STAGE_ORDER[target]:
        target = current_state
    return target, list(cleared), note


def _new_state(kind, ident, state, args):
    st = {
        'schema_version': SCHEMA_VERSION, 'kind': kind, 'id': ident,
        'state': state, 'prev_state': None,
        'created_at': now_iso(), 'updated_at': now_iso(),
        'hashes': compute_hashes(ident) if kind == 'episode' else
                  {'spec': None, 'content': None, 'publish': None, 'render': None},
        'approvals': {'pre_render': None, 'post_render': None, 'publish': None},
        'publish': {'bv': getattr(args, 'bv', None),
                    'published_at': getattr(args, 'published_at', None),
                    'idempotency_key': None},
        'budget': {'risk': getattr(args, 'risk', None) or 'routine',
                   'limit_tokens': 400000 if getattr(args, 'risk', None) == 'high' else 200000,
                   'used_tokens': getattr(args, 'budget_used', None) or 0},
        'inference': {'inferred': bool(getattr(args, 'inferred', False)),
                      'basis': getattr(args, 'basis', None)},
    }
    if st['publish']['bv']:
        st['publish']['idempotency_key'] = f"{ident}:{st['publish']['bv']}"
    return st


def _ident(args):
    kind = getattr(args, 'kind', 'episode') or 'episode'
    ident = args.ep if kind == 'episode' else args.id
    if not ident:
        raise SystemExit('❌ episode 须 --ep，course 须 --id')
    return kind, ident


def cmd_init(args):
    kind, ident = _ident(args)
    if args.state not in STATES[kind]:
        raise SystemExit(f'❌ 非法{kind}状态 {args.state}，可选: {", ".join(STATES[kind])}')
    if args.state == 'PUBLISHED' and not args.bv:
        raise SystemExit('❌ init 到 PUBLISHED 必须 --bv')
    p = state_path(kind, ident, args.state_file)
    if p.exists() and not args.force:
        raise SystemExit(f'❌ state.json 已存在: {p}（覆盖须 --force）')
    st = _new_state(kind, ident, args.state, args)
    atomic_write_json(p, st)
    append_event(kind, ident, {'ts': now_iso(), 'event': 'init', 'kind': kind, 'id': ident,
                               'from': None, 'to': args.state, 'actor': args.actor,
                               'reason': args.reason or args.basis,
                               'inferred': st['inference']['inferred'],
                               'hashes': st['hashes'], 'bv': st['publish']['bv']},
                 args.state_file)
    print(f'✅ init {kind} {ident} = {args.state}'
          f'{"（推断）" if st["inference"]["inferred"] else ""} → {p}')
    print(json.dumps(st, ensure_ascii=False, indent=2))
    return 0


def cmd_show(args):
    if args.all:
        rows = []
        for p in sorted((RSI / 'episodes').glob('*/state.json')):
            st = json.loads(p.read_text(encoding='utf-8'))
            rows.append((st['id'], st['state'], st['publish'].get('bv') or '-',
                         '推断' if st['inference'].get('inferred') else ''))
        for r in rows:
            print(f'{r[0]:10} {r[1]:28} {r[2]:14} {r[3]}')
        print(f'共 {len(rows)} 集')
        return 0
    kind, ident = _ident(args)
    st, _ = load_state(kind, ident, args.state_file)
    print(json.dumps(st, ensure_ascii=False, indent=2))
    return 0


def cmd_transition(args):
    kind, ident = _ident(args)
    st, p = load_state(kind, ident, args.state_file)
    cur = st['state']
    if args.to not in STATES[kind]:
        raise SystemExit(f'❌ 非法{kind}状态 {args.to}，可选: {", ".join(STATES[kind])}')
    # 发布幂等：同 BV 重复 PUBLISHED = no-op
    if kind == 'episode' and cur == 'PUBLISHED' and args.to == 'PUBLISHED':
        if args.bv and st['publish'].get('bv') and args.bv != st['publish']['bv']:
            raise SystemExit(f"❌ {ident} 已发布 {st['publish']['bv']}，拒绝改 BV 为 {args.bv}（防重复投稿）")
        print(f'✅ {ident} 已 PUBLISHED（{st["publish"].get("bv")}），幂等 no-op')
        return 0
    allowed = TRANSITIONS[kind].get(cur, [])
    if args.to not in allowed:
        raise SystemExit(f'❌ 非法迁移 {ident}: {cur} → {args.to}；{cur} 只允许 → '
                         f'{", ".join(allowed) or "（终态，无出边）"}')
    if args.to == 'PUBLISHED':
        bv = args.bv or st['publish'].get('bv')
        if not bv:
            raise SystemExit('❌ 迁移到 PUBLISHED 必须 --bv')
        st['publish']['bv'] = bv
        st['publish']['published_at'] = args.published_at or st['publish'].get('published_at') or now_iso()
        st['publish']['idempotency_key'] = f'{ident}:{bv}'
    if kind == 'episode':
        st['hashes'] = compute_hashes(ident)  # 迁移时绑定当前产物 hash
    # 审批落点：进 READY_RENDER 记 pre_render，进 QC_PASS 记 post_render，进 PUBLISHING 记 publish
    appr = {'READY_RENDER': 'pre_render', 'QC_PASS': 'post_render',
            'PUBLISHING': 'publish'}.get(args.to)
    if appr:
        st['approvals'][appr] = {'at': now_iso(), 'by': args.actor,
                                 'hashes': dict(st['hashes'])}
    st['prev_state'], st['state'], st['updated_at'] = cur, args.to, now_iso()
    st['inference'] = {'inferred': False, 'basis': None}  # 真实迁移后不再是推断
    atomic_write_json(p, st)
    append_event(kind, ident, {'ts': now_iso(), 'event': 'transition', 'kind': kind,
                               'id': ident, 'from': cur, 'to': args.to,
                               'actor': args.actor, 'reason': args.reason,
                               'hashes': st['hashes'], 'bv': st['publish'].get('bv')},
                 args.state_file)
    print(f'✅ {ident}: {cur} → {args.to}')
    return 0


def cmd_invalidate(args):
    kind, ident = _ident(args)
    if kind != 'episode':
        raise SystemExit('❌ invalidate 只适用于单集')
    st, p = load_state(kind, ident, args.state_file)
    cur = st['state']
    target, cleared, note = invalidation_for(args.change, cur)
    for k in cleared:
        st['approvals'][k] = None
    st['hashes'] = compute_hashes(ident)
    if args.change in ('narration', 'handout', 'code', 'demo', 'content', 'template', 'voice', 'render'):
        st['hashes']['render'] = None  # 旧成片与新内容/模板不再绑定
    st['prev_state'], st['state'], st['updated_at'] = cur, target, now_iso()
    atomic_write_json(p, st)
    append_event(kind, ident, {'ts': now_iso(), 'event': 'invalidate', 'kind': kind,
                               'id': ident, 'from': cur, 'to': target,
                               'change': args.change, 'cleared_approvals': cleared,
                               'actor': args.actor, 'reason': args.reason or note,
                               'hashes': st['hashes']}, args.state_file)
    print(f'✅ {ident}: 改 {args.change} → {cur} → {target}；清审批 {cleared}；{note}')
    return 0


def cmd_hash(args):
    kind, ident = _ident(args)
    if kind != 'episode':
        raise SystemExit('❌ hash 只适用于单集')
    print(json.dumps(compute_hashes(ident), ensure_ascii=False, indent=2))
    return 0


def main():
    ap = argparse.ArgumentParser(description='RSI 状态机（课程13态/单集19态）')
    sub = ap.add_subparsers(dest='cmd', required=True)

    def common(sp):
        sp.add_argument('--kind', choices=['episode', 'course'], default='episode')
        sp.add_argument('--ep', help='集号，如 ep02-1')
        sp.add_argument('--id', help='课程 id（--kind course 时）')
        sp.add_argument('--state-file', help='state.json 路径覆盖（测试用）')
        sp.add_argument('--actor', default='coordinator')
        sp.add_argument('--reason')

    i = sub.add_parser('init'); common(i)
    i.add_argument('--state', required=True)
    i.add_argument('--bv'); i.add_argument('--published-at')
    i.add_argument('--risk', choices=['routine', 'high'], default='routine')
    i.add_argument('--budget-used', type=int, default=0)
    i.add_argument('--inferred', action='store_true', help='状态由产物推断，如实标注')
    i.add_argument('--basis', help='推断依据')
    i.add_argument('--force', action='store_true')

    s = sub.add_parser('show'); common(s); s.add_argument('--all', action='store_true')

    t = sub.add_parser('transition'); common(t)
    t.add_argument('--to', required=True); t.add_argument('--bv'); t.add_argument('--published-at')

    v = sub.add_parser('invalidate'); common(v)
    v.add_argument('--change', required=True,
                   help='narration|handout|code|demo|content|publish|cover|template|voice|render|commit|source')

    h = sub.add_parser('hash'); common(h)

    args = ap.parse_args()
    return {'init': cmd_init, 'show': cmd_show, 'transition': cmd_transition,
            'invalidate': cmd_invalidate, 'hash': cmd_hash}[args.cmd](args)


if __name__ == '__main__':
    sys.exit(main())
