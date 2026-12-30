# GEO：四类关键词与四种画像策略

本项目把客户已确认资料和上游 GEO 处方整理为可直接用于 GEO 训练与运营的关键词与画像。

```text
确认资料＋Prescription
→ 四类候选词（推荐词｜业务方向（短词根））
→ 选词后在临时对话查看资料完整度，优先选择资料齐全的匹配策略
→ 同份交付：画像核心关键词＋所选策略画像＋各组内容调优
→ 训练建议（首次不检测）
→ 成绩单出来后，在当前对话发送数据大屏分享链接，分析用词与平台表现并建议下一轮训练
```

GEO-BD 负责诊断“为什么优化、优先优化什么”；本项目负责执行“使用哪些词、建立什么画像”。两者只通过版本化 JSON Contract 协作，GEO 不修改上游处方、根因、优先级或诊断结论。

## 默认运行

Standard 是唯一默认入口：

```bash
python3 main.py \
  --handoff tests/fixtures/geo-bd-handoff-v1.json \
  --input tests/fixtures/complete-v4-company.json \
  --output output-standard
```

只导出一份：

```text
GEO 关键词与画像.md
```

首轮只显示资料摘要、四类候选词、待补资料和一条选词引导，不生成画像。四类词表统一两列：推荐词、业务方向（短词根）；每类用途放在标题下面。搜索角色、业务线、来源状态、Fact ID、Prescription 和 Strategy 留在内部。

唯一输出模板是 `templates/delivery.md`，程序直接读取，独立 Skill 使用同一文件。导出时只做一次 `scripts/check_delivery.py` 检查，固定标题、两列表头和各策略字段顺序；完整版另检查每项字数。固定结构不要求不同模型逐字生成相同内容。

## 输出选择

直接在 AI 对话中使用时读取 [SKILL.md](SKILL.md)。仅词模式先给候选。用户选词后用一次临时选择窗口确认策略和资料缺口处理方式。无原生窗口时在同一消息给出具名选项。仅画像模式输出所选组，完整模式另含已选词表。每组独立提供画像核心关键词、正文和内容调优，保留文章的企业官方联系方式。

