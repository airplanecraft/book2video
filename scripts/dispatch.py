"""Muse 派发准备、预算预占和回执登记。生成材料不启动会话。"""
import argparse, shutil, copy, hashlib, json, re, sys, tempfile
import yaml
if __package__:
    from . import state, acceptance
    from .ledger import Ledger, digest, identifier, inside, locked, manifest, require
else:
    import state, acceptance
    from ledger import Ledger, digest, identifier, inside, locked, manifest, require
from pathlib import Path

RSI = Path(__file__).resolve().parent.parent

# 角色白名单：(角色文件, 输入路径模板列表, 输出说明, 约束)
# 路径模板占位: {ep}=集号 {source}=源稿(派活时传) {prev}=上一集spec
WHITELIST = {
    'accept-student': ('roles/accept-student.md',
        ['episodes/{ep}/{ep}.srt', 'episodes/{ep}/{ep}-同步讲义.md', '仓库: https://github.com/airplanecraft/education-edualc.git（本章目录见讲义头部）'],
        '追加写入 episodes/{ep}/acceptance.md 学生段', '隔离真跟做；只出报告不改稿；每条判定是/否+证据（段号/时间戳）'),
    'accept-lecturer': ('roles/accept-lecturer.md',
        ['specs/{ep}.yaml', '{source}', 'episodes/continuity.md', 'lessons.md'],
        '追加写入 episodes/{ep}/acceptance.md 讲师段', '只出报告不改稿；每条判定是/否+证据（段号/文件行）'),
    'accept-tech': ('roles/accept-tech.md',
        ['specs/{ep}.yaml', '{source}', '仓库 start/end（路径见 spec repo.chapter_dir）', 'episodes/{ep}/{ep}-同步讲义.md', 'episodes/continuity.md'],
        '追加写入 episodes/{ep}/acceptance.md 技术段', '只出报告不改稿；仓库代码只经 run-sandboxed 隔离运行；每条判定是/否+证据'),
    'accept-video': ('roles/accept-video.md',
        ['episodes/{ep}/{ep}.mp4', 'episodes/{ep}/frames/', 'episodes/{ep}/{ep}.srt', 'specs/{ep}.yaml 的 publish 段', 'episodes/{ep}/qc-report.md'],
        '追加写入 episodes/{ep}/acceptance.md 视频段', '只出报告不改稿；抽帧必须真看图；每条判定是/否+证据（帧/时间戳）'),
    'writer': ('roles/writer.md',
        ['{source}', 'lessons.md', 'SPEC.md', '代码验证预检报告（路径由协调者另行登记）', 'episodes/continuity.md'],
        '写 specs/{ep}.yaml 并 validate 通过', '不自评；代码取仓库原文；continuity 四字段照台账填'),
    'code-verifier': ('roles/code-verifier.md',
        ['{source}', '仓库 start/end', 'lessons.md'],
        '写预检报告（diff/真跑输出/跟做坑/独立 verify 预期）', '不写旁白；不先看编剧 expected_output；代码只隔离运行'),
    'course-architect': ('roles/course-architect.md',
        ['scout-report.md', '仓库全貌（只读）', 'lessons.md', '课程目录-全书分类.md'],
        '写 course-design.md 课程地图 + continuity.md 衔接台账', '不写旁白/spec'),
    'course-critic': ('roles/course-critic.md',
        ['course-design.md（课程地图）', 'continuity.md'],
        '异议报告原文追加 course-design.md', '不改地图；首轮不看另两方意见；异议须指具体集号/概念/断点+证据'),
    'repo-scout': ('roles/repo-scout.md',
        ['课程仓库（只读）'],
        '写 scout-report.md', '不写课程设计/旁白；代码只隔离运行'),
    'publisher': ('roles/publisher.md',
        ['episodes/{ep}/{ep}.mp4', 'specs/{ep}.yaml 的 publish 段', '用户确认文案的记录'],
        '投稿并回写 BV/置顶状态到 episodes.md', '未经用户确认文案不投稿；不改文案；不重复投稿/置顶'),
    'retro': ('roles/retro.md',
        ['episodes/{ep}/acceptance.md', 'episodes/{ep}/qc-report.md', 'lessons.md'],
        'lessons 增补（标状态去重）+ qc/validate 新规则与回归证据', '不改已发布内容；lessons 不重复编号'),
}
WHITELIST['tech-critic'] = WHITELIST['accept-tech']
WHITELIST['beginner-critic'] = WHITELIST['accept-student']
WHITELIST['final-acceptor'] = ('final-acceptor', [], '独立回执', '仅冻结包')
ACCEPT_ROLES = ['accept-student', 'accept-lecturer', 'accept-tech', 'accept-video']

