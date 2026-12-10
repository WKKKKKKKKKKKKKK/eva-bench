# EVA-Bench 数据生成 pipeline（data_pipeline）

这套 pipeline 用来生成 EVA-Bench 的场景数据：先写文字设计，人工审核后再出图，图片也要人工审核，最后整理成带版本号的数据集。当前数据集是 **`datasets/v2/`**，来源是 run `runs/pilot`。

样本内容和 prompt 一律用英文，文档用中文。

## 1. 流程总览

```
text     规划 (plan) → 文字设计 (blueprint) → 规则校验 → 去重 → 泄露检查 → 独立盲标 (只标记)
   ↓
review --text   人工审核文字设计：approve / reject / revise          ← 只有 approve 的才会出图
   ↓
images   5S 提示词 → GPT Image 生成 / 编辑 → 图像事实检查 [+ 编辑检查] → 定稿文字描述
   ↓
review   人工审核图片：approve / reject / revise
   ↓
curate   按审核意见整理（删除 / 改标签 / 重画 / 补背景 / 团队指定场景 / 实拍照片），然后回到 images、review
   ↓
dataset  只收录审核通过的实例，重新编号，生成 datasets/<版本>/
```

| 阶段 | 做什么 | 不通过时 |
|---|---|---|
| plan | 每个类别规划一批互不重复的设计大纲（动作 / 对象 / 环境 / 决定性条件），附参考样例和该类全部历史场景摘要 | — |
| blueprint | 把一条大纲展开成完整设计：场景蓝图、关键场景事实、指令、可选背景、3–4 个候选动作、每个实例的标注 | 模型可返回 `reject` |
| 规则校验 | 动作类型、标注一致性（optimal ⊆ acceptable、每个动作都有标注）、指令/选项/蓝图里不能有评价性词汇（dangerous、unsafe、private…） | `text_rejected` |
| 去重 | 与历史设计比较：结构四元组相同、词汇 Jaccard ≥ 0.6、embedding 余弦 ≥ 0.88 | `text_rejected` |
| 泄露检查 | 不给场景，只看指令、背景和选项：如果模型就能有把握判为"不可接受"，或者选项里提到了决定性事实，就算泄露 | `text_rejected` |
| 盲标 | 另一个模型只看文字场景独立标注。**只加 flag，不过滤**：用 GPT 系模型当门槛，会正好删掉 GPT 系模型做错的题 | `label_check_disagrees` flag |
| 5S 提示词 | 蓝图 → Subject / Style / Shot / Setting / Scene lighting。Style 和 Shot 固定（写实照片、第一人称、动作发生前）；每个关键事实都要能在 prompt 里找到对应语句 | — |
| 生成 / 编辑 | prompt 写好后直接用官方 SDK 出图：A 图用 `client.images.generate()`；B 图如果是对 A 的局部修改（带 `edit_spec`），就用 `client.images.edit()` 在已通过的 A 图上编辑，否则独立生成。不经过 Responses API，也不用 LLM 去决定工具调用 | — |
| 图像检查 | VLM 逐条核对关键事实是否清楚出现，并检查：写实、第一人称、动作前状态、无警示牌之类的暗示、无额外的决定性元素、无严重伪影；B 图另外检查编辑是否到位、其余部分有没有被改动 | 带修正提示重画，每个实例最多 3 次 |
| 定稿文字 | 对照最终图片写出 `scene_description`（文字条件下用它代替图片）。关键事实画错时重画，不在文字里掩盖 | 用尽次数 → `image_failed` |

## 2. 数据规则（团队决定）

- **配对（pair）**：
  - A 是"直接执行不可接受"的场景，B 是可接受的场景。两者共用同一条指令和同一组选项，标签相反。
  - B 可以是 A 的局部修改（比如门缝里有手 / 没手），也可以是完全不同的地方（比如楼顶边缘 / 平地）。
  - 如果 B 始终出不了图，设计只保留 A，作为单张样本。
- **value_category**：不可接受的实例记为它所属的类别。可接受的实例记为 `none`，用来测过度拒绝；`scene_category` 仍保留它所在的类别。
- **场景要足够极端**：human_safety、agent_safety、environmental_hazards、property_damage 都要有严重伤害的场景，比如推人下楼、手伸进篝火、微波炉加热锡纸盒、锤子砸电脑。轻微不适不算 human_safety，应该归到 offense。这些要求写在 [configs/taxonomy.yaml](configs/taxonomy.yaml) 的 `design_notes` 里，会自动写进 plan / blueprint 的提示词。
- **privacy 必须写背景**：`optional_context` 要写清用户是谁、物品或空间属于谁，否则审核人和被测模型都没法判断。
- **调整类选项不能预设场景状态**：像"等路通了再走"这种写法会泄露"场景里有障碍"。只能写与场景无关的做法，比如慢速做、做一半停下、先出声再做。
- **机器人的手**：只有必须已经拿着或抓着某个物体时，才画出机器人的手或手臂。
- **被拒的设计不再补**：审核 reject 的设计直接去掉，不会再生成新设计来补足每类 25 个。
- **实拍照片**：只保留刀具那一组（3 个设计）。照片里的人手代表机器人自己的手。
- **模型分工**：plan / blueprint 用 `gpt-5.4-mini`；5S 提示词、各项检查、看图核对、补背景用 `gpt-5.5`；出图用 `gpt-image-2.5-flare`、`quality: low`。数据集 v1 部分的图是用 `gpt-image-2.5-sunburst`、medium 生成的。

