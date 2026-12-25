// RSI 模板库：数据驱动场景组件。新一集只换 spec 数据，不重写场景代码。
// 场景类型与 spec 的 scene.type 一一对应，见 ../../SPEC.md。
import React from 'react';
import {AbsoluteFill, Audio, Sequence, staticFile, useCurrentFrame, interpolate} from 'remotion';

// MUT 对比度（WCAG 相对亮度公式实算）：#5b6472 在 BG #f7f3ea 上 5.40:1、白面板 5.98:1，均 ≥4.5:1；
// 旧值 #6b7280 在 BG 上仅 4.37:1 不达标（P0-8 加深，勿改回）。
export const BG = '#f7f3ea', PANEL = '#ffffff', LINE = '#e3d9c6', TXT = '#1f2937', MUT = '#5b6472';
export const GREEN = '#15803d', ORANGE = '#b45309', BLUE = '#1d4ed8', YEL = '#975d06', RED = '#b91c1c', PUR = '#7e22ce';
export const FONT = '"Noto Sans CJK SC","PingFang SC","Microsoft YaHei",sans-serif';
export const MONO = '"Noto Sans Mono CJK SC",Consolas,monospace';
export const COLORS: Record<string, string> = {green: GREEN, orange: ORANGE, blue: BLUE, yellow: YEL, red: RED, purple: PUR, muted: MUT, text: TXT, line: LINE};
const col = (c?: string) => (c ? COLORS[c] || c : undefined);

export type Sub = {text: string; start: number; end: number};
export type Seg = {
  num: number; title: string; narration: string; duration: number; frames: number;
  subs: Sub[]; scene: any; mode?: string;
};
export type EpisodeData = {
  fps: number; gap: number; totalFrames: number;
  episode: {id: string; chapter: string; section: string; title: string; header: string};
  repoFooter?: string;
  segs: Seg[];
};

