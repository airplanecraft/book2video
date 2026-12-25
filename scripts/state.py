"""RSI 状态机。迁移不签署审批，正式授权由 Muse 登记外部原始回执。"""
import argparse, datetime, hashlib, json, sys, subprocess, uuid, copy
import yaml
if __package__:
    from .ledger import Ledger, digest, identifier, inside, locked, manifest, require
else:
    from ledger import Ledger, digest, identifier, inside, locked, manifest, require
from pathlib import Path

RSI = Path(__file__).resolve().parent.parent
SCHEMA_VERSION = 2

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
INVALIDATION['terms'] = INVALIDATION['content']
INVALIDATION['upstream'] = INVALIDATION['source']
for _key in ('publish','cover','template','voice','render'):
    INVALIDATION[_key] = ('POST_REVIEW' if _key in ('publish','cover') else 'PRE_RENDER_REVIEW',
                          ['pre_render','post_render','publish'], '新修订重新审批')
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
    return kind, identifier(ident)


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
    st = journal(kind, ident, args.state_file).value
    print(json.dumps(st, ensure_ascii=False, indent=2))
    return 0


def inputs(kind, ident):
    course = yaml.safe_load((RSI / 'course.yaml').read_text())
    cid = identifier(course['course_id'])
    if kind == 'course':
        require(ident == cid, '课程不符')
    base = {'course': cid, 'id': ident, 'kind': kind, 'config': digest(course),
            'map': sha256_file(RSI / 'courses' / cid / 'map.json')}
    if kind == 'course':
        return base
    spec, path = _load_spec(ident)
    require(spec and spec['episode']['id'] == ident, '缺少对应脚本')
    repo = (RSI / Path(course['repo_path']).expanduser()).resolve()
    source = spec['episode']['source'].split(' §')[0]
    template = RSI / 'templates'
    files = [p.relative_to(template) for p in (template / 'src').rglob('*')
             if p.is_file() and p.name != 'data.json']
    files += ['package-lock.json', 'package.json', 'remotion.config.ts', 'tsconfig.json']
    base.update(spec=sha256_file(path), source=sha256_file(inside(repo, source)),
                repo=git_head(repo), project=git_head(RSI),
                template=digest(manifest(template, files)),
                upstream=sha256_file(RSI / 'episodes/continuity.md'),
                content=digest({k:v for k,v in spec.items() if k not in ('publish','cover','voice','render')}),
                media=digest([spec.get(k) for k in ('voice','render','cover')]))
    return base


def git_head(root):
    if not (root / '.git').exists():
        return None
    return subprocess.check_output(['git', '-C', root, 'rev-parse', 'HEAD'], text=True).strip()


def journal(kind, ident, override=None):
    path = state_path(kind, identifier(ident), override)
    if override:
        path = inside(RSI, path.resolve().relative_to(RSI))
        require(path.is_relative_to(RSI / '.rsi-tests') and path.suffix == '.json',
                '测试状态限 .rsi-tests 下 JSON 文件')
    else:
        path = inside(RSI, path.relative_to(RSI))
    return Ledger(path)


def guard(st, kind, ident):
    require(st and (st['kind'], st['id']) == (kind, ident), '未初始化或作用域不符')
    if not st['test']:
        require(st['path'] == str(state_path(kind,ident)), '非权威状态来源')
    current = inputs(kind, ident)
    require(st['baseline'] == current, '输入已变更，先 invalidate')
    if kind == 'episode' and not st['test']:
        cid = current['course']
        parent = journal('course', cid).value
        require(parent and parent['state'] == 'PRODUCING' and not parent['test'], '课程未授权或已冻结')
        guard(parent, 'course', cid)
        require(st['generation'] == parent['revision'], '课程代次已失效，请重新预检')
        require(ident in permission(parent, 'map')['episodes'], '集号不在用户授权内')


def binding(st, stage):
    return dict(kind=st['kind'], id=st['id'], revision=st['revision'], stage=stage,
                input_hash=digest(st['baseline']), generation=st['generation'])


def permission(st, stage):
    record = st['approvals'].get(stage)
    require(record and all(record.get(k) == v for k,v in binding(st, stage).items())
            and record.get('source') and record.get('actor') and not record.get('revoked'),
            f'缺少同版 {stage} 审批')
    return record


def register(st, receipt):
    stage = receipt['stage']
    expected = {'map':'DEBATING', 'production':'SPEC_VALID', 'pre_render':'PRE_RENDER_REVIEW'}
    require(expected.get(stage) == st['state'], '审批阶段错误')
    require(all(receipt.get(k) == v for k,v in binding(st, stage).items()), '审批版本不符')
    require(all(str(receipt.get(k) or '').strip() for k in ('actor','source','at','instance_id','executor','backend'))
            and receipt.get('decision') == 'approve', '审批证据不全')
    if stage == 'map':
        require(st['baseline']['map'] and receipt['actor'] == 'user' and receipt['episodes'], '缺用户地图批准')
    elif stage == 'production':
        require(receipt['actor'] == 'user' and receipt['runtime'] == 'Muse', '单集生产须用户批准')
    else:
        require('stills' in st['steps'] and receipt['steps_hash'] == digest(st['steps']), '预审材料不符')
        require(receipt['actor'] == 'reviewer', '须预审回执')
    require(not st['approvals'].get(stage), '已审批，变更先撤销')
    st['approvals'][stage] = receipt