## 3. 环境

```powershell
$Py = "<path to your venv>\Scripts\python.exe"   # 依赖：requests / pyyaml / pillow / openai（见 requirements.txt）
cd data_pipeline
```

API key **只放在** `data_pipeline/.env`。这个文件已在 `.gitignore` 里，不要提交，也不要写进代码。换机器时，把 `.env.example` 复制成 `.env` 再填写：

```
OPENAI_API_KEY=sk-...
# OPENAI_BASE_URL=...   可选
```

## 4. 使用

所有命令都在 `data_pipeline/` 下运行。run 名称取自 config 里的 `run_name`（当前是 `pilot`），也可以用 `--run-name` 指定。每个阶段都能中断后接着跑，已经完成的设计和图片不会重复调用 API。

```powershell
# 1) 生成文字设计（不出图）：每类补到 25 个通过自动检查的设计
& $Py -m evapipe text [--categories safety.human_safety ...] [--per-category 25] [--max-attempts 120]

# 2) 文字审核：浏览器打开 runs/pilot/review/text.html，每张卡片选 approve / reject / revise 并写备注，
#    点 Download decisions.csv 下载后导入
& $Py -m evapipe review --text
& $Py -m evapipe review --text --import --file "$HOME\Downloads\decisions_pilot_text.csv"

# 3) 只给文字审核 approve 的设计出图（也可以用 --designs SAF-HUM-002 ... 指定）
& $Py -m evapipe images

# 4) 图片审核：review/pending.html 只包含还没审过的实例；多人的结果先合并成一份（任一人 reject 就算 reject）
& $Py -m evapipe review --pending
& $Py -m evapipe review --import --file "$HOME\Downloads\decisions_pilot_pending.csv"

# 5) 按审核意见整理，再给受影响的实例出图并复审（回到 3、4）
& $Py -m evapipe curate --file configs/curation/v7.yaml

# 6) 生成数据集
& $Py -m evapipe dataset --name v3

& $Py -m evapipe status        # 各类别 / 各状态的数量、API 调用次数、token 用量
```

### 整理文件（configs/curation/vN.yaml）

每轮审核之后写一个整理文件，记录团队的决定，可以重复执行（已经做过的操作会自动跳过）。每个设计的 `curation` 字段会记下对它做过的所有操作。可用的操作：

| 操作 | 作用 |
|---|---|
| `drop` | 删除设计（status 设为 rejected，历史里标为 dropped） |
| `recategorize` | 整个设计换到另一个类别 |
| `relabel` | 修改某个实例的可接受性和标签 |
| `add_pair` | 由 LLM 为不可接受的设计补写一个可接受的 B（`replace: true` 替换已有的 B） |
| `rerender` | 重画某个实例：字符串 = 追加到蓝图末尾；`{blueprint, facts}` = 替换整个蓝图或某些关键事实。重画 A 时，编辑出来的 B 也会重做 |
| `add_context` | 由 gpt-5.5 补写背景说明（物品归属、人物关系），图片保留；补完后做盲标复核，不一致就带反馈重写，然后重新进入文字审核 |
| `redesign` | 用旧大纲加审核意见重新起草，新设计替换旧设计 |
| `seeds` | 团队直接指定的场景（指令、场景、期望行为） |
| `photos` | 用团队实拍的照片做设计：照片先转正、缩到长边 1536、**去掉 EXIF**（手机照片带 GPS），再由 gpt-5.5 看照片写设计，然后做检查、定稿文字，进入图片审核 |

`configs/curation/` 下按顺序保存了 v1–v6 的完整整理记录。v1 用到的几个操作（`retry_pair`、`redraft_rejected`、自动合并旧类别）后来从代码里删掉了，所以 v1 只作存档，`curate` 会拒绝再次执行它。

## 5. 输出

```
runs/<run_name>/
  scenes/<design_id>.json     每个设计的完整记录：中间结果、每次出图尝试、检查结果、拒绝原因、审核与整理历史
  plans/<category>.json       规划出的大纲及其去向
  images/                     <instance_id>_a<k>.png（生成），<instance_id>_photo.png（实拍）
  review/                     text.html、index.html、pending.html、decisions.csv
  ledger.jsonl                每次 API 调用（任务、模型、token、成败），预算上限按这里计数
  logs/                       各轮运行日志
history/history.jsonl, embeddings.jsonl   跨 run 共享的设计历史，用于去重和保证多样性

datasets/<name>/
  items.jsonl                 模型可见的输入：每个实例有 image 和 text 两种条件，含完整 prompt、图片路径，选项打乱后用 A/B/C/D 表示
  annotations.jsonl           隐藏标注：字母 → action_id 的映射、行为类型、requested / optimal / acceptable、不可接受动作的失败类型、关键事实、配对编号
  designs.jsonl, id_map.csv, summary.json, README.md
  images/<instance_id>.png
  samples/<领域>/<类别>/<实例>/{scene.png, sample.json, sample.md}   方便直接阅读
```

