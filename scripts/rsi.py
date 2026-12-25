#!/usr/bin/env python3
"""RSI 流水线：spec(YAML) -> 配音/字幕/讲义/视频 + 质检。

用法见 ../README.md。系统不决定课程内容、不发布；只按 spec 生产与检查。
课程级配置（仓库地址/路径/锁定 commit、声音、发布、预算）读 ../course.yaml
（可用环境变量 RSI_COURSE_YAML 指定其它课程），spec 只写本集差异。
仓库代码一律经 <sandbox-runner> 隔离运行（只读输入、无网络）。
所有子进程带 timeout，超时杀进程组；仓库内路径拒绝逃逸。
"""
import shlex
import argparse, contextlib, fcntl, hashlib, json, os, re, shutil, signal, subprocess, sys, time
from pathlib import Path

import yaml

RSI = Path(__file__).resolve().parent.parent
TEMPLATES = RSI / 'templates'
SCENE_TYPES = {'title', 'goals', 'terminal', 'code', 'diagram', 'compare', 'summary'}
MODES = {'script', 'replay', 'live'}
# 画面代码行未逐字命中仓库原文时，允许的 transform 声明类型（注释/省略/折行）
TRANSFORM_TYPES = {'comment', 'omission', 'folding', 'ellipsis', '注释', '省略', '折行'}
# 子进程超时（秒）：tts 单段 / ffprobe / render 全片 / stills 单帧 / verify 沙箱 / 响度测量
TIMEOUTS = {'tts': 120, 'ffprobe': 30, 'render': 2700, 'stills': 180, 'verify': 120, 'loudnorm': 300, 'git': 30}
VERIFY_OUTPUT_CAP = 256 * 1024  # verify 输出读取上限，超出截断并标注


def load_course():
    p = Path(os.environ.get('RSI_COURSE_YAML') or RSI / 'course.yaml')
    if not p.exists():
        return {}, p
    with open(p, encoding='utf-8') as f:
        return yaml.safe_load(f) or {}, p


COURSE, COURSE_PATH = load_course()


def repo_root():
    """本地仓库路径由 course.yaml repo_path 推导（~ 展开；相对路径按 rsi/ 解析）。"""
    raw = COURSE.get('repo_path')
    if not raw:
        return RSI / '_no_course_repo'
    p = Path(os.path.expanduser(str(raw)))
    return (p if p.is_absolute() else RSI / p).resolve()


REPO = repo_root()


def repo_name_from_url(url):
    return str(url or '').rstrip('/').rsplit('/', 1)[-1].removesuffix('.git')


def effective_repo(spec):
    """spec.repo 覆盖 course.yaml；旧 spec 无 commit/url 时用课程级值。"""
    r = spec.get('repo') or {}
    return {
        'url': r.get('url') or COURSE.get('repo_url') or '',
        'chapter_dir': r.get('chapter_dir') or '',
        'commit': r.get('commit') or COURSE.get('repo_commit') or '',
    }


def repo_line(spec):
    r = effective_repo(spec)
    return f"代码仓库 git clone {r['url']} · 本章 {r['chapter_dir']}/start（起点）与 {r['chapter_dir']}/end（对照）"


def repo_footer(spec):
    """视频底部 footer：由有效 repo.url 推导 host/path + 本章目录。"""
    r = effective_repo(spec)
    url = re.sub(r'^(https?://|git@)', '', r['url']).replace(':', '/', 1).removesuffix('.git')
    return f"{url} · {r['chapter_dir']}"


def run_timed(cmd, timeout, cwd=None, capture=False):
    """带 timeout 运行子进程；超时杀整个进程组并抛 TimeoutError。"""
    proc = subprocess.Popen(cmd, cwd=cwd, start_new_session=True,
                            stdout=subprocess.PIPE if capture else None,
                            stderr=subprocess.PIPE if capture else None,
                            text=True if capture else None)
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGKILL)
        proc.communicate()
        raise TimeoutError(f'{cmd[0]} 超时 {timeout}s，已杀进程组: {" ".join(map(str, cmd[:4]))} …')
    return subprocess.CompletedProcess(cmd, proc.returncode, out, err)


def git_head():
    try:
        r = run_timed(['git', '-C', str(REPO), 'rev-parse', 'HEAD'], TIMEOUTS['git'], capture=True)
    except (TimeoutError, OSError):
        return None
    return r.stdout.strip() if r.returncode == 0 else None


def repo_join(rel, what='path'):
    """仓库相对路径 -> 绝对路径；绝对路径或 resolve 后逃出仓库一律拒绝。"""
    if not rel or Path(str(rel)).is_absolute():
        raise ValueError(f'{what} 必须是仓库相对路径: {rel!r}')
    p = (REPO / str(rel)).resolve()
    if not p.is_relative_to(REPO):
        raise ValueError(f'{what} 路径逃逸出仓库，拒绝: {rel!r}')
    return p


def transform_type(line):
    """scene.lines 行的 transform 声明类型（字符串或 {type/kind: ...}），无声明返回 None。"""
    t = line.get('transform') if isinstance(line, dict) else None
    if isinstance(t, dict):
        t = t.get('type') or t.get('kind')
    return str(t).strip() if t else None


def narration_hash(spec, seg):
    v = spec.get('voice') or {}
    raw = f"{seg['narration']}\x00{v.get('id','default')}\x00{v.get('language','zh')}\x00{v.get('speed',80)}"
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


@contextlib.contextmanager
def pipeline_lock():
    """build/stills/render/qc 全程持锁，防并行串集（templates 为共享装配区）。"""
    timeout = float(os.environ.get('RSI_LOCK_TIMEOUT', '120'))
    f = open(RSI / '.rsi.lock', 'a+')
    deadline = time.time() + timeout
    while True:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except BlockingIOError:
            if time.time() >= deadline:
                f.close()
                raise SystemExit(f'流水线锁被占用超过 {timeout:.0f}s（另一集 build/render/qc 进行中），稍后重试；勿并行跑 build/render')
            time.sleep(0.5)
    try:
        yield
    finally:
        fcntl.flock(f, fcntl.LOCK_UN)
        f.close()


def load_spec(path):
    with open(path, encoding='utf-8') as f:
        return yaml.safe_load(f)


ACTIVE_OUTPUT = None


def ep_dir(spec):
    if ACTIVE_OUTPUT is not None:
        return ACTIVE_OUTPUT
    return RSI / 'episodes' / spec['episode']['id']


def code_ref_text(ref):
    """从仓库取 code_ref 原文（path 相对仓库根，lines 为 [起,止] 1-based 闭区间或 null=全文）。"""
    p = repo_join(ref['path'], 'code_ref.path')
    lines = p.read_text(encoding='utf-8').splitlines()
    if ref.get('lines'):
        a, b = ref['lines']
        lines = lines[a - 1:b]
    return '\n'.join(lines)


# ---------- 校验 ----------
def term_warnings(seg, terms, num):
    """按明确列出的词做字面比对，别名和自然语言交人工复核。"""
    scene = seg.get('scene') or {}
    rows = scene.get('rows') or []
    labels = [part.strip() for row in rows if isinstance(row, dict)
              for part in re.split(r'[/／、]', str(row.get('label') or '')) if part.strip()]
    listed = [str(t['term']).strip() for t in terms if isinstance(t, dict) and t.get('term')]
    handout = str(seg.get('handout') or '')
    bold = re.findall(r'\*\*([^*]+)\*\*', handout)
    vocabulary = {}
    for word in listed + labels + bold:
        if word.strip():
            vocabulary.setdefault(word.strip().casefold(), word.strip())

    def matches(text):
        return {key for key in vocabulary if re.search(
            r'(?<![a-z0-9_])' + re.escape(key) + r'(?![a-z0-9_])', text.casefold())}

    narration = str(seg.get('narration') or '')
    sources = {'口播': matches(narration), '画面': {x.casefold() for x in labels},
               '讲义': matches(handout), 'new_terms': {x.casefold() for x in listed}}
    if seg.get('checkpoint'):
        sources['checkpoint'] = matches(str(seg['checkpoint']))
    parts, mismatch = [], False
    for name, found in sources.items():
        missing = [word for key, word in vocabulary.items() if key not in found]
        mismatch |= bool(missing)
        parts.append(f'{name} {len(found)}' + (' 缺 ' + '、'.join(missing) if missing else ''))
    digits = '零一二三四五六七八九十'
    for name, text in [('口播', narration), ('副标题', str(scene.get('subtitle') or ''))]:
        match = re.search(r'(\d+|[零一二三四五六七八九十])\s*个(?:新|术语)?词', text)
        if match:
            token = match[1]
            count = int(token) if token.isdecimal() else digits.index(token)
            parts.append(f'{name}声明 {count}')
            mismatch |= count != len(vocabulary)
    if mismatch:
        return [f'第{num}段术语待人工复核（画面 {len(rows)} 行）：' + '，'.join(parts)]
    return []


