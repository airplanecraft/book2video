"""Muse 内部命令行适配层。只读勘察、地图草案、断点恢复、冻结和验收。"""
import argparse
import copy
import json
import shutil
import sys
import uuid
from pathlib import Path

if __package__:
    from . import acceptance, production, rsi, state
    from .ledger import Ledger, digest, identifier, inside, locked, require
else:
    import acceptance, production, rsi, state
    from ledger import Ledger, digest, identifier, inside, locked, require


def baseline(ep):
    spec, path = state._load_spec(ep)
    base = state.inputs('episode',ep)
    repo = rsi.effective_repo(spec)
    chapter = inside(rsi.REPO,repo['chapter_dir'])
    errors,warnings = rsi.validate(spec)
    artifacts = [ep+'.mp4',ep+'.srt',ep+'-同步讲义.md','cover.png','acceptance.md']
    return dict(inputs=base,input_hash=digest(base),repo_ok=base['repo']==repo['commit'],
                chapter={name:(chapter/name).is_dir() for name in ('start','end')},
                tools={name:shutil.which(name) for name in ('muse','ffmpeg','ffprobe','node','npm','tts','run-sandboxed')},
                templates=(rsi.TEMPLATES/'node_modules/.bin/remotion').is_file(),
                artifacts={name:state.sha256_file(rsi.ep_dir(spec)/name) for name in artifacts},
                isolation=None,tokens=None,errors=errors,warnings=warnings)


def map_draft(ep):
    spec,_ = state._load_spec(ep)
    return dict(course=rsi.COURSE['course_id'],project=rsi.COURSE.get('project'),approved=False,
                episode=spec['episode'],repo=rsi.effective_repo(spec),continuity=spec.get('continuity'),
                source_hash=state.inputs('episode',ep)['source'])


def recover(st,spec):
    for index,step in enumerate(production.ORDER):
        if step not in st['steps']:
            return step
        try:
            path = production.checkpoint(st,step,spec)
            if step=='build':
                production.verify_assembly(path,path/'templates',spec)
        except (ValueError,OSError,KeyError):
            for key in production.ORDER[index:]:
                st['steps'].pop(key,None)
            st.pop('frozen',None)
            st.pop('review_requests',None)
            if index < 3:
                st['approvals'].pop('pre_render',None)
                st['state']='PRE_RENDER_REVIEW'
            else:
                st['state']='READY_RENDER' if step=='render' else 'RENDERED'
            return step
    return 'review'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('cmd',choices=['baseline','diff','map','produce','resume','freeze','accept','ledger'])
    parser.add_argument('--ep',required=True)
    parser.add_argument('--review',type=Path)
    args = parser.parse_args()
    ep = identifier(args.ep)
    spec, path = state._load_spec(ep)
    if args.cmd in ('baseline','diff'):
        return baseline(ep)
    if args.cmd=='map':
        return map_draft(ep)
    with locked(state.RSI,'rsi-state'):
        log = state.journal('episode',ep)
        if args.cmd=='ledger':
            return [dict(seq=e['seq'],revision=e['snapshot']['revision'],state=e['snapshot']['state'],
                         key=e['key']) for e in log.events.values()]
        st = copy.deepcopy(log.value)
        state.guard(st,'episode',ep)
        require(not st['test'] and st['state'] not in ('BLOCKED','CANCELLED','PUBLISHED','RETRO_DONE'),
                '状态不允许')
        if args.cmd=='freeze':
            require(args.review,'须提供视频复核记录')
            acceptance.freeze(rsi,st,spec,json.loads(args.review.read_text()))
        elif args.cmd=='accept':
            records = Ledger(inside(state.RSI,f'episodes/{ep}/requests.json')).value
            require(records and st.get('frozen'), '缺少评审或冻结包')
            acceptance.accept(st,records['requests'])
        elif args.cmd=='resume':
            step = recover(st,spec)
            if st == log.value:
                return dict(next_step=step)
        else:
            step = next((s for s in production.ORDER if s not in st['steps']),None)
            require(step, '生产步骤已完成')
            production.authorize(st, step, spec)
        if args.cmd!='produce':
            return log.commit(uuid.uuid4().hex,args.cmd,st)
    namespace = argparse.Namespace(cmd=step,spec=str(path),dry_run=False,no_realrun=False,
                                  hash_only=False,allow_legacy=False)
    return production.execute(rsi,namespace,spec)


if __name__ == '__main__':
    try:
        print(json.dumps(main(),ensure_ascii=False,indent=2))
    except (OSError,KeyError,ValueError,TypeError) as error:
        sys.exit(str(error))