# 预算熔断（P0-3）
EPISODE_BUDGET = {'routine': (200_000, 4), 'high': (400_000, 8)}  # risk -> (token上限, agent上限)
DEBATE_ROLES = {'course-critic', 'course-architect'}
DEBATE_TOTAL = {'course': 1_200_000, 'chapter': 350_000}
DEBATE_SHARES = [0.45, 0.25, 0.15, 0.10, 0.05]  # 第1-5轮递减


def parse_tokens(v):
    """'150000' / '150k' / '1.2M' -> int。"""
    if v is None:
        return 0
    s = str(v).strip().lower().replace(',', '').replace('_', '')
    mult = 1
    if s.endswith('k'):
        mult, s = 1_000, s[:-1]
    elif s.endswith('m'):
        mult, s = 1_000_000, s[:-1]
    return int(float(s) * mult)


def budget_for(args):
    """返回 (limit, round_cap, used, remaining, agent_cap)；超限 raise SystemExit。"""
    used = parse_tokens(args.budget_used)
    estimate = parse_tokens(args.budget_estimate)
    if args.role in DEBATE_ROLES:
        scope = args.debate_scope or 'course'
        limit = DEBATE_TOTAL[scope]
        if not 1 <= args.round <= len(DEBATE_SHARES):
            raise SystemExit(f'❌ 预算熔断: 论证最多 {len(DEBATE_SHARES)} 轮，'
                             f'第 {args.round} 轮拒绝生成 brief（{args.role}）')
        round_cap = int(limit * DEBATE_SHARES[args.round - 1])
        agent_cap = None
        # 本轮可用 = 本轮份额，且累计不得超总盘；used 为此前各轮累计
        prior_cap = int(limit * sum(DEBATE_SHARES[:args.round - 1]))
        if used > prior_cap + round_cap or used >= limit:
            raise SystemExit(f'❌ 预算熔断: {scope} 论证已用 {used} token，'
                             f'第 {args.round} 轮累计上限 {prior_cap + round_cap}'
                             f'（总盘 {limit}，本轮份额 {round_cap}），拒绝生成 brief')
        if estimate and (used + estimate > prior_cap + round_cap or estimate > round_cap):
            raise SystemExit(f'❌ 预算熔断: 已用 {used} + 预估 {estimate} 超第 {args.round} 轮'
                             f'份额 {round_cap}（{scope} 总盘 {limit}），拒绝生成 brief')
        return limit, round_cap, used, limit - used, agent_cap
    limit, agent_cap = EPISODE_BUDGET[args.risk]
    if used >= limit:
        raise SystemExit(f'❌ 预算熔断: {args.ep} {args.risk} 已用 {used} token ≥ 上限 {limit}，'
                         f'拒绝生成 brief（升级 --risk high 或停线复盘）')
    if estimate and used + estimate > limit:
        raise SystemExit(f'❌ 预算熔断: {args.ep} 已用 {used} + 预估 {estimate} > {args.risk} '
                         f'上限 {limit}，拒绝生成 brief')
    # agent 数熔断：dispatch-log 已有派发条数（论证角色不计入单集）
    log = ep_dir(args.ep) / 'dispatch-log.md'
    dispatched = 0
    if log.exists():
        dispatched = 0
        for ln in log.read_text(encoding='utf-8').splitlines():
            if ln.startswith('| 20'):
                cols = [c.strip() for c in ln.strip('|').split('|')]
                if len(cols) > 1 and cols[1] not in DEBATE_ROLES:
                    dispatched += 1
    if dispatched >= agent_cap:
        raise SystemExit(f'❌ 预算熔断: {args.ep} {args.risk} 已派发 {dispatched} agent ≥ '
                         f'上限 {agent_cap}，拒绝生成 brief（升级 --risk high 或停线复盘）')
    return limit, limit - used, used, limit - used, agent_cap


def ep_dir(ep):
    return RSI / 'episodes' / ep


def student_handout(spec):
    """按字段重建，排除预期输出、代码引用、解答和完整脚本。"""
    lines = [spec['episode']['title'], *spec['episode']['goals']]
    for seg in spec['segments']:
        lines.extend([seg['title'], seg['handout'], *(seg.get('terminal') or {}).get('commands', [])])
    exercise = spec.get('exercise') or {}
    lines.append(exercise.get('question',''))
    text = '\n\n'.join(lines)
    answer = exercise.get('answer')
    require(not (answer and answer in text) and not re.search(r'/end\b|答案\s*[:：]|预期输出', text),
            '学员材料疑似泄题，停止派发')
    return text


