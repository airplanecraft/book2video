"""Muse 媒体步骤。正式入口只接受权威状态和同版输入，临时目录不作为成功证明。"""
import copy
import json
import os
import shutil
import subprocess
import uuid
from pathlib import Path

if __package__:
    from . import state
    from .ledger import digest, inside, locked, manifest, require
else:
    import state
    from ledger import digest, inside, locked, manifest, require

ORDER = ('tts', 'build', 'stills', 'render', 'qc')


def workdir(st):
    return inside(state.RSI, Path('runs') / st['baseline']['course'] / st['id'] /
                  str(st['revision']) / st['run_id'])


def outputs(st, step, spec, out):
    ep = st['id']
    files = {
        'tts': [f"audio/seg{s['num']:02d}.{ext}" for s in spec['segments'] for ext in ('mp3', 'hash')],
        'build': ['data.json', ep+'.srt', ep+'-同步讲义.md'],
        'stills': ['frames/index.json'] + (['cover.png','cover-320.png'] if spec.get('cover') else []),
        'render': [ep+'.mp4'],
        'qc': ['qc-report.md'],
    }[step]
    if step == 'stills':
        index = json.loads((out/'frames/index.json').read_text())
        files += ['frames/'+item['file'] for item in index['frames']]
    return manifest(out, files)


def checkpoint(st, step, spec):
    record = st['steps'][step]
    path = inside(workdir(st), record['directory'])
    require(record['input_hash'] == digest(st['baseline']) and record['exit_code'] == 0
            and record['outputs'] == outputs(st, step, spec, path), f'{step} 检查点损坏')
    if step == 'build':
        verify_assembly(path, path/'templates', spec)
        for name in ('src','package.json','package-lock.json','tsconfig.json','remotion.config.ts'):
            local = path/'templates'/name
            files = [p.relative_to(path/'templates') for p in local.rglob('*')
                     if p.is_file() and p.name != 'data.json'] if local.is_dir() else [name]
            require(manifest(path/'templates',files)==manifest(state.RSI/'templates',files), '模板漂移')
    return path


def authorize(st, step, spec):
    require(not st['test'], '测试状态不能执行生产')
    state.permission(st, 'production')
    if step in ('render','qc'):
        state.permission(st, 'pre_render')
    for prev in ORDER[:ORDER.index(step)]:
        require(prev in st['steps'], f'先执行 {prev}')
        checkpoint(st, prev, spec)
    if step in st['steps']:
        return checkpoint(st, step, spec)
    allowed = {'render': ('READY_RENDER','RENDERING'), 'qc': ('RENDERED','POST_REVIEW')}
    require(st['state'] in allowed.get(step, ('SPEC_VALID','PRE_RENDER_REVIEW')), '当前状态禁止此步骤')


def verify_assembly(out, templates, spec):
    names = ['audio/seg%02d.mp3' % s['num'] for s in spec['segments']]
    require(manifest(out, names) == manifest(templates/'public', names), '装配音频漂移')
    require(manifest(out, ['data.json']) == manifest(templates/'src', ['data.json']), '装配数据漂移')


def stage_templates(api, root, step):
    templates = root / 'templates'
    if step == 'build':
        shutil.copytree(api.TEMPLATES, templates, ignore=shutil.ignore_patterns('node_modules','public','data.json'))
        deps = api.TEMPLATES/'node_modules'
        require((deps/'.bin/remotion').is_file(), '缺 Remotion')
        (templates/'node_modules').symlink_to(deps, target_is_directory=True)
    return templates


def execute(api, args, spec):
    ep = state.identifier(spec['episode']['id'])
    step = args.cmd
    require(Path(args.spec).resolve() == inside(state.RSI, f'specs/{ep}.yaml'), '脚本路径不符')
    require(not any((args.dry_run, args.hash_only, args.allow_legacy, args.no_realrun,
                     os.getenv('RSI_COURSE_YAML'))), '正式入口禁止降级或替换配置')
    with locked(state.RSI, 'rsi-state'), api.pipeline_lock():
        log = state.journal('episode', ep)
        st = copy.deepcopy(log.value)
        state.guard(st, 'episode', ep)
        require(api.load_spec(args.spec) == spec and api.load_spec(state.RSI/'course.yaml') == api.COURSE,
                '读取后输入变化')
        require(st['baseline']['repo'] == api.effective_repo(spec)['commit'] and st['baseline']['source'],
                '仓库或源稿不符')
        require(not subprocess.check_output(['git','-C',api.REPO,'status','--porcelain']), '教学仓库存在改动')
        errors, _ = api.validate(spec)
        require(not errors, '\n'.join(errors))
        existing = authorize(st, step, spec)
        if existing:
            print('已核验，复用', existing)
            return 0
        root = workdir(st)
        attempt = uuid.uuid4().hex
        tmp = root / ('.tmp-' + attempt)
        tmp.mkdir(parents=True)
        for prev in ORDER[:ORDER.index(step)]:
            src = checkpoint(st, prev, spec)
            for name in st['steps'][prev]['outputs']:
                dst = inside(tmp, name)
                dst.parent.mkdir(exist_ok=True, parents=True)
                shutil.copy2(src/name, dst)
        if step == 'render' and st['state'] == 'READY_RENDER':
            st.update(prev_state='READY_RENDER', state='RENDERING')
            log.commit(attempt+'-start', 'render-start', copy.deepcopy(st))
        old = api.TEMPLATES
        api.ACTIVE_OUTPUT = tmp
        try:
            if step in ('build','stills','render'):
                api.TEMPLATES = stage_templates(api, tmp if step == 'build' else
                                                checkpoint(st, 'build', spec), step)
            if step == 'tts':
                api.cmd_tts(spec)
            elif step == 'build':
                api.cmd_build(spec)
                verify_assembly(tmp, api.TEMPLATES, spec)
            elif step in ('stills','render'):
                verify_assembly(tmp, api.TEMPLATES, spec)
                api.cmd_render(spec, stills_only=step=='stills')
            else:
                require(api.cmd_qc(spec, realrun=True, spec_path=args.spec) == 0, 'qc 失败')
            state.guard(st, 'episode', ep)
            authorize(st, step, spec)
            for prev in ORDER[:ORDER.index(step)]:
                require(outputs(st, prev, spec, tmp) == st['steps'][prev]['outputs'], '前序产物漂移')
            artifacts = outputs(st, step, spec, tmp)
            dest = step+'-'+attempt
            tmp.rename(root/dest)
            st['steps'][step] = dict(directory=dest, outputs=artifacts, exit_code=0,
                                     input_hash=digest(st['baseline']), at=state.now_iso(),
                                     mode='production', previous=digest(st['steps']),
                                     state_path=str(log.path), forced_init=False, state_override=False,
                                     legacy=False, hash_only=False, dry_run=False,
                                     realrun=bool(step=='qc' and any(s.get('verify') for s in spec['segments'])))
            if step == 'render':
                st.update(prev_state='RENDERING', state='RENDERED')
            log.commit(attempt, step, st)
            print('已提交', root/dest)
            return 0
        finally:
            api.TEMPLATES = old
            api.ACTIVE_OUTPUT = None
