"""冻结和验收接口。仅返回待用户审阅或退回，不调用平台。"""
import json
import shutil
import uuid
from pathlib import Path

if __package__:
    from . import production, state
    from .ledger import Ledger, digest, inside, manifest, require
else:
    import production, state
    from ledger import Ledger, digest, inside, manifest, require


def evidence(root, ep, repo, footer, video, duration_ms):
    items = []
    for slot, name in [('description','description.txt'), ('pinned_comment','pinned_comment.txt'),
                       ('handout_header',ep+'-同步讲义.md'), ('video_footer',ep+'.mp4'), ('end_card',ep+'.mp4')]:
        artifact_hash = manifest(root,[name])[name][1]
        if slot in ('video_footer','end_card'):
            row = video[slot]
            require(row['artifact_hash'] == artifact_hash, '视频证据版本不符')
            start, end = row['start_ms'], row['end_ms']
            require(type(start) is int and type(end) is int and 0 <= start < end <= duration_ms,
                    '视频证据时间越界')
            frame = slot + '.png'
            locator = dict(start_ms=start, end_ms=end, frame=frame, frame_hash=manifest(root,[frame])[frame][1])
            text = row['observed_text']
            require(row['readable'] is True, '仓库信息不可读')
        else:
            lines = (root/name).read_text().splitlines()
            if slot == 'handout_header':
                lines = lines[:10]
            matches = [(i,line) for i,line in enumerate(lines,1)
                       if repo['url'] in line and repo['chapter_dir'] in line]
            require(matches, '缺少仓库信息 '+slot)
            line, text = matches[0]
            locator = dict(start_line=line,end_line=line)
        require(footer in text if slot=='video_footer' else
                repo['url'] in text and repo['chapter_dir'] in text, '仓库标注不符 '+slot)
        items.append(dict(slot=slot,artifact_path=name,artifact_hash=artifact_hash,repo_url=repo['url'],
                          chapter_dir=repo['chapter_dir'],locator=locator,observed_text=text,result=True))
    return items


def freeze(api, st, spec, review):
    require(st['state']=='POST_REVIEW' and 'qc' in st['steps'], '先完成渲染与 qc')
    require(review['steps_hash'] == digest(st['steps']) and all(
        review.get(k) is True for k in ('handout_verified','video_reviewed','code_verified','isolation_verified')),
        '同版实测证据不完整')
    chain = {}
    for step in production.ORDER:
        item = st['steps'][step]
        require(item['previous']==digest(chain) and item['state_path']==st['path']
                and item['mode']=='production' and all(item.get(k) is False for k in
                ('forced_init','state_override','legacy','hash_only','dry_run')), '回执链或来源不符')
        chain[step] = item
    require(chain['qc'].get('realrun') is True, '缺少隔离真跑')
    ep = st['id']
    work = production.workdir(st)
    folder = 'candidate-'+uuid.uuid4().hex
    root = work / ('.tmp-'+folder)
    root.mkdir()
    source = production.authorize(st, 'qc', spec)
    allowed = [ep+'.mp4',ep+'.srt',ep+'-同步讲义.md','cover.png','cover-320.png','qc-report.md']
    for name in allowed:
        step = next((key for key in production.ORDER if name in st['steps'][key]['outputs']), None)
        require(step and manifest(source,[name])[name] == st['steps'][step]['outputs'][name], '待冻结材料漂移')
        shutil.copyfile(source/name,root/name)
    for name in ('description','pinned_comment'):
        (root/(name+'.txt')).write_text(spec['publish'][name])
    (root/'publish.json').write_text(json.dumps(spec['publish'], ensure_ascii=False))
    repo = api.effective_repo(spec)
    movie = root/(ep+'.mp4')
    duration = round(api.probe_duration(movie)*1000)
    for slot in ('video_footer','end_card'):
        ms = review[slot]['start_ms']
        require(type(ms) is int and 0 <= ms < duration, '时间码无效')
        result = api.run_timed(['ffmpeg','-v','error','-ss',str(ms/1000),'-i',str(movie),
                                '-frames:v','1',str(root/(slot+'.png'))], 60)
        require(result.returncode == 0, '成片取证失败')
    rows = evidence(root,ep,repo,api.repo_footer(spec),review,duration)
    (root/'repo_evidence.json').write_text(json.dumps(rows,ensure_ascii=False,indent=2))
    files = manifest(root,[p.name for p in root.iterdir()])
    frozen = dict(files=files,version=state.binding(st,'freeze'),steps_hash=digest(st['steps']))
    root.rename(work/folder)
    st['frozen'] = dict(frozen, directory=folder,candidate_hash=digest(frozen))


def frozen_root(st):
    frozen = st['frozen']
    root = inside(production.workdir(st),frozen['directory'])
    body = dict(files=manifest(root,frozen['files']),version=state.binding(st,'freeze'),steps_hash=digest(st['steps']))
    require(body['files'] == frozen['files'] and digest(body) == frozen['candidate_hash']
            and set(p.name for p in root.iterdir()) == set(frozen['files']), '冻结包漂移')
    return root


def reviews(st, records, final=False):
    required = ['beginner-critic','tech-critic'] + (['final-acceptor'] if final else [])
    selected = {}
    for entry in records.values():
        req = entry['request']
        if req['candidate_hash'] != st['frozen']['candidate_hash'] or req['role'] not in required:
            continue
        selected[req['role']] = entry
    require(set(selected) == set(required), '缺同版评审')
    for role, entry in selected.items():
        req, result = entry['request'], entry.get('result')
        require(result and result.get('decision') == 'pass' and result.get('independent') is True
                and result['exit_code'] == 0 and result['tokens'] is not None
                and result['tokens'] <= req['estimate'] and result.get('runtime')=='Muse'
                and all(result[k]==req[k] for k in ('role','instance_id','candidate_hash','material_hash','request_id')),
                f'{role} 未通过或证据不全')
        require(sum(r['request']['instance_id']==req['instance_id'] for r in records.values())==1,
                '执行实例冲突')
    return {role:v['request']['request_id'] for role,v in selected.items()}


def accept(st, records):
    require(st['state']=='POST_REVIEW','仅限成片审查态')
    frozen_root(st)
    signed = reviews(st, records, final=True)
    st.update(state='AWAITING_PUBLISH_APPROVAL', review_requests=signed)