def reserve(log, request, risk, used=0):
    key = identifier(request['request_id'])
    records = copy.deepcopy((log.value or {}).get('requests', {}))
    if key in records:
        require(records[key]['request'] == request, 'request_id 不可覆盖')
        return records[key]
    cap, count = EPISODE_BUDGET[risk]
    estimate = request['estimate']
    require(type(estimate) is int and estimate > 0 and used >= 0, '须预占正整数额度')
    require(len(records) < count, '派发次数超限')
    for record in records.values():
        result = record.get('result')
        if result is not None:
            require(result['tokens'] is not None, '实际用量缺测，保留预占并暂停派发')
            require(result['tokens'] <= record['request']['estimate'], '实际超预占，暂停核账')
            used += result['tokens']
        else:
            used += record['request']['estimate']
        require(record['request']['instance_id'] != request['instance_id'], '须使用全新实例')
    require(used + estimate <= cap, '预算超限')
    records[key] = dict(request=request, reserved=estimate, at=state.now_iso(),
                        forecast_remaining=cap-used-estimate)
    log.commit('reserve:'+key, 'reserve', dict(requests=records))
    return records[key]


def settle(log, receipt):
    records = copy.deepcopy(log.value['requests'])
    key = identifier(receipt['request_id'])
    entry = records[key]
    request = entry['request']
    for field in ('candidate_hash','material_hash','instance_id','role'):
        require(request[field] == receipt[field], '回执不匹配 '+field)
    require(all(receipt.get(k) for k in ('executor','backend','session_id','output_hash','log_path')),
            '缺少实际执行信息')
    tokens = receipt['tokens']
    require(tokens is None or type(tokens) is int and tokens >= 0, '无效用量')
    require(type(receipt.get('exit_code')) is int, '缺少退出码')
    if entry.get('result'):
        if entry['result'] == receipt:
            return entry
        require(entry['result']['tokens'] is None and tokens is not None and
                dict(receipt, tokens=None) == entry['result'], '禁止覆盖回执')
    entry.update(result=receipt, reserved=request['estimate'] if tokens is None else 0)
    log.commit(('missing:' if tokens is None else 'settled:')+key, 'settle', dict(requests=records))
    return entry


def request_dir(st, key):
    return inside(RSI, f'runs/{st["baseline"]["course"]}/{st["id"]}/{st["revision"]}/{st["run_id"]}/requests/{identifier(key)}')


def dispatch(args):
    ep = identifier(args.ep)
    st = state.journal('episode', ep).value
    log = Ledger(inside(RSI, f'episodes/{ep}/requests.json'))
    if args.cmd == 'settle':
        result = json.loads(Path(args.receipt).read_text())
        req = log.value['requests'][identifier(result['request_id'])]['request']
        require(req['revision'] == st['revision'], '历史修订须单独核账')
        root = request_dir(st,req['request_id'])
        require(set(p.name for p in root.iterdir()) == set(req['files']) and
                digest(manifest(root,req['files'])) == req['material_hash'], '回签材料漂移')
        return settle(log, result)
    if args.cmd == 'query':
        require(log.value, '无请求记录')
        return log.value['requests'][identifier(args.request_id)]
    state.guard(st, 'episode', ep)
    require(not st['test'], '测试状态不得派发')
    role = args.role
    require(role in WHITELIST and role != 'publisher', '无权派发该角色')
    spec, path = state._load_spec(ep)
    if args.source:
        course = yaml.safe_load((RSI/'course.yaml').read_text())
        root = (RSI / Path(course['repo_path']).expanduser()).resolve()
        source = inside(root, args.source)
        require(args.source == spec['episode']['source'].split(' §')[0] and source.is_file(), '源稿不在清单')
    if role in DEBATE_ROLES:
        limit, cap, used, remaining, _ = budget_for(args)
        return dict(status='预算试算，未派发',limit=limit,round_cap=cap,used=used,remaining=remaining)
    require(parse_tokens(args.budget_used) == 0, '单集已用额度从权威事件读取')
    require(args.risk == st['budget']['risk'], '风险级别与权威状态不一致')
    require(args.round > 0, '轮次无效')
    key = identifier(args.request_id)
    instance = identifier(args.instance_id)
    require(args.stage in ('P1','P2','P3','P4','P5','P6'), '阶段无效')
    candidate = digest([state.binding(st, args.stage), st['steps']])
    attachments = {}
    if args.stage in ('P5','P6'):
        require((args.stage=='P6') == (role=='final-acceptor'), '终审阶段与角色不匹配')
        package = acceptance.frozen_root(st)
        candidate = st['frozen']['candidate_hash']
        if role == 'final-acceptor':
            acceptance.reviews(st, (log.value or {}).get('requests',{}))
            attachments = {name:package/name for name in st['frozen']['files']}
        elif role in ('beginner-critic','tech-critic'):
            attachments = {name:package/name for name in (ep+'.srt',ep+'.mp4','cover.png')}
        else:
            raise ValueError('冻结包角色不符')
    if role in ('beginner-critic','accept-student'):
        files = {'student.md':student_handout(spec),
                 'narration.txt':'\n'.join(s['narration'] for s in spec['segments'])}
        answer = (spec.get('exercise') or {}).get('answer')
        require(not answer or answer not in files['narration.txt'], '口播含答案')
    elif role == 'final-acceptor':
        require(args.stage == 'P6' and 'frozen' in st, '无冻结包')
        candidate = st['frozen']['candidate_hash']
        files = {'manifest.json':json.dumps(st['frozen'], ensure_ascii=False)}
    else:
        _, inputs, _, _ = WHITELIST[role]
        files = {}
        for item in inputs:
            if item == '{source}':
                require(args.source, '缺少锁定源稿')
                files['source.md'] = source.read_text()
            elif item.startswith('specs/'):
                files['spec.yaml'] = path.read_text()
            elif item in ('lessons.md','SPEC.md','episodes/continuity.md'):
                files[Path(item).name] = inside(RSI, item).read_text()
        require(files, '角色材料尚未就绪')
    material = {name:[len(text.encode()),hashlib.sha256(text.encode()).hexdigest()]
                for name,text in files.items()}
    if attachments:
        material.update(manifest(package,attachments))
    request = dict(request_id=key, role=role, instance_id=instance, stage=args.stage,
                   round=args.round, candidate_hash=candidate, material_hash=digest(material),
                   estimate=parse_tokens(args.budget_estimate), files=material, revision=st['revision'])
    entry = reserve(log, request, args.risk, st['budget']['used_tokens'])
    dest = request_dir(st,key)
    if not dest.exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
            bundle = Path(tmp)/'bundle'
            bundle.mkdir()
            for name, text in files.items():
                (bundle/name).write_text(text)
            for name, source_path in attachments.items():
                shutil.copyfile(source_path,bundle/name)
            bundle.rename(dest)
    require({p.name for p in dest.iterdir()} == set(material) and manifest(dest, material) == material,
            '派发包发生变化')
    return dict(entry, path=str(dest), status='prepared', isolation='待 Muse 验证，禁止直接启动')


