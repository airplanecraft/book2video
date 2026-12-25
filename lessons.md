# 经验库 lessons

规则：**每集生产前必读本文件；每集交付后把新踩的坑追加到末尾**（日期+集号+现象+对策）。
qc 查不出的（画面遮挡、跟做卡点、讲法问题）靠这里防复发。

## 试点集 ep04-1（2026-12-24）

1. **start 空壳跟做卡点**：ch04/start 的 scripted 是未实现空壳，观众照视频敲到中段直接
   NotImplementedError。对策：写 spec 前先 diff start/end，凡观众要敲的函数在 start 里是空壳的，
   讲义对应段加暂停提示+完整代码（code_ref 指 end），画面旁白也要提醒。已落 ep04-1 段08 handout。
2. **图解遮罩重叠**：图 4.1「盖住回单」半透明遮罩与底层文字重叠看不清。对策：遮罩必须不透明
   （diagram 组件 coverLast 已用实色 BG）。抽帧必看遮罩出现后的帧，不只看段中点。
3. **字幕条裁切注释**：段11 底部黄字注释被两行字幕条裁掉。对策：画面内容区 bottom 已预留
   132px 字幕带；terminal 的 note 定位 bottom:76 且带底衬。新增底部元素先想字幕带。
4. **留白密度**：标题段、报错段下半部留白多。对策：内容少的段加 footer/注释/计数器填充，
   或缩短该段旁白；抽帧时逐段看密度，不合格改 spec 画面参数重抽。
5. **remotion.media 审批**：Remotion 首次渲染要下载无头浏览器，系统弹外连审批卡，
   用户已点 Always allow，后续不再弹。若换机器/重装 node_modules 需重新批准，先跟用户说明
   是下载组件、不上传数据，别让用户误以为访问网站做视频。
6. **计数器阶段时机**：terminal counters 的 stages 按段进度切值，要与旁白讲到该数字的时刻对齐；
   试点段09 中点帧计数已变 3 而 append 还在打字，属可接受但新集写 stages 时按旁白句序估进度。
7. **字幕分句**：旁白按 。？！； 分句、按字数比例分配时长。长句字幕停留久但单条过长；
   写旁白时主动断句，一句一个意思，英文词（append/scripted）发音以试听为准。
8. **代码不从 PDF 抠**：长行折行+弯箭头必错。代码一律 code_ref 指仓库原文，讲义自动嵌入，qc diff。
9. **源稿取 taskflow 版**：仓库根 chapters/ 只有 1–4 章试读稿，完整 14 章在
   taskflow/chapters/，代码在 taskflow-source/。别拿错。

## 导读集 ep00（2026-12-24）

10. **diagram 行数上限**：5 行 diagram 底部被字幕带裁切（段4 初版）。对策：diagram 最多 4 行，
    内容多就合并行；label 列很窄，label 控制在 8 字内，长说明放 detail。
11. **goals 组件标题写死「本集目标」**：拿 goals 画路线图会标题错位。对策：非目标类清单用 diagram，
    goals 只用于本集目标段。
