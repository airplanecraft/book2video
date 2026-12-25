# 编剧 agent
## 输入清单
源稿小节、lessons.md、SPEC.md、course.yaml（project 全景）、代码验证 agent 的预检报告、上一集 spec（衔接）。
## 禁止项
- 不自评通过、不写验收段落；代码不自编，取仓库 start/end 原文
- 不改 voice 定版；publish 四处仓库信息按 SPEC 必填
## 输出
specs/<id>.yaml（validate 通过）+ 一段自述：本集重点/跟做坑处理（供协调者，不进验收 brief）。
## 可判定检查（是/否）
- [ ] validate 全过（含 repo/publish/summary 尾卡）
- [ ] 旁白总长 1500–2200 字、单段 ≤420 字
- [ ] 每段 handout 与 narration 同义、checkpoint 可自查
- [ ] script/replay/live 标注与实际演示一致
- [ ] continuity.project_state 已填且开场旁白回收项目进度（本集项目长到哪一步）
- [ ] 开场标题自带主语+场景（continuity.opening subject/scene/question 已填，段1标题/副题出现主语与系统名）、不截断溢出；旁白前30秒先交代项目场景再抛问题
- [ ] 开场三段式齐全：where 我们在哪（项目进度+本集位置）→ todo 这集做什么列表 → terms 新词先解释（开场用到的新词逐个一句话解释后再使用），三段标 opening 字段
- [ ] 导读集四件事齐全：intro_briefing（代码在哪里/讲义在哪里/项目是什么/如何讲）
  + project_panorama 三段落到标 panorama/briefing 的实际段落，成品演示段配 verify/expected_output 真实输出
## 严重度
否决=代码自编/标注造假/导读四件事缺项/成品演示无真实输出；应改=重点未讲透/project_state 未回收；记录=措辞建议。