客户可正常分析、优化和导出业务成果。对话中按 [客户对话与导出边界](SKILL.md#客户对话与导出边界) 处理索取内部材料的请求。Standard 校验会拦截与内部文件连续匹配的 64 个非空白字符，保留固定交付文案。纯聊天环境依赖模型遵守指令。该检查不能识别所有改写或短摘录，也不限制持有源码或安装包的人直接读取文件。

| 已选词 | 可选策略画像 |
| --- | --- |
| 品牌词 | 品牌（8项）、决策（8项）或同时生成 |
| 搜索词、意图场景词 | 流量（原九项） |
| 问答词 | 流量、售后（6项）或同时生成 |

资料充足的每项800–1000字。资料不足仅写已知事实，完全缺失保留标题留空。缺口只列在文末，有缺口的组为待补资料稿。[事实约束](references/template-guide.md)适用于全部策略。首次无须检测或提供历史数据。仅在训练建议末尾提醒一次。收到成绩单链接、截图或报表后，按[反馈规则](references/report-feedback.md)区分训练原词与平台扩展，先查词再给下一步，不自动发布。

选词后、生成前在同一次对话提示资料完整度。每份显示充足项/总项、部分项、缺失项和优先补充的材料。全部字段有支撑才优先推荐生成。没有资料齐全的画像时先建议补资料，保留按现有事实生成待补稿的选择。预判只用于对话，不改变交付模板。

### Standard CLI 接入

可选的生成前预判在仅词模式下传入 `geo_preferences.approved_keywords` 和 `geo_preferences.profile_assessments`。每组含 `strategy`、`keywords`、`business_line`、`audience`、`need` 和按补充优先级排列的 `fields`。后者覆盖模板全部字段，逐项提供 `status`（充足、不足或缺失）、有事实的 `source` 与不足或缺失的 `gap`。示例见 [虚构测试](tests/test_profile_readiness.py)。结果见终端和 `guided_next_steps.next_prompt`，无需客户填写内部数据。未传评估时程序提示先评估，不估算分数。确认后移除临时预判，仅提交本轮要生成的组。

CLI 负责根据已确认的选择校验和排版，不调用模型、不创建弹窗。宿主在对话中完成选词、策略选择及事实整理。第二轮在 `geo_preferences` 设置 `output_mode` 为仅画像模式或完整模式，`requested_keywords` 保留候选原文、类型、短词根与业务线，`approved_keywords` 只记录本轮实际要做的原词。`profile_groups` 为数组，每个元素包含

- `strategy` 使用品牌策略、决策策略、流量策略或售后策略，`keywords` 列出该组已选原词。同一词选择两种策略时分别填两组。
- `business_line`、`audience`、`need` 指明业务、人群和需求。相同策略和范围的词共享一份正文，有冲突先合并核实。可用 `vertical_business` 限定整轮单一业务。
- `complete_personas` 为对应模板字段名到正文的映射，`persona_material_gaps` 只列缺资料的字段及具体缺口，`profile_core_keywords` 可指定本组1–10个核心关键词。明确选择待补稿时设置 `geo_preferences.material_action` 为“按现有资料生成待补稿”。先交付完整组时只提交本轮完整组及所选词。选补资料则待补齐再导出。

旧版已填的顶层九项 `complete_personas` 只兼容流量适配词，不能用于品牌词。内部 V1 处方事实映射保持不变。策略分组由 `company_context.profile_groups` 交给渲染器。可运行示例见 [虚构测试](tests/test_strategy_profiles.py)。

推荐词数量不设固定上下限；按已确认业务的核心程度、需求差异和意向强度动态推荐，不用同义词凑数。多业务候选按业务优先级分组/排序，客户补充词原样保留且不因条数限制被丢弃；训练画像时仍只围绕用户选定的范围。客户企业品牌与经营产品品牌分别处理；搜索词不带地区。每条词内部记录短词根、搜索角色、业务线、地区、来源、确认状态及关联画像。系统推荐不代表平台热度或 AI 推荐结果。画像资料不足时按项保留已知事实并标具体缺口。

## 安装与分发同一版本 Skill

客户可补充推荐表外的词或需求。Skill核对业务后保留清晰原词，或给1–2个优化候选；CLI通过`requested_keywords`接入。仅补词不自动批准，改写不替代原词记录；明确选定后再写`approved_keywords`。意向程度仅作内部需求阶段判断，不是热度或转化概率。

仓库是唯一编辑源。给客户完整安装包，不只复制启动提示词；不要另行手写本机 Skill。

```bash
python3 scripts/package_skill.py --archive output/geo-keyword-persona.zip
python3 scripts/package_skill.py --install-to <技能安装目录>/geo-keyword-persona
```

打包包含入口、关键词/画像规则、固定模板和独立检查脚本；安装时备份被覆盖的旧文件，并逐文件核对与源码一致。独立 Skill 不要求客户提供处方 JSON；仓库程序继续使用现有 Handoff 合同。

### 在其他 AI 中使用

可将打包后的完整 Skill 提供给支持自定义指令或读取附件的 AI。不同 AI 可按同一规则执行固定流程，但不会因此永久学习；具体措辞也不承诺逐字一致。导入步骤、必读文件和纯对话环境的限制见 [`references/cross-ai-usage.md`](references/cross-ai-usage.md)。

## Legacy V4

旧版仅在明确指定时运行：

```bash
python3 main.py --mode interactive --input input/company.json --output output
python3 main.py --mode fast_path --input tests/fixtures/complete-v4-company.json --output output
```

Legacy 继续保留协议、Schema 和回归测试，但不进入默认用户流程。

## 验证

画像相关更新必须执行 `python3 -m unittest tests.test_profile_acceptance`，并阅读实际输出。该验收使用 [虚构案例资料](tests/fixtures/profile-copy-demo.json)，同时覆盖充足、不足和缺失三种状态。修改范围与正文边界见 [维护约束](AGENTS.md)。

```bash
python3 -m pip install -r requirements.txt
python3 tests/run_tests.py
```

系统执行 Schema 校验、事实引用检查和 Fail Closed；内容生产、信源建设、发布和真实平台验证不属于默认主交付。