12. **导读无源稿的核实法**：章节名/阶段划分以 taskflow/chapters/*/chapter.yaml 标题 + taskflow-source/README.md
    为准，不凭印象编；环境演示（python --version）隔离真跑记录真实版本，verify 只断言大版本段（Python 3.12）
    避免小版本变化误报。

## 第1章 ep01-1~4（2026-12-24）

13. **diagram label 上限5字**（修正第10条「8字」）：label列宽220px字号40，6字即折行；长说明移detail。顶栏header宜≤24字、段名≤6字，带mode标注更短，否则折行。
14. **尾帧必查**：goals footer/summary next/diagram footer段尾才淡入，中点帧看不见遮挡。用ffmpeg抽每段92-96%尾帧复查。goals 3项不加footer；summary 3项+留题不加next。terminal≥13行不加note（与末行重叠）；code 10行+notes必溢出，画面只展示函数体、全文进讲义。terminal sideNote无counters时不渲染，改用note。compare左栏verdict绿、右栏红，错误方案放左栏时verdict写正向结论（如「揭穿成功」）。
15. **并行生产同锁**：build写共享templates/data.json与public/audio，build+stills、build+render必须整段同一把flock；qc的_verify目录也共享，建议qc进锁（但flock非公平，排队可能久）。渲染约15-25分钟/集，长渲染background启动并重定向render.log；遇SIGTERM/重启重跑build+render即可。
16. **YAML坑**：handout/checkpoint含「冒号+空格」终端输出（如 Matches: T1）须整体加引号，否则解析失败。
17. **字数校准**：旁白约4.8字/秒，2400-2600字≈8.5-9分钟；1900字≈7.2分钟。
18. **ch01 start=end**：无空壳，bug故意保留；讲义须明示「不要改search.py/只改数据一个词」，并写清书中路径ch01/start与git路径taskflow-source/ch01/start映射。改数据实验verify在沙箱copytree副本真跑，不碰仓库，路径用os.getcwd()不用expanduser。
19. **讲义mode_note不准**：rsi.py把script写死「用scripted扮演模型」，第1章是stand-in替身/无模型，会误导。待改系统为中性离线说明后重build各集讲义（不影响成片）；此前各集靠旁白/讲义正文显式澄清。
20. **第19条已修（2026-12-24晚）**：rsi.py mode_note 改中性离线说明，ep00/ep01-1~4讲义头部同步修正；ep04-1确用scripted保留。第2章开拍预检见 episodes/ch02-开拍预检.md（5集空壳分布与跟做坑）。
- 20. 每集必须带 git 仓库地址+本章路径（讲义头部/视频尾卡/简介/置顶评论），缺一验收否决；v1 只有导读讲义有、第1章全缺，用户 2026-12-24 指出。RSI 已升级多 agent v2：编剧/代码验证生产，四角度（学生/讲师/技术专家/视频制作）独立验收，见 RSI-v2-多agent设计.md。
21. **配色定版（2026-12-24用户选定A浅色米白）**：BG #f7f3ea、PANEL #ffffff、LINE #e3d9c6、TXT #1f2937、MUT #6b7280、橙 #b45309，语义色按浅底加深（绿#15803d/蓝#1d4ed8/黄#a16207/红#b91c1c/紫#7e22ce）；终端与代码面板改浅底 #fffdf7，字幕层保持深底白字。第2章起新集用新配色，已发布5集不重做。
22. **字幕切分+响度归一（2026-12-24重做）**：整句字幕最长72字、响度-21.6LUFS为系统性红。build现按标点切条（≤36字/行≤20/1.2-4.5s/≤8字每秒，过短尾条与前条均衡重切）；render后两遍loudnorm归一-15LUFS，TP目标设-1.5（设-1.0经AAC编码过冲到-0.77/-0.95仍红）。封面进spec.cover，stills导出cover.png+320缩略图，qc查封面/对比度/字幕时长。

23. **导读没讲贯穿项目（2026-12-25用户指出）**：ep00 只讲四件套/适合谁/装环境，
    没讲贯穿全书的项目 Edualc+TaskFlow 实验台，观众不知道造什么、为什么跟50集。
    对策已进框架硬规则：course.yaml `project` 五字段（阶段0勘察识别）、导读四件事
    intro_briefing（代码在哪里/讲义在哪里/项目是什么/如何讲）+ project_panorama 三段
    （成品演示真实输出/实验台/成长路线）validate 缺一报错、每集 continuity.project_state
    开场回收项目进度、学生验收导读查四问能答。ep00 标记需重做加全景段。

24. **开场标题没主语被截断（2026-12-25用户截图）**：1.1 大标题「已关闭，为什么还在待办里？」
    截断且没主语，观众不知道什么已关闭、待办是什么。对策进硬规则：continuity.opening
    （subject/scene/question）必填，段1标题/副题/眉题须出现主语与系统名，显示宽≤20单位、
    TitleScene 自适应字号、qc 查溢出，旁白前180字先交代项目场景再抛问题，学生验收查
    开场能否复述本集问题。ep01-1 标记需改开场（旁白须点名 TaskFlow 待办场景）；
    ep00/ep01-2~4/ep02-1~5/ep04-1 标题已补主语，成片重渲时生效。

25. **开场三段式（2026-12-25用户决定删10集先只做1.1试点）**：每集开场固定三段——
    ①我们在哪（项目进度+本集位置）②这集做什么（列表）③新词先解释（逐个一句话后再使用）；
    continuity.opening 增 where_we_are/this_episode/new_terms，前4段标 opening: where/todo/terms，
    validate 缺一报错、学生验收查三段能复述。ep01-1 先重做试点等用户审，其余集待逐集重做。
