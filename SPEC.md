# 课程规格 schema（spec）

格式选 **YAML**：旁白、讲义是长中文文本，YAML 多行/引号负担小，人和 agent 都好写好审；
脚本用 PyYAML 解析。实例：`specs/ep04-1.yaml`（由试点集口播稿+data.json 反推，已端到端验证）。

## 顶层字段

```yaml
episode:
  id: ep04-1              # 集号，与 episodes.md 一致
  book: 从零构建编程智能体（上册）
  chapter: 第4章
  section: '4.1'
  title: 把第 3 章留下的回单送回去
  header: 从零构建编程智能体 · 第4章 4.1 把回单送回去   # 画面顶栏
  source: taskflow/chapters/04-loop/zh/chapter.md §4.1  # 源稿位置
  mode: script            # script 离线脚本 / replay 回放 / live 真实调用
  goals: [目标1, 目标2, 目标3]
voice: {id: avocado_v2:MAI_03_zh_cn_033d776d, language: zh, speed: 80}  # 定版勿改
render: {fps: 30, gap: 0.4, width: 1920, height: 1080}   # gap=段间停顿秒
cover: {series: 从零构建编程智能体, episodeLabel: 第1章 1.1, headline: 已关闭为何还在待办, subtitle: Login timeout之谜, focus: T1 done}  # headline 8-14字/subtitle≤16字；stills 导出 cover.png+cover-320.png
segments: [ ... ]         # 见下
exercise: {question: 留题, answer: 答案}   # 答案只进讲义，不进画面
next_episode: 4.2 给每次请求记一轮
continuity:               # 必填，承前启后（照 episodes/continuity.md 台账填，validate 查五字段非空）
  prev_hook: 承接上一集哪个问题/留题开场（导读/首集写开场钩子）
  new_concepts: [本集首次引入的概念，逐个列]   # 非空列表
  prereq: [看本集前必须已会什么，须在前面集数出现过]  # 非空列表
  next_hook: 本集结尾抛给下一集的问题（须与下一集 prev_hook 对上）
  project_state: 本集贯穿项目长到哪一步（一句话，如「Edualc 能带历史追问，但还读不到本机文件」；开场须回收项目进度，照 course.yaml project.growth_line 填）
  opening: {subject: 主语（谁/什么，如 TaskFlow 任务）, scene: 场景（什么系统/在哪，如 待办清单）, question: 本集问题,
            where_we_are: 我们在哪（项目进度+本集在全课的位置）, this_episode: [这集做什么列表],
            new_terms: [{term: 新词, explain: 一句话解释}]}
  # 开场三段式：前4段内依次标 opening: where（我们在哪）/ todo（这集做什么列表）/ terms（新词先解释），缺一报错
  # 开场硬规则：段1大标题自带主语+场景（标题/副题/眉题须出现）、显示宽≤20单位禁止截断溢出
  # （模板自适应字号、qc 数值门）；旁白前180字约30秒先交代项目场景再抛问题
project_panorama:         # 导读集（section 0/章=导读）必填，贯穿项目全景；正文集不写
  final_demo: {description: 成品演示什么, segment: 段号}   # 该段须配 verify 真跑或 terminal.expected_output，真实输出不口头描述
  testbed: 实验台是什么、为什么用它（照 course.yaml project.testbed）
  growth_route: [章节成长路线逐条，照 course.yaml project.growth_line]
# 导读全景三段须落到实际段落：对应段加 panorama: final_demo|testbed|growth_route，validate 查三段齐全
intro_briefing:           # 导读集必填四件事，缺一 validate 报错；对应段标 briefing: <key>
  code_where: {description: 代码在哪里——仓库完整地址+目录结构（每章 start 跟做起点/end 对照答案）, segment: 段号}
  handout_where: {description: 讲义在哪里——docs/handouts 路径+怎么用（先开讲义再跟敲、检查点自查、留题答案只在讲义）, segment: 段号}
  project_what: 项目是什么——贯穿项目+实验台+成品演示（一句话指向 project_panorama 三段）
  how_we_teach: {description: 我们如何讲这个项目——一节一集、先真实运行再重演、讲重点不逐行、离线 script/replay/live 标注、检查点与留题、承前启后不跳跃, segment: 段号}
repo:                     # 必填，仓库五处硬规则的数据源
  url: https://github.com/airplanecraft/education-edualc.git
  chapter_dir: taskflow-source/ch04   # 本章目录（start/end 在其下）
publish:                  # 必填，投稿文案进 spec，不再流程外另写
  title: 《从零构建编程智能体》4.1 ...
  description: ...        # 必须含完整 clone 地址 repo.url 与 chapter_dir
  tags: [编程智能体, coding agent, AI Agent, Python, Claude Code, DeepSeek, 编程入门, 人工智能]  # 恰好8个
  pinned_comment: ...     # 必须含完整 repo.url 与 chapter_dir
```

## 段落字段（segments[]）

