# book2video

给一个课程仓库（书的源稿 + 代码），用多 agent 论证课程设计，生产成套视频课程：
视频、字幕、同步讲义、投稿文案一并产出，验收后发布。本地 Remotion 渲染，不用视频模型。

## 六阶段流程

0. **仓库勘察**：结构、语言、代码路线（script/replay/live）、离线可跑性、风险清单
1. **课程设计论证**：架构师出课程地图 + 衔接台账，学员/讲师/技术三方论证（≤5 轮），用户确认地图
2. **逐集生产**：代码验证隔离真跑 → 编剧写 spec → 配音/字幕/讲义/画面一次生成
3. **两段验收**：渲染前学生/讲师/技术，渲染后视频制作；否决改稿复验（≤2 轮）
4. **发布**：文案用户确认 → 投稿 → 置顶仓库评论 → 合集 → 状态回写
5. **复盘进化**：坑进 lessons，能自动化的进 qc，观众数据回流

每个角色是独立 subagent：输入白名单、生产与验收永不同一 agent、报告原文落盘。
详见 [RSI框架总纲.md](RSI框架总纲.md)。

## 角色

协调者、仓库勘察、课程架构师、论证三方（学员路径/讲师/技术专家）、
代码验证、编剧、验收四方（学生/讲师/技术专家/视频制作）、发布、复盘。
定义在 `roles/`，每份含输入清单、禁止项、输出格式、严重度。

## 快速开始

```bash
# 勘察一个课程仓库
python3 scripts/scout.py <仓库路径或URL>

# 逐集流水线（spec 见 specs/ 示例，格式见 SPEC.md）
python3 scripts/rsi.py validate specs/ep01-1.yaml
python3 scripts/rsi.py tts      specs/ep01-1.yaml
python3 scripts/rsi.py build    specs/ep01-1.yaml
python3 scripts/rsi.py stills   specs/ep01-1.yaml
python3 scripts/rsi.py render   specs/ep01-1.yaml
python3 scripts/rsi.py qc       specs/ep01-1.yaml

# 模板依赖
cd templates && npm ci
```

环境变量：`RSI_COURSE_REPO`（课程仓库路径）、`RSI_SANDBOX`（隔离运行器）、`RSI_TTS`（配音 CLI）。

## 目录结构

- `RSI框架总纲.md` / `RSI-v2-多agent设计.md` — 框架设计
- `框架论证-*.md` — 三方三轮论证与最终建议
- `SPEC.md` — 课程规格 schema；`specs/` — 示例 spec
- `roles/` — 14 个角色定义
- `scripts/` — 流水线（rsi/scout/dispatch/state/cover/handout_check）
- `templates/` — Remotion 场景模板源码
- `courses/` — 多课程目录骨架；`课程目录-全书分类.md` — 课程队列示例
- `lessons.md` — 经验库；`episodes.md` / `episodes/continuity.md` — 台账示例

## 定版规格摘要

浅色米白配色、AI 中文男声 80% 语速、字幕烧录 + srt、讲义与视频同步、
仓库地址五处必带（讲义/底部/尾卡/简介/置顶）、每集 continuity 四字段承前启后、
script/replay/live 如实标注、代码讲重点不逐行。完整规格见总纲。