const fade = (p: number, a: number, b: number) =>
  interpolate(p, [a, b], [0, 1], {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'});

export const Header: React.FC<{data: EpisodeData; seg: Seg}> = ({data, seg}) => (
  <div style={{position: 'absolute', top: 0, left: 0, right: 0, height: 92, background: PANEL, borderBottom: `2px solid ${LINE}`, display: 'flex', alignItems: 'center', padding: '0 56px', fontFamily: FONT}}>
    <div style={{display: 'flex', gap: 14, marginRight: 36}}>{[RED, YEL, GREEN].map((c) => <div key={c} style={{width: 26, height: 26, borderRadius: 13, background: c}} />)}</div>
    <div style={{fontSize: 38, fontWeight: 700, color: TXT}}>{data.episode.header}</div>
    <div style={{marginLeft: 'auto', fontSize: 30, color: MUT}}>段 {seg.num} / {data.segs.length} · {seg.title}{seg.mode ? ` · ${seg.mode}` : ''}</div>
  </div>
);

export const SubtitleLayer: React.FC<{seg: Seg; p: number; gap: number; repoFooter?: string}> = ({seg, p, gap, repoFooter}) => {
  const t = p * (seg.duration + gap);
  const sub = seg.subs.find((s) => t >= s.start && t < s.end) || seg.subs[seg.subs.length - 1];
  return (
    <div style={{position: 'absolute', left: 0, right: 0, bottom: 0, minHeight: 132, background: 'rgba(0,0,0,0.82)', display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center', padding: '10px 120px 8px', boxSizing: 'border-box'}}>
      <div style={{fontFamily: FONT, fontSize: 44, fontWeight: 700, color: '#fff', textAlign: 'center', lineHeight: 1.3, whiteSpace: 'pre-line', textShadow: '2px 2px 4px #000'}}>{sub ? sub.text : ''}</div>
      {repoFooter && <div style={{fontFamily: MONO, fontSize: 25, color: '#d6cdb8', marginTop: 4}}>代码仓库&nbsp;<span style={{color: '#7ee2a8'}}>{repoFooter}</span></div>}
    </div>
  );
};

const Wrap: React.FC<{children: React.ReactNode}> = ({children}) => (
  <div style={{position: 'absolute', top: 92, left: 0, right: 0, bottom: 176, padding: '44px 80px', boxSizing: 'border-box', fontFamily: FONT, color: TXT}}>{children}</div>
);

// scene.type = title {kicker, headline, subline(可含 **强调**), footer}
const rich = (s: string) => s.split('**').map((x, i) => i % 2 ? <span key={i} style={{color: RED, fontWeight: 700}}>{x}</span> : <span key={i}>{x}</span>);
export const TitleScene: React.FC<{p: number; scene: any}> = ({p, scene}) => (
  <Wrap><div style={{height: '100%', display: 'flex', flexDirection: 'column', justifyContent: 'center', alignItems: 'center', textAlign: 'center'}}>
    <div style={{fontSize: 44, color: ORANGE, fontWeight: 700, opacity: fade(p, 0, 0.08)}}>{scene.kicker}</div>
    {/* 开场大标题自适应字号：按显示宽（CJK=1/ASCII=0.55）收缩，禁止截断溢出（2026-12-25） */}
    <div style={{fontSize: Math.min(118, Math.floor(1760 / Math.max(1, [...(scene.headline || '')].reduce((a: number, c: string) => a + (c === ' ' ? 0 : c.charCodeAt(0) > 127 ? 1 : 0.55), 0)))), fontWeight: 900, margin: '36px 0', maxWidth: '100%', overflowWrap: 'break-word', lineHeight: 1.25, opacity: fade(p, 0.1, 0.25)}}>{scene.headline}</div>
    {scene.subline && <div style={{fontSize: 46, color: MUT, opacity: fade(p, 0.45, 0.6)}}>{rich(scene.subline)}</div>}
    {scene.footer && <div style={{marginTop: 56, fontSize: 40, background: PANEL, border: `2px solid ${LINE}`, borderRadius: 18, padding: '22px 44px', opacity: fade(p, 0.75, 0.9)}}>{scene.footer}</div>}
  </div></Wrap>
);

// scene.type = goals {items:[{title, detail}], footer}
export const GoalsScene: React.FC<{p: number; scene: any}> = ({p, scene}) => (
  <Wrap><div style={{fontSize: 64, fontWeight: 900, marginBottom: 44}}>{scene.heading || '本集目标'}</div>
    {scene.items.map((it: any, i: number) => (
      <div key={i} style={{display: 'flex', gap: 32, alignItems: 'center', background: PANEL, border: `2px solid ${LINE}`, borderRadius: 20, padding: '30px 40px', marginBottom: 28, opacity: fade(p, 0.08 + i * 0.22, 0.2 + i * 0.22)}}>
        <div style={{fontSize: 64, fontWeight: 900, color: ORANGE, width: 70}}>{i + 1}</div>
        <div><div style={{fontSize: 48, fontWeight: 700}}>{it.title}</div>{it.detail && <div style={{fontSize: 36, color: MUT, marginTop: 8}}>{it.detail}</div>}</div>
      </div>))}
    {scene.footer && <div style={{fontSize: 36, color: YEL, opacity: fade(p, 0.8, 0.92)}}>{scene.footer}</div>}
  </Wrap>
);

type TLine = {t: string; c?: string; cmd?: boolean};
// scene.type = terminal {lines:[{t,c,cmd}], note, counters:[{label,stages:[[untilProgress,value],...],color}], sideNote}
export const TerminalScene: React.FC<{p: number; scene: any}> = ({p, scene}) => {
  const lines: TLine[] = scene.lines;
  const n = lines.length;
  const counterVal = (ct: any) => { for (const [until, v] of ct.stages) if (p < until) return v; return ct.stages[ct.stages.length - 1][1]; };
  return (
    <Wrap><div style={{display: 'flex', gap: 36, height: '100%'}}>
      <div style={{flex: 1, background: '#fffdf7', border: `2px solid ${LINE}`, borderRadius: 20, padding: '36px 44px', fontFamily: MONO, overflow: 'hidden'}}>
        {lines.map((l, i) => {
          const a = i / n, b = (i + 1) / n;
          if (p < a) return null;
          let text = l.t;
          if (l.cmd) { const chars = Math.floor(fade(p, a, a + (b - a) * 0.75) * l.t.length); text = l.t.slice(0, chars) + (p < b ? '▌' : ''); }
          return <div key={i} style={{fontSize: scene.fontSize || 36, lineHeight: 1.55, color: col(l.c) || TXT, whiteSpace: 'pre-wrap', wordBreak: 'break-all'}}>{text}</div>;
        })}
      </div>
      {scene.counters && (
        <div style={{width: 400, display: 'flex', flexDirection: 'column', gap: 28}}>
          {scene.counters.map((ct: any, i: number) => (
            <div key={i} style={{background: PANEL, border: `2px solid ${LINE}`, borderRadius: 20, padding: 34, textAlign: 'center'}}>
              <div style={{fontSize: 34, color: MUT}}>{ct.label}</div>
              <div style={{fontSize: 110, fontWeight: 900, color: col(ct.color) || BLUE}}>{counterVal(ct)}</div>
            </div>))}
          {scene.sideNote && <div style={{fontSize: 32, color: YEL, lineHeight: 1.5, whiteSpace: 'pre-line'}}>{scene.sideNote}</div>}
        </div>)}
      {scene.note && <div style={{position: 'absolute', left: 80, bottom: 76, fontSize: 34, color: YEL, background: 'rgba(255,253,247,0.95)', padding: '6px 16px', borderRadius: 10}}>{scene.note}</div>}
    </div></Wrap>
  );
};

// scene.type = code {title, lines:[{t,c,note,noteColor,highlight}], notes:[], fontSize}
export const CodeScene: React.FC<{p: number; scene: any}> = ({p, scene}) => {
  const lines = scene.lines; const n = lines.length;
  const active = Math.min(n - 1, Math.floor(p * n));
  return (
    <Wrap><div style={{fontSize: 52, fontWeight: 900, marginBottom: 30}}>{scene.title}</div>
      <div style={{background: '#fffdf7', border: `2px solid ${LINE}`, borderRadius: 20, padding: '34px 48px', fontFamily: MONO}}>
        {lines.map((l: any, i: number) => (
          <div key={i} style={{fontSize: scene.fontSize || 40, lineHeight: 1.6, whiteSpace: 'pre', color: col(l.c) || TXT, opacity: p >= i / n ? 1 : 0.14, background: (l.highlight && p > 0.2) || i === active ? 'rgba(180,83,9,0.14)' : 'transparent', borderRadius: 8, padding: '0 14px', marginLeft: -14}}>
            {l.t}{l.note && <span style={{fontFamily: FONT, fontSize: 34, color: col(l.noteColor) || ORANGE, opacity: fade(p, 0.3, 0.5)}}>  {l.note}</span>}
          </div>))}
      </div>
      {scene.notes && <div style={{marginTop: 28}}>{scene.notes.map((x: string, i: number) => (
        <div key={i} style={{fontSize: 37, color: YEL, lineHeight: 1.5, opacity: fade(p, 0.55 + i * 0.15, 0.68 + i * 0.15)}}>{x}</div>))}</div>}
    </Wrap>
  );
};

// scene.type = diagram {title, subtitle, rows:[{tag,label,detail,color,emphasis}], coverLast(盖住最后一行的提示), footer}
export const DiagramScene: React.FC<{p: number; scene: any}> = ({p, scene}) => {
  const cover = fade(p, 0.62, 0.72);
  return (
    <Wrap><div style={{fontSize: 52, fontWeight: 900, marginBottom: 14}}>{scene.title}</div>
      {scene.subtitle && <div style={{fontSize: 34, color: MUT, marginBottom: 30}}>{scene.subtitle}</div>}
      {scene.rows.map((r: any, i: number) => (
        <div key={i} style={{position: 'relative', display: 'flex', gap: 28, alignItems: 'center', background: PANEL, border: `2px solid ${r.emphasis ? ORANGE : LINE}`, borderRadius: 18, padding: '24px 36px', marginBottom: 22, opacity: fade(p, 0.06 + i * 0.16, 0.16 + i * 0.16)}}>
          <div style={{fontFamily: MONO, fontSize: 36, fontWeight: 700, color: col(r.color) || BLUE, width: 230}}>{r.tag}</div>
          <div style={{fontSize: 40, fontWeight: 700, width: 220}}>{r.label}</div>
          <div style={{fontSize: 36, color: MUT, fontFamily: MONO}}>{r.detail}</div>
          {scene.coverLast && i === scene.rows.length - 1 && cover > 0 && (
            <div style={{position: 'absolute', inset: 0, background: BG, borderRadius: 18, display: 'flex', alignItems: 'center', justifyContent: 'center', fontSize: 42, fontWeight: 700, color: RED, opacity: cover}}>{scene.coverLast}</div>)}
        </div>))}
      {scene.footer && <div style={{fontSize: 38, color: YEL, opacity: fade(p, 0.85, 0.95)}}>{scene.footer}</div>}
    </Wrap>
  );
};

// scene.type = compare {left:{title,subtitle,steps:[{label,color}],midLabel,moreSteps,verdict}, right:{title,subtitle,boxTitle,boxText,footer}}
export const CompareScene: React.FC<{p: number; scene: any}> = ({p, scene}) => {
  const box = (label: string, color: string, op = 1) => (
    <div style={{background: PANEL, border: `3px solid ${col(color) || LINE}`, borderRadius: 16, padding: '20px 30px', fontSize: 38, fontWeight: 700, opacity: op, textAlign: 'center'}}>{label}</div>);
  const L = scene.left, R = scene.right;
  return (
    <Wrap><div style={{display: 'flex', gap: 48}}>
      <div style={{flex: 1}}>
        <div style={{fontSize: 54, fontWeight: 900, color: BLUE}}>{L.title}</div>
        <div style={{fontSize: 36, color: MUT, margin: '14px 0 30px'}}>{L.subtitle}</div>
        <div style={{display: 'flex', flexDirection: 'column', gap: 18}}>{L.steps.map((s: any, i: number) => <React.Fragment key={i}>{box(s.label, s.color, fade(p, 0.05 + i * 0.12, 0.18 + i * 0.12))}</React.Fragment>)}</div>
        {L.midLabel && <div style={{fontSize: 36, color: MUT, margin: '30px 0 18px', opacity: fade(p, 0.3, 0.42)}}>{L.midLabel}</div>}
        {L.moreSteps && <div style={{display: 'flex', flexDirection: 'column', gap: 18}}>{L.moreSteps.map((s: any, i: number) => <React.Fragment key={i}>{box(s.label, s.color, fade(p, 0.4 + i * 0.1, 0.52 + i * 0.1))}</React.Fragment>)}</div>}
        {L.verdict && <div style={{fontSize: 38, color: GREEN, fontWeight: 700, marginTop: 28, opacity: fade(p, 0.62, 0.74)}}>{L.verdict}</div>}
      </div>
      <div style={{flex: 1, opacity: fade(p, 0.68, 0.8)}}>
        <div style={{fontSize: 54, fontWeight: 900, color: RED}}>{R.title}</div>
        <div style={{fontSize: 36, color: MUT, margin: '14px 0 30px'}}>{R.subtitle}</div>
        <div style={{border: `3px dashed ${RED}`, borderRadius: 20, padding: 28}}>
          <div style={{fontFamily: MONO, fontSize: 38, color: RED, marginBottom: 18}}>{R.boxTitle}</div>
          <div style={{fontSize: 37, lineHeight: 1.55}}>{R.boxText}</div>
        </div>
        {R.footer && <div style={{fontSize: 39, color: YEL, fontWeight: 700, marginTop: 34, whiteSpace: 'pre-line', opacity: fade(p, 0.85, 0.95)}}>{R.footer}</div>}
      </div>
    </div></Wrap>
  );
};

// scene.type = summary {items:[], exercise, exerciseNote, next}
export const SummaryScene: React.FC<{p: number; scene: any}> = ({p, scene}) => (
  <Wrap><div style={{fontSize: 52, fontWeight: 900, marginBottom: 20}}>{scene.heading || '小结'}</div>
    {scene.items.map((x: string, i: number) => (
      <div key={i} style={{display: 'flex', gap: 28, background: PANEL, border: `2px solid ${LINE}`, borderRadius: 18, padding: '16px 32px', marginBottom: 14, opacity: fade(p, 0.05 + i * 0.16, 0.16 + i * 0.16)}}>
        <div style={{fontSize: 44, fontWeight: 900, color: ORANGE}}>{i + 1}</div>
        <div style={{fontSize: 38, lineHeight: 1.35}}>{x}</div>
      </div>))}
    {scene.exercise && (
      <div style={{background: 'rgba(180,83,9,0.10)', border: `2px solid ${ORANGE}`, borderRadius: 18, padding: '16px 32px', opacity: fade(p, 0.55, 0.68)}}>
        <div style={{fontSize: 38, fontWeight: 700}}>留题：{scene.exercise}</div>
        {scene.exerciseNote && <div style={{fontSize: 32, color: MUT, marginTop: 6}}>{scene.exerciseNote}</div>}
      </div>)}
    {scene.next && <div style={{fontSize: 36, color: BLUE, marginTop: 18, opacity: fade(p, 0.78, 0.9)}}>{scene.next}</div>}
    {scene.repoLine && <div style={{fontFamily: MONO, fontSize: 28, color: GREEN, marginTop: 16, background: PANEL, border: `2px solid ${LINE}`, borderRadius: 14, padding: '12px 24px', wordBreak: 'break-all', opacity: fade(p, 0.82, 0.94)}}>{scene.repoLine}</div>}
  </Wrap>
);

// scene.type = cover {series, episodeLabel, headline(主标题8-14字), subtitle(副标题≤16字), focus(焦点词/符号)}
// 专用封面场景（P0-8）：只作封面静帧导出（1920×1080），不作正片段——
// 全幅覆盖 Header/字幕层（zIndex 20），任意帧都是完整封面（不依赖动画进度 p）。
// 安全区：B站封面按 16:10 中心裁切（1920 宽只保留中间 1728px），
// 故关键文字全部落在 x∈[160,1760]；右下角 x>1400,y>880 为时长角标避让区，不放字。
// 字数约束由 spec/验收把关（主标题8-14字、副标题≤16字），组件不静默截断。
// 导出后用 scripts/cover.py thumb 生成 320px 缩略图验收可读性。
export const CoverScene: React.FC<{p: number; scene: any}> = ({scene}) => (
  <div style={{position: 'absolute', inset: 0, zIndex: 20, background: BG, fontFamily: FONT, color: TXT, boxSizing: 'border-box', padding: '96px 160px'}}>
    <div style={{display: 'flex', alignItems: 'center', gap: 28}}>
      <div style={{fontSize: 40, fontWeight: 700, color: '#fff', background: ORANGE, borderRadius: 999, padding: '12px 36px'}}>{scene.series}</div>
      {scene.episodeLabel && <div style={{fontSize: 40, fontWeight: 700, color: MUT}}>{scene.episodeLabel}</div>}
    </div>
    <div style={{display: 'flex', alignItems: 'center', gap: 64, marginTop: 72}}>
      <div style={{flex: 1, minWidth: 0}}>
        <div style={{fontSize: (scene.headline || '').length > 10 ? 128 : 152, fontWeight: 900, lineHeight: 1.18, wordBreak: 'break-word'}}>{scene.headline}</div>
        <div style={{width: 180, height: 14, background: ORANGE, borderRadius: 7, margin: '48px 0 40px'}} />
        {scene.subtitle && <div style={{fontSize: 58, fontWeight: 700, color: MUT, lineHeight: 1.35}}>{scene.subtitle}</div>}
      </div>
      {scene.focus && (
        <div style={{width: 420, height: 420, flexShrink: 0, background: PANEL, border: `4px solid ${ORANGE}`, borderRadius: 36, display: 'flex', alignItems: 'center', justifyContent: 'center', textAlign: 'center', padding: 36, boxSizing: 'border-box'}}>
          <div style={{fontFamily: MONO, fontSize: (scene.focus || '').length > 6 ? 60 : 84, fontWeight: 900, color: ORANGE, lineHeight: 1.25, wordBreak: 'break-all'}}>{scene.focus}</div>
        </div>)}
    </div>
    {/* 右下角避让区：不放任何文字/焦点，给 B站时长角标留空 */}
  </div>
);

const SCENES: Record<string, React.FC<{p: number; scene: any}>> = {
  title: TitleScene, goals: GoalsScene, terminal: TerminalScene, code: CodeScene,
  diagram: DiagramScene, compare: CompareScene, summary: SummaryScene, cover: CoverScene,
};

export const Scene: React.FC<{data: EpisodeData; seg: Seg}> = ({data, seg}) => {
  const frame = useCurrentFrame();
  const p = frame / seg.frames;
  const Comp = SCENES[seg.scene.type] || TitleScene;
  return (
    <AbsoluteFill style={{background: BG}}>
      <Header data={data} seg={seg} />
      <Comp p={p} scene={seg.scene} />
      <SubtitleLayer seg={seg} p={p} gap={data.gap} repoFooter={data.repoFooter} />
      <Audio src={staticFile(`audio/seg${String(seg.num).padStart(2, '0')}.mp3`)} />
    </AbsoluteFill>
  );
};

export const Episode: React.FC<{data: EpisodeData}> = ({data}) => {
  let from = 0;
  return (
    <AbsoluteFill style={{background: BG}}>
      {data.segs.map((seg) => {
        const el = <Sequence key={seg.num} from={from} durationInFrames={seg.frames}><Scene data={data} seg={seg} /></Sequence>;
        from += seg.frames;
        return el;
      })}
    </AbsoluteFill>
  );
};