| 字段 | 必填 | 说明 |
|---|---|---|
| `num` | ✓ | 段号，从 1 连续 |
| `title` | ✓ | 段名（画面顶栏+讲义标题） |
| `narration` | ✓ | 旁白原文，逐字合成与烧录字幕；build 按标点切字幕条（单条≤36字/单行≤20字/1.2-4.5秒/≤8字每秒，拼接与旁白逐字一致）。建议 ≤420 字/段 |
| `scene` | ✓ | 画面，`type` + 该类型参数（见下） |
| `handout` | ✓ | 讲义本段正文（Markdown），与旁白同义、可更详 |
| `mode` | | 本段 script/replay/live，显示在顶栏 |
| `checkpoint` | | 跟做检查点，进讲义 ✅ 行 |
| `code_ref` | | `{path: 仓库相对路径, lines: [起,止]\|null}`；讲义自动嵌入仓库原文，qc 做 diff |
| `terminal` | | `{commands: [...], expected_output: ...}`，进讲义命令块 |
| `verify` | | `{workdir: 仓库相对目录, python: 代码, expect_contains: [...]}`；qc 隔离真跑并比对输出 |
| `panorama` | 导读必填三段 | `final_demo` 成品演示（须 verify/expected_output 真实输出）/ `testbed` 实验台介绍 / `growth_route` 章节成长路线 |
| `briefing` | 导读必填 | `code_where` 代码在哪里 / `handout_where` 讲义在哪里 / `how_we_teach` 如何讲这个项目（项目是什么由 panorama 三段承担） |

## 场景类型（scene.type，组件在 templates/src/scenes.tsx）

| type | 用途 | 关键参数 |
|---|---|---|
| `title` | 标题钩子 | kicker, headline, subline（`**强调**` 红字）, footer |
| `goals` | 本集目标卡 | items[{title,detail}], footer |
| `terminal` | 终端重演+计数器/报错页 | lines[{t,c,cmd}]（cmd=打字动画）, note, counters[{label,color,stages:[[进度,值]]}], sideNote, fontSize |
| `code` | 代码页逐行高亮 | title, lines[{t,c,note,noteColor,highlight}], notes[], fontSize |
| `diagram` | 图解两栏/消息流 | title, subtitle, rows[{tag,label,detail,color,emphasis}], coverLast（盖住末行提示）, footer |
| `compare` | 对比动画（对 vs 错） | left{title,subtitle,steps,midLabel,moreSteps,verdict}, right{title,subtitle,boxTitle,boxText,footer} |
| `summary` | 小结+留题卡 | items[], exercise, exerciseNote, next |

颜色名：green/orange/blue/yellow/red/purple/muted/text/line（或直接写 hex）。
新画面需求先看能否用现有类型参数化；确需新类型时往 scenes.tsx 加组件并在本表登记，
不要为单集在 spec 里塞 HTML。

## 写作约定

- 一集 10–14 段、旁白总长约 1500–2200 字（80% 语速 ≈ 7–11 分钟），讲慢讲细。
- 结构模板：标题钩子 → 本集目标 → 演示/讲解交替 → 小结留题。导读集必须讲清四件事（intro_briefing，
  缺一 validate 报错）：①代码在哪里（仓库地址+start/end 目录结构）②讲义在哪里（docs/handouts 路径+怎么用）
  ③项目是什么（贯穿项目全景三段：成品演示真实输出 → 实验台介绍 → 章节成长路线）
  ④我们如何讲这个项目（一节一集、先真实运行再重演、讲重点不逐行、离线 script/replay/live 标注、
  检查点与留题、承前启后）。观众看完导读能答四问：代码在哪、讲义在哪、造什么项目、这课怎么讲。
  每集开场回收 continuity.project_state（项目长到哪一步），不许只讲知识点不讲项目进度。
- 每段画面必须跟旁白同步推进；终端输出写真实运行结果，并配 `verify` 让 qc 复跑证明。
- 跟做卡点（start 空壳、目录要求等）写进对应段 handout 的醒目提示——见 lessons.md。
- 仓库五处自动生成/校验：讲义头部 clone 地址（write_handout）、视频底部常驻 footer（build 注入 repoFooter，字幕上方细条）、summary 尾卡大字仓库行
  （build 注入 scene.repoLine，模板渲染）、publish.description、publish.pinned_comment；
  validate 与 qc 均查，缺一不过。必须有 summary 尾卡场景。
- 音频哈希：tts 写 audio/segNN.hash（旁白+voice+speed），哈希未变跳过合成；
  build 校验哈希，改旁白未重跑 tts 直接报错。旧集迁移：`tts --hash-only` 回填
  （信任现有音频与旁白一致），或 `build --allow-legacy` 临时放行（打印警告）。

- 响度：render 后处理两遍 loudnorm 归一 -15±1 LUFS、True Peak≤-1.0dBTP（目标 TP=-1.5 防 AAC 编码过冲），qc 复测。
- 画面代码示意行（非仓库逐字）须在 scene.lines 行上声明 `transform: comment|omission|folding`，qc 代码来源覆盖 100%。