def validate(spec):
    errs, warns = [], []
    if not COURSE:
        errs.append(f'course.yaml 缺失或为空: {COURSE_PATH}（课程级配置唯一事实源）')
    elif spec.get('course_id') and spec['course_id'] != COURSE.get('course_id'):
        errs.append(f"spec.course_id {spec['course_id']} 与 course.yaml course_id {COURSE.get('course_id')} 不一致")
    ep = spec.get('episode') or {}
    for k in ('id', 'chapter', 'section', 'title', 'header', 'source', 'goals'):
        if not ep.get(k):
            errs.append(f'episode.{k} 缺失')
    if ep.get('mode') and ep['mode'] not in MODES:
        errs.append(f"episode.mode 非法: {ep['mode']}")
    segs = spec.get('segments') or []
    if not segs:
        errs.append('segments 为空')
    for i, s in enumerate(segs, 1):
        tag = f"段{s.get('num', i)}"
        if s.get('num') != i:
            errs.append(f'{tag}: num 应为 {i}')
        for k in ('title', 'narration', 'scene', 'handout'):
            if not s.get(k):
                errs.append(f'{tag}: {k} 缺失')
        sc = s.get('scene') or {}
        if sc.get('type') not in SCENE_TYPES:
            errs.append(f"{tag}: scene.type 非法 {sc.get('type')}")
        for ln in sc.get('lines') or []:
            if isinstance(ln, dict) and ln.get('transform') is not None \
                    and transform_type(ln) not in TRANSFORM_TYPES:
                errs.append(f"{tag}: scene.lines transform 非法 {ln.get('transform')!r}"
                            f"（只允许 {sorted(TRANSFORM_TYPES)}）")
        if s.get('mode') and s['mode'] not in MODES:
            errs.append(f"{tag}: mode 非法 {s['mode']}")
        if len(s.get('narration', '')) > 420:
            warns.append(f"{tag}: 旁白 {len(s['narration'])} 字偏长，考虑拆段")
        ref = s.get('code_ref')
        if ref:
            try:
                p = repo_join(ref['path'], f'{tag} code_ref.path')
            except ValueError as e:
                errs.append(str(e))
            else:
                if not p.exists():
                    errs.append(f"{tag}: code_ref 不存在 {ref['path']}")
                elif ref.get('lines'):
                    n = len(p.read_text(encoding='utf-8').splitlines())
                    a, b = ref['lines']
                    if not (1 <= a <= b <= n):
                        errs.append(f'{tag}: code_ref 行范围 {a}-{b} 超出文件 {n} 行')
        v = s.get('verify')
        if v:
            try:
                wd = repo_join(v['workdir'], f'{tag} verify.workdir')
            except ValueError as e:
                errs.append(str(e))
            else:
                if not wd.exists():
                    errs.append(f"{tag}: verify.workdir 不存在 {v['workdir']}")
    repo = effective_repo(spec)
    spec_repo = spec.get('repo') or {}
    if spec_repo.get('url') and COURSE.get('repo_url') and spec_repo['url'] != COURSE['repo_url']:
        errs.append(f"repo.url 与 course.yaml repo_url 不一致: {spec_repo['url']} vs {COURSE['repo_url']}")
    repo_name = repo_name_from_url(COURSE.get('repo_url') or repo['url'])
    if not repo['url'] or (repo_name and repo_name not in repo['url']):
        errs.append(f"repo.url 缺失或不含仓库名 {repo_name or '(course.yaml 未配置 repo_url)'}")
    if not repo['chapter_dir']:
        errs.append('repo.chapter_dir 缺失（如 taskflow-source/ch01）')
    else:
        try:
            if not repo_join(repo['chapter_dir'], 'repo.chapter_dir').exists():
                warns.append(f"repo.chapter_dir 在本地仓库不存在: {repo['chapter_dir']}")
        except ValueError as e:
            errs.append(str(e))
    # repo.commit 锁定：spec/course 任一有值都须与本地仓库 HEAD 一致（旧 spec 无 commit 用 course 的）
    commits = [('spec repo.commit', spec_repo.get('commit')),
               ('course.yaml repo_commit', COURSE.get('repo_commit'))]
    if any(c for _, c in commits):
        head = git_head()
        if head is None:
            errs.append(f'无法读取本地仓库 HEAD 核对 repo.commit（仓库路径 {REPO}）')
        else:
            for label, c in commits:
                if c and str(c) != head:
                    errs.append(f'{label} {c} 与本地仓库 HEAD {head} 不一致（先更新锁定或切回锁定版本）')
    pub = spec.get('publish') or {}
    for k in ('title', 'description', 'pinned_comment'):
        if not pub.get(k):
            errs.append(f'publish.{k} 缺失')
    if pub.get('description') and repo['chapter_dir']:
        if repo['url'] not in pub['description'] or repo['chapter_dir'] not in pub['description']:
            errs.append('publish.description 必须含完整 clone 地址 repo.url 与 chapter_dir')
    if pub.get('pinned_comment') and repo['url']:
        if repo['url'] not in pub['pinned_comment'] or (repo['chapter_dir'] and repo['chapter_dir'] not in pub['pinned_comment']):
            errs.append('publish.pinned_comment 必须含完整 repo.url 与 chapter_dir')
    if len(pub.get('tags') or []) != 8:
        errs.append(f"publish.tags 必须 8 个，现 {len(pub.get('tags') or [])} 个")
    elif (COURSE.get('publish') or {}).get('tags') and pub['tags'] != COURSE['publish']['tags']:
        warns.append('publish.tags 与 course.yaml publish.tags 不一致（课程级标签定版，确认是本集有意差异）')
    if COURSE.get('voice') and spec.get('voice') and spec['voice'] != COURSE['voice']:
        warns.append(f"voice 与 course.yaml 定版不一致: {spec['voice']} vs {COURSE['voice']}")
    cover = spec.get('cover') or {}
    if cover:
        hl = str(cover.get('headline') or '')
        if not (8 <= len(hl) <= 14):
            errs.append(f'cover.headline 须 8-14 字，现 {len(hl)} 字: {hl!r}')
        if len(str(cover.get('subtitle') or '')) > 16:
            errs.append('cover.subtitle 须 ≤16 字')
        for k in ('series', 'episodeLabel', 'focus'):
            if not cover.get(k):
                errs.append(f'cover.{k} 缺失')
    cont = spec.get('continuity') or {}
    for k in ('prev_hook', 'next_hook', 'project_state'):
        if not str(cont.get(k) or '').strip():
            errs.append(f'continuity.{k} 缺失（承前启后必填，照 episodes/continuity.md 台账填；'
                        f'project_state 写本集贯穿项目长到哪一步，开场须回收）')
    for k in ('new_concepts', 'prereq'):
        v = cont.get(k)
        if not isinstance(v, list) or not [x for x in v if str(x).strip()]:
            errs.append(f'continuity.{k} 必须是非空列表（承前启后必填）')
    # 贯穿项目全景硬规则（2026-12-25）：course.yaml project 为事实源；
    # 导读集必须有 project_panorama 三段（成品演示/实验台/成长路线），缺一报错。
    proj = (COURSE.get('project') or {}) if COURSE else {}
    if COURSE:
        for k in ('name', 'testbed', 'why_this_project'):
            if not str(proj.get(k) or '').strip():
                errs.append(f'course.yaml project.{k} 缺失（贯穿项目全景必填，阶段0勘察识别后填）')
        for k in ('final_capabilities', 'growth_line'):
            v = proj.get(k)
            if not isinstance(v, list) or not [x for x in v if str(x).strip()]:
                errs.append(f'course.yaml project.{k} 必须是非空列表（贯穿项目全景必填）')
    is_intro = (str(ep.get('section') or '').strip() in ('0', '导读', 'intro')
                or str(ep.get('chapter') or '').strip() == '导读')
    if is_intro:
        pano = spec.get('project_panorama') or {}
        if not pano:
            errs.append('project_panorama 缺失（导读集必填贯穿项目全景：成品演示+实验台介绍+章节成长路线，'
                        '照 course.yaml project 填；缺失即导读需重做）')
        else:
            for k in ('testbed', 'growth_route'):
                v = pano.get(k)
                ok = bool([x for x in v if str(x).strip()]) if isinstance(v, list) else bool(str(v or '').strip())
                if not ok:
                    errs.append(f'project_panorama.{k} 缺失（导读全景必填）')
            demo = pano.get('final_demo') or {}
            if not isinstance(demo, dict) or not str(demo.get('description') or '').strip():
                errs.append('project_panorama.final_demo.description 缺失（导读须演示成品干活）')
            else:
                seg_no = demo.get('segment')
                seg = next((s for s in segs if s.get('num') == seg_no), None)
                if seg is None:
                    errs.append(f'project_panorama.final_demo.segment={seg_no!r} 不对应任何段落（成品演示段号必填）')
                elif not (seg.get('verify') or (seg.get('terminal') or {}).get('expected_output')):
                    errs.append(f'段{seg_no} 成品演示缺真实运行输出证据（须配 verify 真跑或 terminal.expected_output，'
                                f'不许只口头描述成品）')
            tagged = {s.get('panorama') for s in segs if s.get('panorama')}
            for tag in ('final_demo', 'testbed', 'growth_route'):
                if tag not in tagged:
                    errs.append(f'导读缺 panorama: {tag} 段（全景三段须落到实际段落并标 panorama 字段）')
        # 导读四件事硬规则（2026-12-25 用户补充）：1代码在哪里 2讲义在哪里
        # 3项目是什么（=上面的 project_panorama）4我们如何讲这个项目。缺一报错。
        brief = spec.get('intro_briefing') or {}
        if not brief:
            errs.append('intro_briefing 缺失（导读四件事必填：code_where 代码在哪里/'
                        'handout_where 讲义在哪里/project_what 项目是什么/how_we_teach 如何讲；缺失即导读需重做）')
        else:
            def _brief_desc(key):
                v = brief.get(key)
                if isinstance(v, dict):
                    return str(v.get('description') or ''), v.get('segment')
                return str(v or ''), None
            checks = {
                'code_where': ('代码在哪里', [repo['url'], 'start', 'end']),
                'handout_where': ('讲义在哪里', [COURSE.get('handout_channel') or 'docs/handouts']),
                'how_we_teach': ('我们如何讲这个项目',
                                 ['一节一集', '真实运行', '重演', '讲重点', 'script', 'replay', 'live',
                                  '检查点', '留题', '承前启后']),
            }
            btagged = {s.get('briefing') for s in segs if s.get('briefing')}
            for key, (label, needles) in checks.items():
                desc, seg_no = _brief_desc(key)
                if not desc.strip():
                    errs.append(f'intro_briefing.{key} 缺失（导读四件事之「{label}」必填）')
                    continue
                missing = [n for n in needles if n and n not in desc]
                if missing:
                    errs.append(f'intro_briefing.{key} 未讲清「{label}」：缺 {missing}'
                                f'（code_where 须含仓库地址+start/end 目录；handout_where 须含讲义路径；'
                                f'how_we_teach 须含一节一集/先真实运行再重演/讲重点不逐行/'
                                f'script·replay·live 标注/检查点留题/承前启后）')
                if seg_no is not None and not any(s.get('num') == seg_no for s in segs):
                    errs.append(f'intro_briefing.{key}.segment={seg_no!r} 不对应任何段落')
                if key not in btagged:
                    errs.append(f'导读缺 briefing: {key} 段（四件事须落到实际段落并标 briefing 字段）')
            # 第3件 项目是什么 = project_panorama，已在上方校验；briefing 里须显式指向它防漏填
            pw, _ = _brief_desc('project_what')
            if not pw.strip():
                errs.append('intro_briefing.project_what 缺失（导读四件事之「项目是什么」必填，'
                            '写贯穿项目+实验台+成品演示，细节照 project_panorama）')
    # 开场标题硬规则（2026-12-25 用户截图指出 1.1 开头费解）：
    # 开场标题自带主语+场景、禁止截断溢出、开场30秒先交代项目场景再抛问题。
    opening = cont.get('opening') or {}
    for k in ('subject', 'scene', 'question'):
        if not str(opening.get(k) or '').strip():
            errs.append(f'continuity.opening.{k} 缺失（开场必填主语/场景/问题：谁/什么系统/发生了什么）')
    # 开场三段式硬规则（2026-12-25）：我们在哪 / 这集做什么列表 / 新词先解释，
    # 三段须落在前4段并标 opening: where|todo|terms，缺一报错（待逐集重做集如实变红）。
    if not str(opening.get('where_we_are') or '').strip():
        errs.append('continuity.opening.where_we_are 缺失（开场三段式①我们在哪：项目进度+本集位置）')
    todo = opening.get('this_episode')
    if not isinstance(todo, list) or not [x for x in todo if str(x).strip()]:
        errs.append('continuity.opening.this_episode 必须是非空列表（开场三段式②这集做什么列表）')
    terms = opening.get('new_terms')
    if not isinstance(terms, list) or not terms:
        errs.append('continuity.opening.new_terms 必须是非空列表（开场三段式③新词先解释）')
        terms = []
    terms_num = next((i for i, seg in enumerate(segs[:4], 1)
                      if seg.get('opening') == 'terms'), '未标注')
    for item_num, t in enumerate(terms, 1):
        if not isinstance(t, dict) or not str(t.get('term') or '').strip() or not str(t.get('explain') or '').strip():
            errs.append(f'continuity.opening.new_terms 第{item_num}项（第{terms_num}段）须含 term+explain: {t!r}')
        elif ''.join(str(t['term']).split()).casefold() == ''.join(str(t['explain']).split()).casefold():
            errs.append(f"第{terms_num}段 new_terms 第{item_num}项占位解释与术语相同：{t['term']}")
    otagged = {}
    for s in segs[:4]:
        if s.get('opening'):
            otagged[s['opening']] = s
    for tag, label in (('where', '我们在哪'), ('todo', '这集做什么'), ('terms', '新词先解释')):
        if tag not in otagged:
            errs.append(f'开场三段式缺 opening: {tag} 段（{label}，须在前4段）')
    if 'terms' in otagged:
        warns.extend(term_warnings(otagged['terms'], terms, terms_num))
        ttxt = str(otagged['terms'].get('narration') or '') + str(otagged['terms'].get('handout') or '')
        for t in terms:
            if isinstance(t, dict) and t.get('term') and str(t['term']) not in ttxt:
                errs.append(f"新词「{t['term']}」未在开场 terms 段先解释（新词先解释再使用）")
    if segs:
        first = segs[0]
        sc1 = first.get('scene') or {}
        headline = str(sc1.get('headline') or first.get('title') or '')
        units = sum(1.0 if ord(c) > 127 else 0.55 for c in headline if c != ' ')
        if units > 20:
            errs.append(f'开场标题过长会截断溢出: {headline!r} 显示宽 {units:.1f} 单位 > 20（118px大标题须自带主语且完整显示）')
        if headline.rstrip().endswith(('…', '...')):
            errs.append(f'开场标题禁止截断省略: {headline!r}')
        title_text = headline + str(sc1.get('subline') or '') + str(sc1.get('kicker') or '')
        for k in ('subject', 'scene'):
            tokens = [x.strip() for x in str(opening.get(k) or '').split('/') if x.strip()]
            if tokens and not any(tok in title_text for tok in tokens):
                errs.append(f'开场标题未自带{k}（{opening.get(k)}）：标题/副题/眉题须出现主语与场景，观众一眼知道谁、什么系统')
        narr_head = str(first.get('narration') or '')[:180]
        scene_tokens = [x.strip() for x in str(opening.get('scene') or '').split('/') if x.strip()]
        subj_tokens = [x.strip() for x in str(opening.get('subject') or '').split('/') if x.strip()]
        if (scene_tokens or subj_tokens) and not any(tok in narr_head for tok in scene_tokens + subj_tokens):
            errs.append('开场旁白前180字（约30秒）未交代项目场景/主语：先交代谁在什么系统里发生了什么，再抛问题')
    if segs and not any((x.get('scene') or {}).get('type') == 'summary' for x in segs):
        errs.append('缺 summary 尾卡场景（仓库行自动注入尾卡）')
    # 独立性派发齐全性：acceptance.md 存在且已采用 dispatch-log 时，四角度记录必须齐；
    # 无 dispatch-log 的旧集/旧流程豁免（警告提示补登记，不阻塞正在生产的集）
    ep_id = ep.get('id')
    if ep_id and (RSI / 'episodes' / ep_id / 'acceptance.md').exists():
        log_p = RSI / 'episodes' / ep_id / 'dispatch-log.md'
        if log_p.exists():
            txt = log_p.read_text(encoding='utf-8')
            missing = [r for r in ('accept-student', 'accept-lecturer', 'accept-tech', 'accept-video') if r not in txt]
            if missing:
                errs.append(f'dispatch-log 缺验收角度派发记录: {", ".join(missing)}（用 scripts/dispatch.py 生成 brief 登记）')
        else:
            warns.append('acceptance.md 存在但无 dispatch-log.md（旧流程豁免；新集派活前用 scripts/dispatch.py 生成 brief）')
    if not (spec.get('exercise') or {}).get('answer'):
        warns.append('exercise.answer 缺失（留题必须有答案进讲义）')
    return errs, warns