def advance(st, target):
    cur, kind = st['state'], st['kind']
    require(target in TRANSITIONS[kind][cur], f'非法迁移 {cur} → {target}')
    require(target not in ('PUBLISHING','PUBLISHED','RENDERING','RENDERED','QC_PASS',
                           'AWAITING_PUBLISH_APPROVAL'), '禁止手动迁移至受控状态')
    if target in ('DESIGN_APPROVED','PRODUCING'):
        permission(st, 'map')
    if target == 'READY_RENDER':
        permission(st, 'production')
        permission(st, 'pre_render')
    if target == 'PRE_RENDER_REVIEW':
        permission(st, 'production')
    st['prev_state'], st['state'] = cur, target


def change_version(st, change):
    kind, ident = st['kind'], st['id']
    fresh, old = inputs(kind, ident), st['baseline']
    if kind == 'course':
        require(change == 'map' and st['state'] not in ('COMPLETED','RETRO_DONE','CANCELLED'), '课程仅支持 map 失效')
        target = 'DESIGN_DRAFT' if st['state'] in ('PRODUCING','DESIGN_APPROVED') else st['state']
    else:
        target, _, _ = invalidation_for(change, st['state'])
        changed = {k for k in fresh if old.get(k) != fresh[k]}
        if changed & {'map','config','source','repo','project','upstream'}:
            require(change in ('upstream','source','commit'), '须重新预检')
        if 'content' in changed:
            require(change not in ('publish','cover','template','voice','render'), '内容变更不可降级')
        if changed & {'media','template'}:
            require(change != 'publish', '媒体变更不可降级')
        if not st['test']:
            parent = journal('course', fresh['course']).value
            require(parent and parent['state']=='PRODUCING', '请先重审课程地图')
            if parent['revision'] != st['generation']:
                target = 'PRECHECKING'
            st['generation'] = parent['revision']
        # 新修订无权自动沿用旧签字，先重新取得生产许可。
        if target in ('PRE_RENDER_REVIEW','POST_REVIEW'):
            target = 'SPEC_VALID'
        st['hashes'] = compute_hashes(ident)
    st.pop('frozen', None)
    st.pop('review_requests', None)
    st.update(revision=st['revision']+1, prev_state=st['state'], state=target,
              baseline=fresh, approvals={}, steps={})


def mutate(args):
    kind, ident = _ident(args)
    log = journal(kind, ident, args.state_file)
    action = vars(args).copy()
    if args.cmd == 'approve':
        action['receipt'] = json.loads(Path(args.receipt).read_text())
    key = args.event_key or uuid.uuid4().hex
    if key in log.events:
        require(log.events[key]['action'] == action, '事件键冲突')
        return log.events[key]['snapshot']
    if args.cmd == 'init':
        require(args.budget_used >= 0, '预算不可为负')
        require(not log.value and not args.force and args.state == 'PLANNED', '只能首次初始化 PLANNED')
        st = _new_state(kind, ident, args.state, args)
        base = inputs(kind, ident)
        generation = 1
        if kind == 'episode' and not args.state_file:
            parent = journal('course', base['course']).value
            require(parent, '先初始化课程')
            generation = parent['revision']
        st.update(path=str(log.path), run_id=uuid.uuid4().hex, revision=1, generation=generation, baseline=base, steps={}, test=bool(args.state_file))
    else:
        st = copy.deepcopy(log.value)
        require(st and (st['kind'],st['id']) == (kind,ident), '作用域不符')
        if args.cmd == 'invalidate':
            change_version(st, args.change)
        else:
            guard(st, kind, ident)
            if args.cmd == 'approve':
                register(st, action['receipt'])
            else:
                advance(st, args.to)
    st['updated_at'] = now_iso()
    return log.commit(key, action, st)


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
        sp.add_argument('--event-key')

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

    a = sub.add_parser('approve')
    common(a)
    a.add_argument('--receipt', required=True)
    args = ap.parse_args()
    try:
        with locked(RSI, 'rsi-state'):
            if args.cmd in ('show','hash'):
                return cmd_show(args) if args.cmd == 'show' else cmd_hash(args)
            print(json.dumps(mutate(args), ensure_ascii=False, indent=2))
    except (ValueError, OSError, KeyError) as exc:
        ap.error(str(exc))


if __name__ == '__main__':
    sys.exit(main())