def cmd_check(args):
    """acceptance.md 存在时 dispatch-log 须有四角度记录；旧集（无 acceptance 且已发布）豁免。"""
    d = ep_dir(args.ep)
    acc, log = d / 'acceptance.md', d / 'dispatch-log.md'
    if not acc.exists():
        print(f'{args.ep}: 无 acceptance.md（未验收或旧集豁免），跳过派发齐全性检查')
        return 0
    txt = log.read_text(encoding='utf-8') if log.exists() else ''
    missing = [r for r in ACCEPT_ROLES if r not in txt]
    if missing:
        print(f'❌ {args.ep}: acceptance.md 存在但 dispatch-log 缺角度记录: {", ".join(missing)}')
        return 1
    print(f'✅ {args.ep}: dispatch-log 四角度派发记录齐全')
    return 0


def main():
    ap = argparse.ArgumentParser(description='RSI 独立性派发工具')
    sub = ap.add_subparsers(dest='cmd', required=True)
    b = sub.add_parser('brief')
    b.add_argument('--role', required=True)
    b.add_argument('--ep', required=True)
    b.add_argument('--stage', required=True, help='如 渲染前/渲染后/生产/论证')
    b.add_argument('--round', type=int, default=1)
    b.add_argument('--source', help='源稿路径（白名单含源稿的角色必填）')
    b.add_argument('--risk', choices=['routine', 'high'], default='routine',
                   help='routine=200k/4agent，high=400k/8agent')
    b.add_argument('--budget-used', default='0',
                   help='已用 token，如 150000/150k/1.2M（论证角色为此前各轮累计）')
    b.add_argument('--budget-estimate', default='0', help='本 brief 预估 token（可选）')
    b.add_argument('--debate-scope', choices=['course', 'chapter'],
                   help='论证角色专用：course=整课1.2M，chapter=章级350k（默认 course）')
    c = sub.add_parser('check')
    c.add_argument('--ep', required=True)
    b.add_argument('--request-id', required=True)
    b.add_argument('--instance-id', required=True)
    for name in ('settle','query'):
        command = sub.add_parser(name)
        command.add_argument('--ep', required=True)
        command.add_argument('--receipt' if name=='settle' else '--request-id', required=True)
    args = ap.parse_args()
    try:
        identifier(args.ep)
        if args.cmd == 'check':
            return cmd_check(args)
        with locked(RSI, 'rsi-state'):
            print(json.dumps(dispatch(args), ensure_ascii=False, indent=2))
    except (OSError, ValueError, KeyError, TypeError) as error:
        ap.error(str(error))


if __name__ == '__main__':
    sys.exit(main())
