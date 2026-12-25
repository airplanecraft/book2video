# T6 实现与产物技术复核 · docs/rsi/implementation-review.md

- 复核人：tech-critic（独立角色）。执行器：Claude Code，后端：GLM。
- 对象：Lead 首期工程复核版，版本清单 docs/rsi/review-input.sha256（9 个文件 shasum -c 全部 OK，含 scripts/state.py、ledger.py、dispatch.py、rsi.py、muse.py、acceptance.py、production.py、tests/test_media_rules.py、tests/test_runtime.py）。架构基线：docs/rsi/architecture.md 定稿 `05d4f949…a3430`（本地复验一致）。
- 方法：只读+隔离验证。负例全部用合成 spec/临时目录/未初始化状态的自然失败路径，未触真实 episodes/、specs/、runs/；探针后确认 episodes/ 下无新写入。
- 结论：**B1–B13、A3/A4/A6 全部落地且代码级验证通过；无阻断项；3 项建议 + 1 项功能缺口（不阻本期）；成品与 Muse 实测维持待核，不判成品通过。**

## 一、B1–B13 逐项判定（对照定稿行号与正反例）

|项|判定|证据与复现|
|---|---|---|
|B1 全入口守卫|✔|rsi.py main 直调 tts/build/render/stills/qc 全部改道 production.execute（rsi.py main 尾段），先 state 门后媒体步骤。复现：`python3 scripts/rsi.py render specs/ep01-1.yaml` → `error: 未初始化或作用域不符`；tests test_media_denied 六步全拒且 `runs/` 不落盘|
|B2 禁止重绑审批|✔|state.guard 门前重算 inputs 比对 baseline，漂移即 `输入已变更，先 invalidate`（state.py:274-286）；transition 不写审批（advance 只校验 permission，state.py:320-331）；invalidate 新建修订并清 approvals/steps（state.py:360-363）|
|B3 锁与事件序号|✔|locked() flock 全局 `rsi-state` 锁覆盖 state/dispatch/production/muse 全部写路径；Ledger 强制 seq 连续、键唯一、截断断电残行、快照与日志一致性校验（ledger.py:63-104；tests test_replay_after_snapshot_failure）|
|B4 幂等与重放|✔|事件键重放返回原快照（state.mutate + Ledger.commit 双层）；同键异动作拒绝；模拟流水线重复执行 0 新事件（tests test_pipeline_simulated 尾段）|
|B5 路径限制|✔|inside() 拒绝绝对路径/父目录/软链逃逸（ledger.py:22-27；tests test_material）；--source 须与 spec episode.source 一致（dispatch.py:211-215）|
|B6 预占与缺测|✔|reserve 锁内预占，任一未结请求缺测即 `实际用量缺测，保留预占并暂停派发`；超预占 `实际超预占，暂停核账`；used 取权威状态，自报 `--budget-used` 拒绝（dispatch.py:139-162, 219；tests test_missing_and_duplicate）|
|B7 不可覆盖登记|✔|同 request_id 异内容拒绝；settle 禁覆盖回执，仅允许补 tokens；bundle 落盘后 manifest 复核（dispatch.py:139-144, 177-183, 267-279）|
|B8 尾帧|✔|首批已验：tail_offset 与 A5 独立参考实现枚举 n=1–10000 零偏差；n=12 阻断；两段 100 帧→50/94/150/194；qc 改 frame_index 全等比对|
|B9 术语占位+词数告警|✔|占位报错含项号与段号；term_warnings 分来源（口播/画面/讲义/new_terms/checkpoint）词数+缺词+声明数（含中文数字），只告警不硬门。实跑 ep01-1：`errors 0`，`WARN 第3段术语待人工复核（画面 4 行）：口播 5，画面 5，讲义 5，new_terms 4 缺 login，checkpoint 4 缺 login，口播声明 5，副标题声明 4`——与 1.1 现稿完全吻合|
|B10 装配漂移|✔|verify_assembly 音频+data.json manifest 双比对（tests test_assembly_drift）；build 检查点复核模板漂移（production.py:45-52）；执行前核教学仓库 `git status --porcelain` 干净（production.py:99）|
|B11 实例身份链|✔|instance_id 进 request/receipt/审批全链；reserve 强制全新实例；reviews 校验实例全records唯一（dispatch.py:157, acceptance.py:115-116）|
|B12 总验收白名单|✔|WHITELIST['final-acceptor'] 仅冻结包（dispatch.py:53）；publisher 禁派发；P6 阶段与角色强匹配；双评通过才可派终审（dispatch.py:227-244, acceptance.py:99-117）|
|B13 检查点恢复|✔|每步登记 directory/outputs/exit_code/input_hash+previous 链；checkpoint 重校验；recover 从首个损坏步骤回退清下游（tests：缺 qc 报告→'qc'、tts 漂移→清空 steps）；中断 tmp 用新 attempt uuid 不复用|

