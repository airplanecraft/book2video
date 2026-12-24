#!/usr/bin/env python3
"""独立性强制工具：按 roles/ 白名单生成 brief + 写 dispatch-log.md。

协调者派活前必须先跑本工具生成 brief 文件，再把 brief 原文作为 subagent 任务；
brief 只含固定模板字段（角色/集号/阶段/轮次/白名单输入路径/输出/约束），
无自由文本入口，结构上禁止夹带编剧意图/重点提示/预期结论。

用法:
  python3 dispatch.py brief --role accept-student --ep ep02-1 --stage 渲染前 --round 1
  python3 dispatch.py brief --role writer --ep ep02-1 --stage 生产 --round 1 --source <源稿路径>
  python3 dispatch.py brief --role writer --ep ep02-1 --stage 生产 --risk high --budget-used 150k
  python3 dispatch.py brief --role course-critic --ep ep02-1 --stage 论证 --round 2 --debate-scope chapter --budget-used 100k
  python3 dispatch.py check --ep ep02-1   # 查 dispatch-log 四角度齐全性
输出: episodes/<id>/briefs/<role>-r<轮次>.md + 追加 episodes/<id>/dispatch-log.md

预算熔断（P0-3，超限拒绝生成 brief、exit 非 0）:
  单集常规 routine 硬上限 200k token / 4 agent；高风险 high 400k / 8 agent。
  论证角色 course-critic/course-architect 按轮次递减份额：整课 1.2M、章级 350k，
  第1-5轮占 45/25/15/10/5%，>5 轮拒绝。--budget-used 为该集（论证为该论证）已用 token，
  可写 150000 / 150k / 1.2M；--budget-estimate 为本 brief 预估，used+estimate 超限亦拒绝。
  实际消耗完成后登记 episodes/token-ledger.csv。
"""
import argparse, datetime, sys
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


def cmd_brief(args):
    if args.role not in WHITELIST:
        raise SystemExit(f'未知角色 {args.role}，可选: {", ".join(WHITELIST)}')
    limit, round_cap, used, remaining, agent_cap = budget_for(args)  # 超限在此拒绝，不写任何文件
    role_file, inputs, output, constraint = WHITELIST[args.role]
    resolved = []
    for x in inputs:
        if '{source}' in x:
            if not args.source:
                raise SystemExit(f'{args.role} 白名单含源稿，必须 --source 指定路径')
            x = x.replace('{source}', args.source)
        resolved.append(x.replace('{ep}', args.ep))
    brief = '\n'.join([
        f'角色: {role_file}  集号: {args.ep}  阶段: {args.stage}  轮次: {args.round}',
        '输入（白名单，清单外文件禁止查看）:',
        *[f'- {x}' for x in resolved],
        f'输出: {output.replace("{ep}", args.ep)}',
        f'约束: {constraint}',
        (f'预算: risk={args.risk} 上限={limit} 已用={used} 本轮上限={round_cap} 剩余={remaining}'
         + (f' agent上限={agent_cap}' if agent_cap else
            f' debate-scope={args.debate_scope or "course"} 份额={DEBATE_SHARES[args.round - 1]:.0%}')),
        '计量: 完成后把实际 token 登记 episodes/token-ledger.csv（集/角色/轮次/token/时间）。',
        '独立性: 你是全新独立 subagent；不继承生产者上下文；报告原文落盘，协调者只引用不改写。',
        '',
    ])
    d = ep_dir(args.ep) / 'briefs'
    d.mkdir(parents=True, exist_ok=True)
    p = d / f'{args.role}-r{args.round}.md'
    p.write_text(brief, encoding='utf-8')
    log = ep_dir(args.ep) / 'dispatch-log.md'
    now = datetime.datetime.now().strftime('%Y-%m-%d %H:%M')
    entry = (f'| {now} | {args.role} | {args.stage} | {args.round} | '
             f'briefs/{p.name} | {"; ".join(resolved)} | '
             f'{output.replace("{ep}", args.ep)} | {args.risk} | {limit} | {used} | '
             f'{round_cap} | {remaining} |\n')
    if not log.exists():
        log.write_text(f'# 派发记录 · {args.ep}\n\n| 时间 | 角色 | 阶段 | 轮次 | brief | 输入清单 | 报告路径 | 风险 | 预算上限 | 已用 | 本轮上限 | 剩余 |\n'
                       '|---|---|---|---|---|---|---|---|---|---|---|---|\n', encoding='utf-8')
    with open(log, 'a', encoding='utf-8') as f:
        f.write(entry)
    print(brief)
    print(f'brief 已生成: {p}\n派发已登记: {log}')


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
    args = ap.parse_args()
    return cmd_brief(args) if args.cmd == 'brief' else cmd_check(args)


if __name__ == '__main__':
    sys.exit(main())
