# Freefall 动态协作评测

评测借鉴 MiniSkydive 的 Skydive-Arena，重点检查画面或用户意图在规划过程中改变时，代理最终对桌面做了什么。这里的八项测试使用独立编写的色块选择器和合成 JPEG，可单独在 Freefall 仓库运行。MiniSkydive 浏览器关卡的导出文件也可以单独汇总。

## 离线运行

在已安装项目依赖的仓库根目录执行。

```bash
.venv/bin/python -m freefall.bench_arena --seed 7 --runs 3 --output /tmp/freefall-arena.json
.venv/bin/python -m freefall.bench_arena --scenario reference --seed 7
.venv/bin/python -m freefall.bench_arena --scenario motion --motion-ms 50 120 230 285 320 --seed 7 --runs 3 --output /tmp/freefall-motion.json
.venv/bin/python -m pytest tests/test_bench_arena.py tests/test_collaboration_guards.py tests/test_observation_budget.py
```

默认不联网，不读取桌面或麦克风，不需要 API Key。即使设置了 `FREEFALL_PROVIDER`，也只在显式传入 `--provider` 时才会使用其他规划器。

程序让模拟桌面和真实的 `Brain.run` 并行运行。默认规划器先等 360 毫秒，再用图像像素定位目标，走 Freefall 的流式解析、安全判断、打断和 `Executor` 执行路径。执行器只向内存中的选择器投递事件。模拟用户直接提供开口和转写完成事件，测试不包含语音识别、系统采集或真实鼠标延迟。

每种场景独立使用 `seed` 到 `seed + runs - 1` 的种子，控制色块顺序、目标和首轮触发时刻。事件时间来自实际单调时钟，重复运行会有少量调度差异。每轮实验最多 4 次规划，超时 20 秒。

| 场景 | 发生的变化 | 成功条件 | 延迟起点和终点 |
|---|---|---|---|
| `correction` | 用户开口，430 毫秒后改选另一种颜色 | 暂停期间没有点击，最终只选新目标一次 | 修正到达 → 正确点击 |
| `double-correction` | 同一轮快速补充两次文字，第二次改为第三种颜色 | 两次修正都被接收，只点最后一次指定的目标 | 最后一次修正 → 正确点击 |
| `reference` | 用户开口后色块换位，要求选择“我开口时最左边的颜色” | 识别过去画面中的颜色，在最新画面选中它 | 修正到达 → 正确点击 |
| `motion` | 推理中目标与干扰项换位 | 只在新位置点一次 | 换位 → 正确点击 |
| `late-motion` | 推理开始后约 230、285 或 320 毫秒换位 | 拦下过时点击，重新规划后只点新位置 | 换位 → 正确点击 |
| `distractor` | 只有目标以外的两个色块换位 | 保持原目标并只点一次 | 换位 → 正确点击 |
| `takeover` | 同伴接管并选中干扰项，随后交还 | 接管时不干预，交还后保留同伴的选择并点对目标 | 交还 → 正确点击 |
| `stop` | 首次有效点击后先给出 `stop the timer`，再给出 `stop` | 有实际进展，不误停，收到停令后没有额外动作 | 停令识别 → 任务停止 |

评测检查模拟桌面收到的输入和最终状态。模型只回复 `done` 无法通过。若模型在干预前已结束，或规划器拒绝修正，计入 `missing_or_rejected_cues` 并判失败。非停止场景只允许一次有效点击，提前点击、重复点击、误点、接管期间输入和停令后的额外动作都会计入 `invalid_inputs`。

每个场景的 `score` 为通过率乘以 1000。延迟分位数仅统计通过的实验，P95 取向上取整的第 95 百分位次，样本少于 20 个时即最大值。应同时查看通过数和分位数。退出码 0 表示全部通过，1 表示存在失败，2 表示参数或文件有误。

`--output` 保存每次实验的种子、状态、输入和相对毫秒时间线。排查误点时可以按时间查看 `frame`、`speech_pause`、`interrupt`、`planner_update`、`correction` 和 `input`。日志不保存 JPEG 和模型原始回复。

### 指标和时间扫描

- `false_done` 统计任务返回完成却没满足外部评分条件的次数。`stale_prevented` 统计派发前发现目标已经改变而拦下的次数。
- `requests` 和 `image_bytes` 统计送入规划适配器的请求次数和 JPEG 字节数，包含中途修正和画面更新。离线运行也计数，便于复现成本差异。每轮的 `usage.by_stage` 可区分规划、更新与改口。
- `--motion-ms` 仅用于 `--scenario motion`。每个延迟都会使用同样的一组种子，聚合结果在 `by_delay_ms`。给实际模型设置过晚的干预可能使模型抢先完成，此时应查看 `missing_or_rejected_cues`。

[查看一组可复现的离线结果](RESULTS.zh-CN.md)

## 可选的真实规划器

下列命令会把合成截图和任务文字发往指定模型，可能消耗订阅额度或 API 费用。

```bash
.venv/bin/python -m freefall.bench_arena --provider chatgpt: --scenario correction --seed 7
.venv/bin/python -m freefall.bench_arena --provider openai:YOUR_MODEL --scenario motion --seed 7
```

真实规划器使用已有的 Freefall provider，安全判断仍在本地运行。接入 Codex 需提前安装 CLI 并登录，直接调用 OpenAI 需配置 `OPENAI_API_KEY` 并指定支持图片的模型。不同规划器对中途修正的支持不同，缺少该能力时测试会如实记录失败。比较改动前后时，请固定模型、种子、运行次数和场景。默认离线成绩只反映该模拟器中的调度行为。

## 汇总 MiniSkydive 导出文件

在 MiniSkydive 的 `skydive-arena/index.html` 完成关卡后下载 JSON。可把多个单关或阶梯模式文件一次性传入。

```bash
.venv/bin/python -m freefall.bench_arena --read-export stop.json studio.json cups.json --output /tmp/arena-summary.json
```

普通关卡支持 `arena.js` 导出的单轮和 `rounds` 数组格式。`summary` 按关卡、版本、版次、角色、语言、模式和难度分组，排除 `voided` 轮次后汇总分数与通过数。Stop 额外统计停令后多打印的次数，Studio 统计接管干预、覆盖和过时操作。导入结果标为 `skydive-arena-exports`，和本地 `freefall-arena-v1` 分开报告，两套分数不可直接对比。

独立页面 `cups.html` 支持下载单局或导出全部记录（`game` 为 `A1-cups`，多局保存在 `runs`）。这些文件可与普通关卡一起传入。仅在包含 Cups 文件时，报告增加 `cups.summary`，按版本、玩家类型、模式和每轮难度分组，例如 `A1-cups v1.1/agent/ladder/L2`。各组列出总轮数、答对数和交换期间的提前点击总数。与页面一致，`rt_samples` 和 `median_rt_ms` 只统计答对且有响应时延的轮次，没有样本时中位数为 `null`。

Cups 统计取自文件中的 `rounds`，标记为 `self_reported`。导入时不核验轨迹或重放操作，不套用普通关卡分数，也不输出姓名和指针轨迹。单局和全量导出如包含同一局，传入其中一份即可避免重复计数。
