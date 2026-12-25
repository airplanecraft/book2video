# RSI 首期运行与核验

在项目根目录使用 Python 3.11、PyYAML、Pillow。模板依赖由 templates/package-lock.json 锁定。以下命令只读课程输入，单元测试使用临时文件和模拟媒体步骤。

```sh
python3 scripts/muse.py baseline --ep ep01-1
python3 scripts/muse.py diff --ep ep01-1
python3 scripts/muse.py map --ep ep01-1
python3 scripts/rsi.py validate specs/ep01-1.yaml
python3 -m unittest discover -s tests
```

## 运行 R8CA65B8B 的基线

- [本机清单](baseline-1.1.json)记录 1.1 的输入摘要、工具路径和产物存在性。Lead Codex 在 Orca 工作区执行，实际后端型号未核。原架构文档中的本机观察保留为当时快照。
- 已在配置路径独立克隆教学仓库，检出完整锁定提交。源稿及章节起点和终点可读，工作树干净。模板目录执行 npm ci --ignore-scripts --no-audit --no-fund 成功。尚未实测浏览器渲染。配色检查 25/25。
- [脚本检查](validation.json)覆盖现有 11 个 YAML。1.1 零错误、一条术语提示，另十份存在错误，均未写回。diff 输出基线及提示，[差异单](script-check.md#8-11-只读差异单模板与当前登记)另列四项人工观察。无新版音视频，不推断成片前 30 秒与同步结果。历史链接未联网核实。
- 未找到默认 tts 和 run-sandboxed。当前 Muse 客户端可显示帮助，尚无两个受限会话的互斥读取、模型、用量和重启日志证据。T5 禁止启动。总验收与用户文案确认均未发生。

## 调用边界

scripts/muse.py 是供 Muse 调用的本地接口。map 只汇集已有章节的源稿、项目和衔接数据供人审阅。它不负责自动撰写整本书的新脚本。未获准生产的集只运行上述只读命令。

- state.py 的 init 只允许 PLANNED。课程地图从 courses/<课程号>/map.json 读取摘要。课程依次经过 SCOUTING、DESIGN_DRAFT、DEBATING，外部批准后进入 DESIGN_APPROVED 和 PRODUCING。单集依次经过 PRECHECKING、SPEC_DRAFT 和 SPEC_VALID。transition 不签署授权。approve 读取 --receipt 指定的外部 JSON，字段见 state.binding 与 state.register。审批登记依赖可信 Muse 调度器和文件权限，程序不验证外部用户签名真伪。不要向生产者开放写审批目录的权限。
- 每次写状态可传 --event-key。相同键和动作重试只返回原记录。ledger 展示历史修订。快照损坏时先保留原始证据，禁止手工覆盖授权。旧版无事件日志的快照不自动迁移。invalidate 建立新修订，撤销签字。地图变化按整课代次冻结，恢复时需逐集重检。暂未按依赖图缩小冻结范围。
- produce 每次推进一个媒体步骤。P4 需要同版生产批准，P5 还需要审核实例提交 pre_render 回执并迁移到 READY_RENDER。输出按课程、集号、修订和运行号保存在 runs。resume 校验检查点并返回或记录应重做位置。中断的临时目录不复用。显式降级开关不能进入生产。
- dispatch.py brief 准备白名单目录，预占预算。用 query 查询原请求，settle 登记实际用量、结果和执行身份。常规 4 次、高风险 8 次不自动扩容。课程论证仅试算。材料准备不创建独立会话，未验证隔离不得发送。实际会话取消和恢复仍由 Muse 负责。用量缺测写 null。
- freeze 从同版质检结果和 --review 指定的实测记录读取时间码与可读性，抽取成片证据。accept 复核冻结包及两位评审和独立总验收的回执。程序只可进入用户待审，无平台接口。人工检查证据、会话隔离和审批来源均须外部核实，不得用测试值代签。

现有测试不证明生产就绪。未覆盖真实模型会话、完整课程地图生成、远端身份认证、真实配音和视频、线上讲义或发布状态。