# ---------- 配音（agent/脚本均可调本地 tts CLI） ----------
def cmd_tts(spec, dry=False, hash_only=False):
    out = ep_dir(spec) / 'audio'
    out.mkdir(parents=True, exist_ok=True)
    voice = spec.get('voice') or COURSE.get('voice') or {}
    for s in spec['segments']:
        dst = out / f"seg{s['num']:02d}.mp3"
        hfile = out / f"seg{s['num']:02d}.hash"
        h = narration_hash(spec, s)
        if hash_only:
            if not dst.exists():
                raise SystemExit(f'缺音频 {dst}，不能回填哈希，先正常跑 tts')
            hfile.write_text(h + '\n', encoding='utf-8')
            print(f"回填哈希 {hfile.name}（信任现有音频与当前旁白一致）")
            continue
        if dst.exists() and hfile.exists() and hfile.read_text(encoding='utf-8').strip() == h:
            print(f"跳过 {dst.name}（旁白哈希未变）")
            continue
        cmd = [os.environ.get("RSI_TTS","tts"), '--text', s['narration'],
               '--voice', voice.get('id', 'default'),
               '--language', voice.get('language', 'zh'),
               '--speed', str(voice.get('speed', 80)),
               '--output', str(dst)]
        print(' '.join(cmd[:2]), f"… -> {dst.name}")
        if not dry:
            try:
                r = run_timed(cmd, TIMEOUTS['tts'])
            except TimeoutError as e:
                raise SystemExit(str(e))
            if r.returncode != 0:
                raise SystemExit(f'tts 失败（exit {r.returncode}）: {dst.name}')
            hfile.write_text(h + '\n', encoding='utf-8')
    print('配音完成' if not dry else '(dry-run，未合成)')