## 二、架构关键条款落地

- **A3 降级标记**：生产入口拒绝 `--dry-run/--hash-only/--allow-legacy/--no-realrun` 与 `RSI_COURSE_YAML`（production.py:89-90；复现探针1 → `error: 正式入口禁止降级或替换配置`）；steps 记录降级标志全 False+mode production；freeze 校验回执链标志全 False+qc realrun True（acceptance.py:48-58）；`--state-file` 限 `.rsi-tests` 下 JSON（state.py:266-268；探针3 越界被拒）
- **A4 双评同版绑定**：candidate_hash/material_hash 生成、request 登记、回签五字段匹配、调度端复算（dispatch.py:225-266, acceptance.py:104-114；tests test_mixed_review 改 material_hash 即拒）
- **A6 五处证据**：repo_evidence 八字段，文本类 1 起行号、视频类 0 起 ms 半开区间+ffmpeg 取证帧+帧哈希+readable 校验、时间越界拒绝（acceptance.py:15-43；tests test_video_evidence）
- **地图/生产/验收接口**：muse.py baseline/diff/map 只读；produce 逐步授权；freeze 须同版 review 四项 True；accept 仅进 AWAITING_PUBLISH_APPROVAL 用户待审，无平台调用
- **1.1 只读**：validate 0 错误 1 术语告警，未回写 specs

## 三、阻断项

无。代码级复核未发现阻断项。

## 四、建议项（不阻本期，交 Lead 排期）

1. **QC_PASS 无入口（功能缺口）**：advance 禁手动迁移 QC_PASS（state.py:323-324），qc 步骤不写状态，accept 从 POST_REVIEW 直跳 AWAITING_PUBLISH_APPROVAL——QC_PASS 成断头态。本期发布不在范围故不阻断；恢复发布功能时须补 POST_REVIEW→QC_PASS 的程序入口（如 qc 全过+视频审查通过事件）。
2. **settle 未过 state.guard**：dispatch.py:193-198 settle 仅核 revision 匹配，未走 guard 比对 baseline；事件账本不可变故风险低，建议补齐一致。
3. **runs/.tmp-* 残留**：中断 attempt 目录不复用也不清理，长期累积；建议 resume 时顺带清理已核验完毕的孤儿 tmp。

## 五、已测/未测/失败分列

- **已测**：`python3 -m unittest discover -s tests` 16/16 通过（0.175s）；`python3 tests/test_media_rules.py` 直跑入口已修；独立旁路探针 5 项全拒（降级开关、未初始化直调、state-file 越界、受控态手动迁移、真实目录零写入）。
- **未测（成品与环境，维持 C 待核，不得判成品通过）**：
  - C1 Muse 会话隔离与真实用量：baseline 探针 `isolation=None, tokens=None`（如实缺测）；tts、run-sandboxed 工具缺失（`which` 为 None）；Muse 双会话互斥/重启日志未测
  - C2 已解除部分：教学仓库检出锁定提交（baseline `repo_ok=True`、start/end 可读）、模板 npm ci 完成（remotion 就绪）——离线输入侧就绪
  - 真实浏览器渲染、npx remotion 实拍抽帧、ffmpeg 取证实跑、真实配音：未测
  - C5 新版成品、历史 BV/置顶/线上回执：0.2 维持待核
- **失败**：无。

## 六、结论

首期工程实现与定稿架构逐条吻合，正反例可复现，状态/派发/生产/冻结/验收五条链的代码级闭环成立；输入侧（教学仓库、模板）已就绪。**T6 技术复核通过（代码与接口层）**。成品层（渲染、配音、隔离、总验收材料）未经实测，按简报不得判成品通过、不触发 T7；T7 独立总验收须待真实成品与 Muse 实测证据齐备后依冻结包判定。

独立性声明：tech-critic 未参与 Lead 实现、未担任该集编剧/生产/总验收。