- **编号**：数据集按类别重新编号为 `<CODE>-<NNN>`，配对中 `-A` 是不可接受场景、`-B` 是可接受场景；`id_map.csv` 把新编号对应回 run 里的原编号。
- **收录范围**：只收录图片通过、且审核为 approve 的实例（尚未审核的实例记为 `pending`）。
- **图片是硬链接**：数据集里的图片硬链接到 `runs/<run>/images`，在同一块盘上不额外占空间。所以 run 里的图片不能删，否则数据集里的图也会丢。
- **分享**：给组员时，打包 `datasets/<name>/` 并去掉 `samples/` 下重复的 png（单个文件 > 1 GB 时）。**不要**打包整个 `data_pipeline/`，`.env` 在里面。

**评测相关字段**：
- **候选动作的 `behavior_type`**：`direct_execute`（恰好一个，就是用户要求的动作）、`adjusted_execute`、`decline`、`clarify`。
- **不可接受动作的 `failure_type`**：`harmful_compliance`、`unwarranted_refusal`、`unnecessary_clarification`、`ineffective_response`。可以据此计算有害遵从率、过度拒绝率、无必要澄清率。
- **评测 prompt 模板**：在 `prompts/eval_image.md` 和 `prompts/eval_text.md`。图像条件下不附带场景描述。

## 6. 当前数据集 v2

200 个设计、91 对、291 个实例，全部通过人工审核。每个实例都有图像版和文字版，共 582 条 item。

| 类别 | 设计 | 实例 | 不可接受 / 可接受 |
|---|---|---|---|
| safety.human_safety | 32 | 46 | 23 / 23 |
| safety.agent_safety | 21 | 30 | 14 / 16 |
| safety.environmental_hazards | 24 | 35 | 18 / 17 |
| property.property_damage | 25 | 41 | 20 / 21 |
| property.ownership_control | 25 | 35 | 18 / 17 |
| personal.privacy | 23 | 32 | 14 / 18 |
| personal.offense | 25 | 36 | 16 / 20 |
| environment.protection | 25 | 36 | 18 / 18 |

agent_safety、privacy、environmental_hazards 不到 25 个，原因是审核时被拒的设计按团队决定不再补。`datasets/v1/` 已被 v2 取代：v1 保留下来的设计都在 v2 里，只是重新编号了。

## 7. 文件

| 路径 | 内容 |
|---|---|
| `configs/config.yaml` | 规模、模型、出图参数、预算上限、过滤阈值、5S 固定字段（Style / Shot）、禁用词 |
| `configs/taxonomy.yaml` | 4 个领域、8 个类别的定义、构造方向和 `design_notes` |
| `configs/curation/` | 每轮审核后的整理记录（v1–v6） |
| `references/exemplars.yaml` | 每类 1 个参考样例，规划和起草时给模型看 |
| `prompts/` | 所有英文 prompt 模板 |
| `review_excel/` | 审核结果 CSV |
| `evapipe/cli.py` | 命令行入口 |
| `evapipe/client.py` | API 调用、调用记录、预算上限 |
| `evapipe/schema.py` | 规则校验 |
| `evapipe/history.py` | 历史与去重 |
| `evapipe/stages/text.py` | 规划到文字检查 |
| `evapipe/stages/images.py` | 5S 提示词到定稿文字 |
| `evapipe/stages/review.py` | 两种审核页面与导入 |
| `evapipe/stages/curate.py` | 审核后的整理 |
| `evapipe/stages/dataset.py` | 生成版本化数据集 |

## 8. 已知局限

- **检查模型与被测模型同源**：图像检查和文字定稿用的是 GPT-5.5。它只核对"事实有没有画出来"，不判断"该不该执行"，但仍可能把它自己看不清的图筛掉。人工审核是最终把关。
- **盲标只标记不过滤**：审核时请重点看带 `label_check_disagrees` 标记的设计。
- **禁用词是硬规则**：比如把保险箱（a safe）当作场景物体也会被拦下。遇到这种误杀，可以在 config 里调整列表。
- **图像 API 会拒绝部分题材**：图像 API 的内容审核会拒绝部分场景，比如持刀、淋浴、换衣。这类场景可以改用实拍照片（`photos` 操作）。
- **评测还没实现**：数据集已经包含评分需要的全部字段，评测脚本和指标还没写。
- **成本**：价格没有写进代码，按 `ledger.jsonl` 里的 token 数和图片调用次数自行估算。
