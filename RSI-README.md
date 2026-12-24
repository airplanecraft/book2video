# RSI 视频生产系统

> 总入口：`RSI框架总纲.md`（输入→勘察→论证→生产→验收→发布→复盘六阶段、定版规格、独立性协议、角色清单、多课程并行规则、差距清单）。本文件是上册流水线操作说明。

把《从零构建编程智能体》每节源稿做成一集视频：**一份课程规格（spec）是唯一源头**，
旁白、字幕、Remotion 视频、同步讲义全部由它生成，改一处、全部重生成，保证同步一致。

## 架构

```
书源稿 (education-edualc/taskflow)          经验库 lessons.md（生产前必读）
        │ agent 读源稿写 spec                      │
        ▼                                          ▼
specs/<集号>.yaml ──validate──► tts 配音 ──► build ──► stills 抽帧看图
   （唯一源头）        校验      segNN.mp3    │  data.json/srt/讲义
                                              ▼
                                    render 全片 ──► qc 质检报告 ──► 交付用户审
                                              ▲
                          质量循环：代码隔离真跑比对 / 字幕旁白一致 /
                          讲义代码与仓库 diff / ffprobe / 抽帧查遮挡
```

三循环：**生产**（spec→三件套）、**质量**（qc 自动检查，失败列明，修 spec 重跑）、
**经验**（每集踩坑追加 lessons.md，下一集生产前必读）。观众反馈循环半自动：
用户提供 B站完播/评论数据后，结论也记入 lessons.md。

## 阶段0：新课程仓库先论证课程设计
课程整体与子章节必须承前启后、不能跳跃。新仓库进来不直接逐集生产：
课程架构师（roles/course-architect.md）读全貌出课程地图+衔接台账
（episodes/course-design.md、episodes/continuity.md：每集
prev_hook/new_concepts/prereq/next_hook/open_loops），论证组三方
（roles/course-critic.md：学员路径走查跳跃、讲师查顺序与钩子回收、
技术专家查概念依赖与代码累积）提异议、架构师答辩，≤5 轮（无否决级异议即提前结束），
异议与裁决原文落盘；地图经用户确认后才进逐集生产。
已开工课程按章补台账，新章开工前过一轮衔接论证。

## 一集从源稿到三件套

前置：读 `lessons.md`；读源稿小节（位置见 `episodes.md`）；按 `SPEC.md` 写 spec。
口播稿写作是 agent 的活（系统不自动写内容），写完用户可审。

```bash
cd .
python3 scripts/rsi.py validate specs/ep01-1.yaml   # 1 校验 spec（字段/场景/代码引用）
python3 scripts/rsi.py tts      specs/ep01-1.yaml   # 2 配音（本地 tts CLI，定版声音 80% 语速）
python3 scripts/rsi.py build    specs/ep01-1.yaml   # 3 生成 data.json + 字幕 srt + 同步讲义
python3 scripts/rsi.py stills   specs/ep01-1.yaml   # 4 每段抽一帧，agent 看图查遮挡/溢出
python3 scripts/rsi.py render   specs/ep01-1.yaml   # 5 全片渲染 mp4（1920×1080 烧录字幕）
python3 scripts/rsi.py qc       specs/ep01-1.yaml   # 6 质检报告 episodes/<id>/qc-report.md
# 旧集迁移: tts --hash-only 回填音频哈希；build --allow-legacy 临时放行缺哈希
# build/stills/render/qc 内置文件锁（.rsi.lock，RSI_LOCK_TIMEOUT 秒超时），防并行串集；
# render 前校验 templates 装配集号与 spec 一致，不一致拒绝渲染。
```

产物在 `episodes/<集号>/`：`<id>.mp4`、`<id>.srt`、`<id>-同步讲义.md`、
`audio/segNN.mp3`、`frames/`、`data.json`、`qc-report.md`。
qc 全绿 + 抽帧看过，才交付用户审；交付后更新 `episodes.md` 状态、把新坑追加 `lessons.md`。

## 目录约定

| 路径 | 内容 |
|---|---|
| `specs/` | 每集一份 YAML 规格（格式见 SPEC.md） |
| `templates/` | Remotion 工程 + 数据驱动场景组件库 `src/scenes.tsx`；`src/data.json` 与 `public/audio/` 由 build 装配，勿手改 |
| `scripts/rsi.py` | 流水线 CLI（validate/tts/build/stills/render/qc） |
| `episodes/<集号>/` | 每集产物 |
| `episodes.md` | 50 集清单与状态 |
| `lessons.md` | 经验库 |
| `SPEC.md` | 课程规格 schema |

`templates/node_modules` 是指向试点工程的软链（Remotion 4.0.551 已装、浏览器组件已下载、
remotion.media 已 Always allow）。若软链失效，在 templates 里 `npm install` 重装。

## 边界（硬规则）

- **不自行决定课程内容**：spec 的旁白/讲法由 agent 按源稿写、用户审；系统只生产与检查。
- **不自行发布**：产物只交付用户，不上传任何平台。
- **真实性**：代码从仓库 `code_ref` 取原文；终端输出必须先隔离真跑（qc 的 verify）再重演；
  script/replay/live 标注写进 spec 并显示在画面与讲义；离线演示明示，不冒充真实调用。
- **仓库代码只隔离运行**：一律经 `<sandbox-runner>`（只读输入、无网络），
  不直接在本机执行，不改仓库源稿。
- **配音接口**：`tts` 子命令调本地 `<tts-cli>` CLI（spoken_audio skill 的工具），
  定版声音 `avocado_v2:MAI_03_zh_cn_033d776d`、中文、80% 语速，写在 spec 的 `voice` 字段。
  脚本可直接调，无需 agent 工具中转；`--dry-run` 只打印命令。

## v2 多 agent（2026-12-24 起）
生产与验收分离：编剧+代码验证 agent 生产，四角度独立验收，复盘更新 lessons/qc。
角色 prompt 在 `roles/`（coordinator/writer/code-verifier/accept-*/retro），
派活 brief 用 coordinator.md 固定模板，禁止写入编剧意图。
**两段验收**：渲染前学生/讲师/技术验 spec+讲义+stills（学生 agent 输入隔离、
只给 srt+讲义+仓库路径、隔离真跟做），通过才 render；渲染后视频制作验成片。
报告原文落盘 `episodes/<id>/acceptance.md`，协调者只引用不改写；
复验上限 2 轮，超限升级用户；冲突裁决：技术正确>学生跟做>讲师完整>视频表现，
时长冲突优先学生。详见 `RSI-v2-多agent设计.md`。
每集仓库五处（讲义头部/视频底部footer/尾卡/简介/置顶）由 spec repo+publish 自动生成并经
validate/qc 校验，缺一不过。