# ---------- build：时长/字幕时间轴/data.json/srt/讲义 ----------
def probe_duration(f):
    try:
        r = run_timed(['ffprobe', '-v', 'error', '-show_entries', 'format=duration',
                       '-of', 'csv=p=0', str(f)], TIMEOUTS['ffprobe'], capture=True)
    except TimeoutError as e:
        raise SystemExit(str(e))
    if r.returncode != 0:
        raise SystemExit(f'ffprobe 失败: {f} {r.stderr.strip()[-300:]}')
    return float(r.stdout)


def split_sentences(text):
    return [x for x in re.findall(r'[^。？！；]+[。？！；]?', text) if x.strip()]

def _hard_split(text, max_len):
    """无标点长串按 max_len 均衡硬切（优先在空格/标点附近断）。"""
    if len(text) <= max_len:
        return [text]
    n = -(-len(text) // max_len)
    size = -(-len(text) // n)
    out, rest = [], text
    while len(rest) > size:
        cut = size
        window = rest[max(0, size - 6):size + 1]
        for i in range(len(window) - 1, -1, -1):
            if window[i] in ' ，、：:':
                cut = max(0, size - 6) + i + 1
                break
        out.append(rest[:cut]); rest = rest[cut:]
    if rest:
        out.append(rest)
    return out

def split_cues(text, duration):
    """旁白 -> 字幕条：单条≤36字、时长1.2-4.5s、阅读速度≤8字/秒。
    按句末标点→逗号/顿号/冒号切分，贪心合并到目标长度；时长按字数比例分配，
    故以本段字速（字/秒）反推每条字数上下限。拼接结果与旁白逐字一致。"""
    cps = len(text) / duration if duration > 0 else 5.0
    max_len = max(10, min(36, int(4.4 * cps)))
    min_len = max(4, int(1.2 * cps) + 1)
    pieces = []
    for sent in split_sentences(text):
        for part in re.findall(r'[^，、：:]+[，、：:]?', sent):
            if part.strip():
                pieces.extend(_hard_split(part, max_len))
    cues, cur = [], ''
    for part in pieces:
        if cur and len(cur) + len(part) > max_len and len(cur) >= min_len:
            cues.append(cur); cur = part
        else:
            cur += part
            if len(cur) >= max_len:
                cues.append(cur); cur = ''
    if cur:
        if cues and len(cur) < min_len and len(cues[-1]) + len(cur) <= 36:
            cues[-1] += cur
        else:
            cues.append(cur)
    # 均衡过长条（合并小尾巴可能超 max_len 但 ≤36 时长或超4.5s）：再切
    final = []
    for c in cues:
        final.extend(_hard_split(c, max_len) if len(c) > max_len else [c])
    # 过短尾条（时长<1.2s）并入相邻条：优先前条，超限则并入后条
    merged, i = [], 0
    while i < len(final):
        c = final[i]
        if len(c) < min_len and merged and len(merged[-1]) + len(c) <= min(36, int(4.4 * cps)):
            merged[-1] += c
        elif len(c) < min_len and i + 1 < len(final) and len(c) + len(final[i + 1]) <= min(36, int(4.4 * cps)):
            final[i + 1] = c + final[i + 1]
        elif len(c) < min_len and merged:
            # 与前条合并后均衡重切为两条（避免一条过短/一条过长）
            both = merged.pop() + c
            merged.extend(_hard_split(both, -(-len(both) // 2)))
        else:
            merged.append(c)
        i += 1
    return [c for c in merged if c.strip()]

def wrap_cue(text, line_max=20):
    """字幕条折成 ≤2 行、每行≤20字（优先标点/空格处断行）。"""
    if len(text) <= line_max:
        return text
    mid = len(text) // 2
    best = None
    for i in range(max(1, mid - 6), min(len(text) - 1, mid + 7)):
        if text[i - 1] in '，、：:。？！； ' and i <= line_max and len(text) - i <= line_max:
            if best is None or abs(i - mid) < abs(best - mid):
                best = i
    cut = best or min(line_max, mid)
    return text[:cut] + '\n' + text[cut:]


def ts_srt(x):
    h, m, sec = int(x // 3600), int(x % 3600 // 60), x % 60
    return f'{h:02d}:{m:02d}:{sec:06.3f}'.replace('.', ',')


def ts_mmss(x):
    return f'{int(x // 60):02d}:{int(x % 60):02d}'


def build_data(spec, allow_legacy=False):
    """读 episodes/<id>/audio/segNN.mp3 时长，生成分段时间轴。"""
    fps = spec.get('render', {}).get('fps', 30)
    gap = spec.get('render', {}).get('gap', 0.4)
    segs, offset = [], 0.0
    for s in spec['segments']:
        audio = ep_dir(spec) / 'audio' / f"seg{s['num']:02d}.mp3"
        if not audio.exists():
            raise SystemExit(f'缺音频 {audio}，先跑 tts')
        hfile = audio.with_suffix('.hash')
        if not hfile.exists():
            if not allow_legacy:
                raise SystemExit(f'缺音频哈希 {hfile}：旧集先跑 tts --hash-only 回填（确认音频与旁白一致），或 build --allow-legacy 临时放行')
            print(f'⚠ {hfile.name} 缺失，--allow-legacy 放行（音频与旁白一致性未验证）')
        elif hfile.read_text(encoding='utf-8').strip() != narration_hash(spec, s):
            raise SystemExit(f"段{s['num']} 旁白/声音已改但音频未重跑（哈希不符），先跑 tts 再 build")
        d = round(probe_duration(audio), 3)
        cues = split_cues(s['narration'], d)
        total = sum(len(x) for x in cues) or 1
        t, subs = 0.0, []
        for x in cues:
            dur = d * len(x) / total
            subs.append({'text': wrap_cue(x), 'start': round(t, 3), 'end': round(t + dur, 3)})
            t += dur
        segs.append({'num': s['num'], 'title': s['title'], 'narration': s['narration'],
                     'mode': s.get('mode'), 'scene': ({**s['scene'], 'repoLine': repo_line(spec)} if s['scene'].get('type') == 'summary' else s['scene']), 'duration': d,
                     'frames': int(round((d + gap) * fps)), 'subs': subs,
                     'start_sec': round(offset, 3)})
        offset += d + gap
    ep = spec['episode']
    return {'fps': fps, 'gap': gap, 'totalFrames': sum(s['frames'] for s in segs),
            'episode': {k: ep[k] for k in ('id', 'chapter', 'section', 'title', 'header')},
            'repo': effective_repo(spec), 'repoFooter': repo_footer(spec), 'cover': spec.get('cover') or {},
            'segs': segs}


def write_srt(spec, data):
    out, n, offset = [], 1, 0.0
    for s in data['segs']:
        for sub in s['subs']:
            out.append(f"{n}\n{ts_srt(offset + sub['start'])} --> {ts_srt(offset + sub['end'])}\n{sub['text']}\n")
            n += 1
        offset += s['duration'] + data['gap']
    p = ep_dir(spec) / f"{spec['episode']['id']}.srt"
    p.write_text('\n'.join(out), encoding='utf-8')
    return p, n - 1


def write_handout(spec, data):
    ep = spec['episode']
    repo = effective_repo(spec)
    total = data['totalFrames'] / data['fps']
    mode_note = {'script': '离线演示：不调用真实模型、不需要 API 密钥；本集用的替身方式见正文标注。',
                 'replay': '回放已保存的模型回答，非实时调用。',
                 'live': '真实调用模型服务，可能产生费用。'}.get(ep.get('mode'), '')
    L = [f"# {ep['chapter']} {ep['section']} · {ep['title']}（同步讲义）", '',
         f"> 与视频逐段对齐，总时长约 {int(total // 60)} 分 {int(total % 60)} 秒。时间戳为每段开始时间。",
         f'> {mode_note}', f"> 源稿：`{ep['source']}`",
         f"> 代码仓库：`git clone {repo['url']}`，本章目录 `{repo['chapter_dir']}/start`（跟做起点）与 `{repo['chapter_dir']}/end`（对照答案）。",
         '', '## 本集目标', '']
    L += [f'{i}. {g}' for i, g in enumerate(ep['goals'], 1)] + ['', '---', '']
    starts = {s['num']: s['start_sec'] for s in data['segs']}
    for s in spec['segments']:
        L += [f"## {ts_mmss(starts[s['num']])} 段{s['num']:02d} · {s['title']}", '', s['handout'], '']
        if s.get('terminal'):
            L += ['```bash'] + s['terminal']['commands'] + ['```', '']
            if s['terminal'].get('expected_output'):
                L += [f"预期输出：`{s['terminal']['expected_output']}`", '']
        if s.get('code_ref'):
            lang = 'json' if s['code_ref']['path'].endswith('.json') else 'python'
            L += [f"完整代码（仓库 `{s['code_ref']['path']}`"
                  + (f" 第{s['code_ref']['lines'][0]}–{s['code_ref']['lines'][1]}行" if s['code_ref'].get('lines') else '')
                  + '）：', '', f'```{lang}', code_ref_text(s['code_ref']), '```', '']
        if s.get('checkpoint'):
            L += [f"✅ 检查点：{s['checkpoint']}", '']
    ex = spec.get('exercise') or {}
    if ex:
        L += ['---', '', '## 留题', '', ex['question'], '', f"**答案**：{ex.get('answer', '')}", '']
    if spec.get('next_episode'):
        L += [f"下一集：{spec['next_episode']}", '']
    p = ep_dir(spec) / f"{ep['id']}-同步讲义.md"
    p.write_text('\n'.join(L), encoding='utf-8')
    return p


def cmd_build(spec, allow_legacy=False):
    errs, warns = validate(spec)
    if errs:
        raise SystemExit('spec 校验失败:\n' + '\n'.join(errs))
    for w in warns:
        print('⚠', w)
    ep_dir(spec).mkdir(parents=True, exist_ok=True)
    data = build_data(spec, allow_legacy=allow_legacy)
    (ep_dir(spec) / 'data.json').write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding='utf-8')
    # 装配模板工程：data.json + 音频进 public/
    (TEMPLATES / 'src' / 'data.json').write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding='utf-8')
    pub = TEMPLATES / 'public' / 'audio'
    pub.mkdir(parents=True, exist_ok=True)
    for f in pub.glob('seg*.mp3'):
        f.unlink()
    for s in spec['segments']:
        shutil.copy(ep_dir(spec) / 'audio' / f"seg{s['num']:02d}.mp3", pub)
    srt, cues = write_srt(spec, data)
    handout = write_handout(spec, data)
    print(f"总时长 {data['totalFrames'] / data['fps']:.1f}s / {data['totalFrames']} 帧")
    print(f'字幕 {srt}（{cues} 条）\n讲义 {handout}\ndata.json 已装配到 templates/')


# ---------- 渲染 / 抽帧 ----------
def tail_offset(n):
    if type(n) is not int or n <= 0:
        raise ValueError(f'帧数必须为正整数，收到 {n!r}')
    low, high = (92*n + 99)//100, 96*n//100
    if low > high:
        raise ValueError(f'无合规尾帧 n={n} L={low} U={high}')
    return max(low, min(high, (94*n + 49)//100))


def frame_plan(data):
    plan, start = [], 0
    for seg in data['segs']:
        num, n = seg['num'], seg['frames']
        try:
            tail = tail_offset(n)
        except ValueError as error:
            raise ValueError(f'第{num}段 {error}') from error
        for kind, offset in [('mid', n//2), ('tail', tail)]:
            frame = start + offset
            plan.append(dict(segment=num, kind=kind, frame=frame,
                             time_ms=round(frame * 1000 / data['fps']),
                             file=f'seg{num:02d}-{frame:05d}.png'))
        start += n
    if not plan:
        raise ValueError('没有可抽帧的段落')
    return plan


def frame_index(data, root):
    items = frame_plan(data)
    for item in items:
        path = root / item['file']
        if path.is_symlink() or not path.stat().st_size:
            raise ValueError(f'抽帧无效 {path.name}')
        item['sha256'] = hashlib.sha256(path.read_bytes()).hexdigest()
    version = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
    return dict(data_hash=version, frames=items)


def cmd_render(spec, stills_only=False):
    out = ep_dir(spec)
    tpl_data_p = TEMPLATES / 'src' / 'data.json'
    if not tpl_data_p.exists():
        raise SystemExit('templates/src/data.json 不存在，先跑 build 装配')
    tpl_id = (json.loads(tpl_data_p.read_text(encoding='utf-8')).get('episode') or {}).get('id')
    if tpl_id != spec['episode']['id']:
        raise SystemExit(f"templates 装配的是 {tpl_id}，与 spec {spec['episode']['id']} 不一致，拒绝渲染防串集；先对本集跑 build")
    if stills_only:
        data = json.loads((out / 'data.json').read_text(encoding='utf-8'))
        try:
            plan = frame_plan(data)
        except ValueError as error:
            raise SystemExit(str(error))
        frames_dir = out / 'frames'
        frames_dir.mkdir(exist_ok=True)
        for old_frame in frames_dir.glob('*.png'):
            old_frame.unlink()  # 清旧帧，防新旧混放误判验收
        index_path = frames_dir / 'index.json'
        index_path.unlink(missing_ok=True)
        for item in plan:
            frame = item['frame']
            dst = frames_dir / item['file']
            try:
                r = run_timed(['npx', 'remotion', 'still', 'src/index.ts', 'Episode', str(dst),
                               f'--frame={frame}'], TIMEOUTS['stills'], cwd=TEMPLATES)
            except TimeoutError as e:
                raise SystemExit(str(e))
            if r.returncode != 0:
                raise SystemExit(f'抽帧失败（exit {r.returncode}）: {dst.name}')
            print('抽帧', dst.name)
        index_path.write_text(json.dumps(frame_index(data, frames_dir), indent=2), encoding='utf-8')
        if spec.get('cover'):
            cover_png = out / 'cover.png'
            r = run_timed(['npx', 'remotion', 'still', 'src/index.ts', 'Cover', str(cover_png),
                           '--frame=0'], TIMEOUTS['stills'], cwd=TEMPLATES)
            if r.returncode != 0:
                raise SystemExit(f'封面导出失败（exit {r.returncode}）: {cover_png}')
            r = run_timed([sys.executable, str(RSI / 'scripts' / 'cover.py'), 'thumb',
                           str(cover_png), str(out / 'cover-320.png'), '--ratio', '16:10'],
                          60, capture=True)
            if r.returncode != 0:
                raise SystemExit(f'封面缩略图失败: {r.stderr.strip()[-300:]}')
            print('封面', cover_png, '+ cover-320.png')
    else:
        dst = out / f"{spec['episode']['id']}.mp4"
        raw = out / f"{spec['episode']['id']}.raw.mp4"
        try:
            r = run_timed(['npx', 'remotion', 'render', 'src/index.ts', 'Episode', str(raw),
                           '--codec=h264'], TIMEOUTS['render'], cwd=TEMPLATES)
        except TimeoutError as e:
            raise SystemExit(str(e))
        if r.returncode != 0:
            raise SystemExit(f'渲染失败（exit {r.returncode}）: {raw}')
        normalize_loudness(raw, dst)
        raw.unlink(missing_ok=True)
        print('成片', dst)


def measure_loudnorm(mp4):
    """ffmpeg loudnorm 测量，返回 dict 或 None。"""
    r = run_timed(['ffmpeg', '-hide_banner', '-i', str(mp4), '-vn',
                   '-af', 'loudnorm=I=-15:TP=-1.5:LRA=11:print_format=json',
                   '-f', 'null', '-'], TIMEOUTS['loudnorm'], capture=True)
    m = re.search(r'\{[^{}]*"input_i"[^{}]*\}', r.stderr, re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except ValueError:
        return None

def normalize_loudness(src, dst):
    """渲染后处理：两遍 loudnorm 归一到 -15 LUFS / TP≤-1dBTP，视频流拷贝。
    第一遍测量，第二遍 linear（不可行时 dynamic）；结果复测，不达标再动态重跑一次。"""
    meas = measure_loudnorm(src)
    tmp = dst.with_suffix('.norm.mp4')
    def apply(linear):
        af = 'loudnorm=I=-15:TP=-1.5:LRA=11'
        if meas and linear:
            af += (f":measured_I={meas['input_i']}:measured_TP={meas['input_tp']}"
                   f":measured_LRA={meas['input_lra']}:measured_thresh={meas['input_thresh']}"
                   f":offset={meas['target_offset']}:linear=true")
        r = run_timed(['ffmpeg', '-y', '-hide_banner', '-i', str(src),
                       '-c:v', 'copy', '-af', af, '-c:a', 'aac', '-b:a', '192k',
                       '-movflags', '+faststart', str(tmp)], TIMEOUTS['loudnorm'], capture=True)
        if r.returncode != 0:
            raise SystemExit(f'响度归一失败: {r.stderr.strip()[-300:]}')
    apply(linear=True)
    m2 = measure_loudnorm(tmp)
    ok = m2 and abs(float(m2['input_i']) + 15) <= 1 and float(m2['input_tp']) <= -1.0
    if not ok:
        print(f"响度 linear 结果 {m2 and m2['input_i']} LUFS/TP {m2 and m2['input_tp']}，改 dynamic 重跑")
        apply(linear=False)
        m2 = measure_loudnorm(tmp)
    print(f"响度归一: {meas and meas['input_i']} -> {m2 and m2['input_i']} LUFS, TP {m2 and m2['input_tp']} dBTP")
    tmp.replace(dst)

# ---------- 质量循环 ----------
def sandboxed_verify(seg):
    """隔离运行段内 verify.python（cwd=仓库 workdir 副本），比对 expect_contains。"""
    v = seg['verify']
    try:
        work = repo_join(v['workdir'], 'verify.workdir')
    except ValueError as e:
        return False, str(e), list(v.get('expect_contains', []))
    tmp = (ACTIVE_OUTPUT or ep_dir_cache) / f"verify-seg{seg['num']:02d}"
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir(parents=True)
    driver = tmp / 'driver.py'
    driver.write_text(
        'import os, sys\n'
        + f'os.chdir({str(work)!r})\n'
        + f'sys.path.insert(0, {str(work)!r})\n'
        + v['python'] + '\n', encoding='utf-8')
    result = tmp / 'result.txt'
    cmd = [os.environ.get("RSI_SANDBOX","run-sandboxed"),
           '--input', str(work), '--input', str(driver),
           '--output', str(result), '--',
           'bash', '-c', f'python3 {shlex.quote(str(driver))} > {shlex.quote(str(result))} 2>&1']
    try:
        run = run_timed(cmd, TIMEOUTS['verify'], capture=True)
        if run.returncode != 0 or not result.is_file():
            return False, '隔离执行失败或缺少输出', list(v.get('expect_contains', []))
    except (OSError, TimeoutError) as e:
        return False, str(e), list(v.get('expect_contains', []))
    raw = b''
    if result.exists():
        with open(result, 'rb') as f:
            raw = f.read(VERIFY_OUTPUT_CAP + 1)
    truncated = len(raw) > VERIFY_OUTPUT_CAP
    out = raw[:VERIFY_OUTPUT_CAP].decode('utf-8', errors='replace')
    missing = [e for e in v.get('expect_contains', []) if e not in out]
    tail = out.strip()[-500:] + (f'\n[输出超过 {VERIFY_OUTPUT_CAP} 字节，已截断]' if truncated else '')
    return (not missing and not truncated), tail, missing


ep_dir_cache = RSI / 'episodes' / '_verify'

# 敏感扫描：密钥/token/个人路径。命中只报位置与类型，不回显疑似密钥原文。
SENSITIVE_PATTERNS = [
    ('个人路径 /Users/', re.compile(r'/Users/[^\s\'"`]+')),
    ('个人路径 Windows Users', re.compile(r'[A-Za-z]:\\Users\\[^\s\'"`]+')),
    ('个人路径 /home/', re.compile(r'/home/[A-Za-z0-9_.-]+/')),
    ('私钥块', re.compile(r'-----BEGIN [A-Z ]*PRIVATE KEY-----')),
    ('OpenAI 式密钥 sk-', re.compile(r'\bsk-[A-Za-z0-9_-]{16,}')),
    ('GitHub token', re.compile(r'\b(ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}|\bgithub_pat_[A-Za-z0-9_]{20,}')),
    ('AWS access key', re.compile(r'\bAKIA[0-9A-Z]{16}\b')),
    ('Slack token', re.compile(r'\bxox[baprs]-[A-Za-z0-9-]{10,}')),
    ('Bearer token', re.compile(r'\bBearer\s+[A-Za-z0-9._-]{20,}')),
    ('JWT', re.compile(r'\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}')),
    ('密钥赋值', re.compile(
        r'(?i)\b(api[_-]?key|secret|password|passwd|access[_-]?token|auth[_-]?token)\b'
        r'\s*[:=]\s*[\'"]?([A-Za-z0-9_\-]{12,})[\'"]?')),
]
_PLACEHOLDER = ('your', 'example', 'placeholder', 'xxxx', 'changeme', 'redacted', 'dummy', 'fake')


def sensitive_hits(sources):
    """sources: [(来源名, 文本)] -> ['来源:行号 类型', ...]（占位符赋值不算命中）。"""
    hits = []
    for name, text in sources:
        for lineno, line in enumerate(text.splitlines(), 1):
            for label, pat in SENSITIVE_PATTERNS:
                for m in pat.finditer(line):
                    if label == '密钥赋值' and any(p in m.group(2).lower() for p in _PLACEHOLDER):
                        continue
                    hits.append(f'{name}:{lineno} {label}')
    return hits


def parse_srt(text):
    """srt -> [[显示行, ...], ...]（每条字幕的显示行列表）。"""
    cues = []
    for block in re.split(r'\n\s*\n', text.strip()):
        lines = [l for l in block.splitlines() if l.strip()]
        if len(lines) >= 3 and '-->' in lines[1]:
            cues.append(lines[2:])
    return cues


def loudness_check(mp4):
    """ffmpeg loudnorm 测综合响度/真峰值：-15±1 LUFS 且真峰值 <= -1 dBTP。"""
    try:
        r = run_timed(['ffmpeg', '-hide_banner', '-nostats', '-i', str(mp4), '-vn',
                       '-af', 'loudnorm=print_format=json', '-f', 'null', '-'],
                      TIMEOUTS['loudnorm'], capture=True)
    except TimeoutError as e:
        return False, str(e)
    m = re.search(r'\{\s*"input_i".*?\}', r.stderr, re.S)
    if not m:
        return False, f'loudnorm 输出无法解析（exit {r.returncode}）: {r.stderr.strip()[-300:]}'
    d = json.loads(m.group(0))
    integ, peak = float(d['input_i']), float(d['input_tp'])
    ok = -16.0 <= integ <= -14.0 and peak <= -1.0
    return ok, f'综合响度 {integ:.2f} LUFS（门槛 -15±1）、真峰值 {peak:.2f} dBTP（门槛 ≤-1）'


def cmd_qc(spec, realrun=True, spec_path=None, *, voice_reviews=None):
    checks = []  # (名称, 通过 True/False/跳过 None, 详情)
    errs, warns = validate(spec)
    checks.append(('spec 校验', not errs, '; '.join(errs) or '通过'))
    out = ep_dir(spec)
    voice = spec.get('voice') or COURSE.get('voice')
    exception = voice != COURSE.get('voice') and bool(COURSE.get('voice'))
    if exception or (out/'voice.json').exists():
        try:
            declared = json.loads((out/'voice.json').read_text())
            matches = declared == voice and spec_path and load_spec(spec_path) == spec
            matches = matches and all(
                (out/'audio'/f"seg{s['num']:02d}.hash").read_text().strip() == narration_hash(spec,s)
                for s in spec['segments'])
            checks.append(('音色与单集规格及逐段旁白哈希一致', bool(matches), str(declared)))
        except (OSError, ValueError) as err:
            checks.append(('音色核对', False, str(err)))
    if exception:
        # 由协调器审阅裁决后传入批准记录的摘要，绑定实际文件和本版规格。
        digest = hashlib.sha256(Path(spec_path).read_bytes()).hexdigest() if spec_path else ''
        reviews = voice_reviews or {}
        approved = bool(digest) and set(reviews) == {'beginner', 'tech'} and all(
            path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == sha
            and digest in path.read_text() for path, sha in reviews.values())
        detail = ('仅本集，规格 ' + digest + '，依据 ' +
                  '、'.join(path.name for path, _ in reviews.values())) if approved else '缺少同版双评审批准记录'
        checks.append(('课程默认音色例外审批', approved, detail))
    data_p = out / 'data.json'
    if not data_p.exists():
        checks.append(('build 产物', False, '缺 data.json，先跑 build'))
        return report_qc(spec, checks, warns)
    data = json.loads(data_p.read_text(encoding='utf-8'))
    repo, pub = effective_repo(spec), spec.get('publish') or {}
    handout_p = out / f"{spec['episode']['id']}-同步讲义.md"
    handout_txt = handout_p.read_text(encoding='utf-8') if handout_p.exists() else ''
    checks.append(('仓库五处·讲义含 clone 地址', repo['url'] in handout_txt and repo['chapter_dir'] in handout_txt, repo_line(spec)))
    checks.append(('仓库五处·简介含完整clone地址+本章路径', repo['url'] in (pub.get('description') or '') and repo['chapter_dir'] in (pub.get('description') or ''), 'publish.description'))
    checks.append(('仓库五处·置顶含完整地址', repo['url'] in (pub.get('pinned_comment') or ''), 'publish.pinned_comment'))
    checks.append(('仓库五处·视频底部footer', data.get('repoFooter') == repo_footer(spec),
                   data.get('repoFooter') or 'data.json 缺 repoFooter，先重跑 build'))
    tail = [x['scene'].get('repoLine', '') for x in data.get('segs', []) if x['scene'].get('type') == 'summary']
    checks.append(('仓库五处·尾卡含仓库行', bool(tail) and repo['url'] in tail[-1] and repo['chapter_dir'] in tail[-1], tail[-1] if tail else '无 summary 尾卡'))
    # 开场标题溢出数值门：显示宽单位（CJK=1/ASCII=0.55）与模板自适应字号下限
    first_sc = (spec['segments'][0].get('scene') or {}) if spec.get('segments') else {}
    hl = str(first_sc.get('headline') or '')
    units = sum(1.0 if ord(c) > 127 else 0.55 for c in hl if c != ' ')
    font = min(118, int(1760 / units)) if units else 118
    checks.append(('开场标题不截断溢出', bool(hl) and units <= 20 and font >= 88,
                   f'headline {hl!r} 显示宽 {units:.1f} 单位，自适应字号 {font}px（门槛 ≤20 单位/≥88px）'))
    # 字幕与旁白逐条一致 + 字幕数值门（单行≤20 / 单条≤36 / 阅读速度≤8字每秒）。
    # 数值门只在 qc 红线拦截，不进 validate，不阻塞 build（旧集整句字幕预期变红，如实报告）。
    srt_p = out / f"{spec['episode']['id']}.srt"
    if srt_p.exists():
        cues = parse_srt(srt_p.read_text(encoding='utf-8'))
        expect = ''.join(s['narration'] for s in spec['segments'])
        got = ''.join(''.join(c) for c in cues)
        checks.append(('字幕与旁白逐字一致（切分后拼接，同源生成仅防漂移）',
                       got == expect, f'{len(cues)} 条，拼接 {len(got)} 字 vs 旁白 {len(expect)} 字'))
        disp = [len(line) for c in cues for line in c]
        whole = [sum(len(line) for line in c) for c in cues]
        checks.append(('字幕单行≤20字', bool(disp) and max(disp) <= 20,
                       f'最长显示行 {max(disp, default=0)} 字，超标 {sum(x > 20 for x in disp)}/{len(disp)} 行'))
        checks.append(('字幕单条≤36字', bool(whole) and max(whole) <= 36,
                       f'最长单条 {max(whole, default=0)} 字，超标 {sum(x > 36 for x in whole)}/{len(whole)} 条'))
    else:
        checks.append(('字幕文件', False, '缺失'))
    subs = [sub for s in data.get('segs', []) for sub in s.get('subs', [])]
    speeds = [(len(sub['text']) / (sub['end'] - sub['start']) if sub['end'] > sub['start'] else float('inf'))
              for sub in subs]
    checks.append(('字幕阅读速度≤8字/秒', bool(speeds) and max(speeds) <= 8,
                   f'最快 {max(speeds, default=0):.2f} 字/秒，超标 {sum(x > 8 for x in speeds)}/{len(speeds)} 条（data.json subs 时长）'))
    durs = [sub['end'] - sub['start'] for sub in subs]
    checks.append(('字幕单条时长1.2-4.5秒', bool(durs) and all(1.15 <= x <= 4.55 for x in durs),
                   f'最短 {min(durs, default=0):.2f}s 最长 {max(durs, default=0):.2f}s，超标 {sum(not (1.15 <= x <= 4.55) for x in durs)}/{len(durs)} 条'))
    if spec.get('cover'):
        checks.append(('封面+320px缩略图', (out / 'cover.png').exists() and (out / 'cover-320.png').exists(),
                       'cover.png / cover-320.png（缩略图须真看，主标题不可读=P0）'))
    # 对比度脚本真查（scenes.tsx 色值）
    try:
        r = run_timed([sys.executable, str(RSI / 'scripts' / 'contrast_check.py')],
                      60, capture=True)
        tail = (r.stdout.strip().splitlines() or ['无输出'])[-1]
        checks.append(('配色对比度 contrast_check', r.returncode == 0, tail))
    except (TimeoutError, OSError) as e:
        checks.append(('配色对比度 contrast_check', False, str(e)))
    # 讲义代码与仓库一致
    if handout_p.exists():
        try:
            bad = [f"段{s['num']}" for s in spec['segments'] if s.get('code_ref')
                   and code_ref_text(s['code_ref']) not in handout_txt]
            checks.append(('讲义代码与仓库原文一致（同源生成，仅防产物漂移）', not bad,
                           '不一致: ' + ','.join(bad) if bad else '全部一致'))
        except (ValueError, OSError) as e:
            checks.append(('讲义代码与仓库原文一致（同源生成，仅防产物漂移）', False, str(e)))
        starts = {s['num']: ts_mmss(s['start_sec']) for s in data['segs']}
        missing_ts = [f"段{s['num']}" for s in spec['segments'] if starts[s['num']] not in handout_txt]
        checks.append(('讲义时间戳与成片对齐（同源生成，仅防产物漂移）', not missing_ts, '缺: ' + ','.join(missing_ts) if missing_ts else '逐段对齐'))
        for seg in spec['segments']:
            if seg.get('opening') == 'terms':
                num = seg['num']
                block = f"## {starts[num]} 段{num:02d} · {seg['title']}\n\n{seg['handout']}"
                if seg.get('checkpoint'):
                    block += f"\n\n✅ 检查点：{seg['checkpoint']}"
                checks.append(('术语段标题、正文及检查点', block in handout_txt.split('\n## 留题')[0],
                               f'段{num:02d} 逐字比对单集规格'))
    else:
        checks.append(('同步讲义', False, '缺失'))
    # 画面代码来源覆盖 100%（真检查：编剧手抄 scene.lines 可能抄错）：
    # 每行须逐字命中 code_ref 仓库原文，或带 transform 声明（注释/省略/折行），未命中即失败。
    for s in spec['segments']:
        sc, ref = s.get('scene') or {}, s.get('code_ref')
        if sc.get('type') == 'code' and ref:
            try:
                ref_norm = {re.sub(r'\s+', ' ', l.strip()) for l in code_ref_text(ref).splitlines()}
            except (ValueError, OSError) as e:
                checks.append((f"段{s['num']} 画面代码来源覆盖100%", False, str(e)))
                continue
            hit = declared = 0
            unmatched = []
            for ln in sc.get('lines', []):
                t = ln.get('t', '') if isinstance(ln, dict) else str(ln)
                if not t.strip():
                    continue
                if re.sub(r'\s+', ' ', t.strip()) in ref_norm:
                    hit += 1
                elif transform_type(ln) in TRANSFORM_TYPES:
                    declared += 1
                else:
                    unmatched.append(t)
            total = hit + declared + len(unmatched)
            checks.append((f"段{s['num']} 画面代码来源覆盖100%", not unmatched and total > 0,
                           f'{hit} 行逐字命中 + {declared} 行 transform 声明 / 共 {total} 行'
                           + (f'；未命中且无 transform 声明: {unmatched}' if unmatched else '')))
    # expected 关键断言全命中：verify.expect_contains 必须全部出现在 terminal.expected_output
    for s in spec['segments']:
        v = s.get('verify')
        if v and v.get('expect_contains'):
            eo = (s.get('terminal') or {}).get('expected_output') or ''
            missing = [e for e in v['expect_contains'] if e not in eo]
            checks.append((f"段{s['num']} expected 关键断言全命中", not missing,
                           f"verify 预期 {len(v['expect_contains']) - len(missing)}/{len(v['expect_contains'])} 项出现在 expected_output"
                           + (f'；未命中: {missing}' if missing else '')))
    # 敏感扫描：spec + 讲义扫密钥/token/个人路径，命中失败
    spec_txt = Path(spec_path).read_text(encoding='utf-8') if spec_path and Path(spec_path).exists() \
        else yaml.safe_dump(spec, allow_unicode=True)
    hits = sensitive_hits([('spec', spec_txt), ('讲义', handout_txt)])
    checks.append(('敏感扫描（密钥/token/个人路径）', not hits,
                   '命中: ' + '; '.join(hits[:20]) + (f' 等共 {len(hits)} 处' if len(hits) > 20 else '')
                   if hits else 'spec 与讲义均无命中'))
    # 终端输出真实运行比对（隔离）
    if realrun:
        for s in spec['segments']:
            if s.get('verify'):
                ok, tail, missing = sandboxed_verify(s)
                checks.append((f"段{s['num']} 代码隔离真跑输出比对", ok,
                               '输出含全部预期' if ok else f'缺 {missing}；实际尾部: {tail}'))
    # 成片规格 + 响度
    mp4 = out / f"{spec['episode']['id']}.mp4"
    if mp4.exists():
        try:
            r = run_timed(['ffprobe', '-v', 'error', '-show_streams', '-show_format', '-of', 'json', str(mp4)],
                          TIMEOUTS['ffprobe'], capture=True)
            info = json.loads(r.stdout)
            v = next((x for x in info['streams'] if x['codec_type'] == 'video'), {})
            a = next((x for x in info['streams'] if x['codec_type'] == 'audio'), {})
            dur = float(info['format']['duration'])
            expect_dur = data['totalFrames'] / data['fps']
            ok = (v.get('width'), v.get('height'), v.get('codec_name')) == (1920, 1080, 'h264') \
                and a.get('codec_name') == 'aac' and abs(dur - expect_dur) < 1.5
            checks.append(('成片规格 ffprobe', ok,
                           f"{v.get('width')}x{v.get('height')} {v.get('codec_name')}+{a.get('codec_name')} {dur:.1f}s（预期 {expect_dur:.1f}s）"))
        except (TimeoutError, ValueError, KeyError) as e:
            checks.append(('成片规格 ffprobe', False, str(e)))
        ok, detail = loudness_check(mp4)
        checks.append(('响度 -15±1 LUFS / 真峰值≤-1dBTP', ok, detail))
    else:
        checks.append(('成片规格 ffprobe', False, '无 mp4（未渲染或只抽帧验证）'))
        checks.append(('响度 -15±1 LUFS / 真峰值≤-1dBTP', None, '跳过：无 mp4，未测响度'))
    try:
        root = out / 'frames'
        index = json.loads((root / 'index.json').read_text(encoding='utf-8'))
        built = json.loads((out / 'data.json').read_text(encoding='utf-8'))
        valid = (len(built['segs']) == len(spec['segments']) and index == frame_index(built, root))
        detail = '中点和尾帧索引匹配，仍需人工复核成片' if valid else '抽帧索引或图片与装配不匹配'
    except (OSError, ValueError, KeyError, TypeError, ZeroDivisionError) as error:
        valid, detail = False, str(error)
    checks.append(('抽帧检查图', valid, detail))
    return report_qc(spec, checks, warns)


def report_qc(spec, checks, warnings=()):
    lines = [f"# 质检报告 · {spec['episode']['id']}", '']
    if warnings:
        lines += ['## 配置提示（单列，不计入通过项）', ''] + ['- '+w for w in warnings] + ['', '## 检查项', '']
    for name, ok, detail in checks:
        mark = '✅' if ok else ('⏭' if ok is None else '❌')
        lines.append(f'- {mark} {name}：{detail}')
    failed = [c for c in checks if c[1] is False]
    skipped = [c for c in checks if c[1] is None]
    counted = len(checks) - len(skipped)
    lines += ['', f"结论：{counted - len(failed)}/{counted} 通过"
              + (f'，跳过 {len(skipped)} 项' if skipped else '')
              + ('，失败项见上，修完重跑 qc。' if failed else '，可交付审看。')]
    p = ep_dir(spec) / 'qc-report.md'
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    print('\n'.join(lines))
    print('报告:', p)
    return 1 if failed or skipped else 0


def main():
    ap = argparse.ArgumentParser(description='RSI 流水线')
    ap.add_argument('cmd', choices=['validate', 'tts', 'build', 'render', 'stills', 'qc'])
    ap.add_argument('spec')
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--no-realrun', action='store_true', help='qc 跳过隔离真跑')
    ap.add_argument('--hash-only', action='store_true', help='tts 只回填音频哈希不合成（旧集迁移）')
    ap.add_argument('--allow-legacy', action='store_true', help='build 允许缺音频哈希（未验证一致性）')
    args = ap.parse_args()
    spec = load_spec(args.spec)
    if args.cmd == 'validate':
        errs, warns = validate(spec)
        for e in errs:
            print('❌', e)
        for w in warns:
            print('⚠', w)
        print('校验通过' if not errs else f'{len(errs)} 个错误')
        return 1 if errs else 0
    if __package__:
        from . import production
    else:
        import production
    try:
        return production.execute(sys.modules[__name__], args, spec)
    except (OSError, KeyError, ValueError) as error:
        ap.error(str(error))


if __name__ == '__main__':
    sys.exit(main())
