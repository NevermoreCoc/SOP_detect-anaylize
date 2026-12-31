# config/pushed/published：已发布的工艺与工位绑定

这里放**不可变的已发布版本**：`recipes/<工艺 id>/v<n>.json` 与 `bindings/<工位绑定 id>/v<n>.json`。
本目录属于 PC 端下发配置，**本机不要手工修改**；要改工艺或绑定，请在 PC 端改好后重新下发。
JSON 不支持注释，所以本目录用这份说明代替行内注释；**不要往版本文件里加说明字段**——
内容一变，PC 重发同一版本时会被 `edge/station/deploy.py` 的 `write()` 判为「同版本内容不同」而拒绝。

## 规则

- 版本只增不改：已有 `v<n>.json` 不编辑、不覆盖；改动就是新版本文件（`basedOn` 记基线）。
- 新增版本的唯一正规途径是 PC 发布后 `POST /api/edge/stations/<id>/config`，由 `deploy.receive()` 落盘；
  落盘前同样要过 `recipe_errors()`（内核）与 `recognition_errors()`（识别）两道校验。
- 加载与寻址只认 `v<数字>.json` 文件名与文件内的 `id`/`version`，两者不一致会被拒绝；
  代码入口是 `edge/tools/config.py`（`KINDS` 把 `recipes`/`bindings` 映射到本目录）。
- 工位当前用哪个版本，写在 `config/pushed/stations/<id>.json` 的 `deploy` 里，不在这里。

## 工艺文件（schema `sop.recipe.v3`）

| 字段 | 含义 |
| --- | --- |
| `id` / `version` | 工艺标识与版本号，必须与所在目录、文件名一致 |
| `title` / `subtitle` | 看板与记录里显示的标题、副标题 |
| `orderMode` | 顺序口径；`dependencies` 表示按 `requires` 的依赖关系判顺序 |
| `allowRepeats` | 是否允许同一步骤重复完成（返工/重复操作） |
| `maxToleratedGapS` | 可容忍的未观测间隙（秒）；`null` 表示任何未观测间隙都要复核，具体取值由总体把控人定 |
| `note` | 该版本的发布说明（变更内容、依据） |
| `roles` | 逻辑角色 → 中文名；检查项通过 `targets` 引用角色 |
| `objects` | 逻辑对象清单：区域、实例数、身份规则等，供识别配置引用 |
| `cards[].checks[]` | 工序卡片与检查项：`id`、`title`、`atom`（动作库键）、`subject`、`targets`（角色）、`requirement`（coverage/count）、`requires`（前置）、`params`、`recognition`（逐帧条件、证据等级、`maxUnknownFrames` 等时序参数） |
| `recognitionGroups` | 互斥组：同帧多个检查项同时成立时的裁决配置 |
| `published` | 发布元数据：`by` 发布人、`at` 发布时间、`basedOn` 基于哪个版本（v4 没有此字段） |

`recognition` 里可用的条件名与参数含义见 `config/pushed/vocabulary.json` 的 `recognition` 段；`atom` 的语义见同文件的 `atoms` 段。

## 工位绑定文件（schema `sop.binding.v2`）

| 字段 | 含义 |
| --- | --- |
| `id` / `version` / `recipeId` | 绑定标识、版本、所属工艺；`recipeId` 必须与工艺 `id` 一致 |
| `station` | 绑定对应的机位说明（仅展示） |
| `sources` | 识别来源（相机/录像），轮记录里的 `source` 取自这里 |
| `roles` | 工艺角色 → 物理目标 id 列表，例如 `couplings: [coupling_A, coupling_B]` |
| `targetNames` | 物理目标 id → 展示名 |
| `models` | 模型登记：任务类型（detector/keypoints）、权重路径、SHA-256、推理参数、后处理 |
| `objects` | 逻辑对象 → 检测器类别与身份判定依据；这里是模型类别名唯一出现的地方 |
| `identity` | 多实例身份规则（如接头 A/B 按与油位指示器的相对位置定身份） |
| `recognitionDefaults` | 该绑定下的默认识别参数，可被工艺检查项覆盖 |
| `note` | 版本说明（v2 没有此字段） |

模型按 SHA-256 找文件：`models/pt/` 下的权重必须与这里登记的指纹一致才会被加载；不一致直接拒绝。

## 版本历史

工艺 `oil-tank`：

| 版本 | 说明 |
| --- | --- |
| v6 | 2026-11-18 发布；当前 40 工位上线版本。相对上一版只改了一处前置顺序——`cards[5].checks[3].requires[0].from` 的 `wipe-seal` / `air-mount` 互换，其余继承 |

工位绑定 `oil-tank-station40-reference`：

| 版本 | 说明 |
| --- | --- |
| v4 | 2026-12-12：权重路径由 `outputs/` 迁到 `models/pt/`，权重 SHA-256、识别参数与对象映射不变；当前 40 工位上线版本 |

早先的版本（工艺 v4、v5，绑定 v2、v3）已按用户要求清除，目录里只保留在用的版本；`v6.published.basedOn`
仍记着当时的基线是 v5，是历史元数据，不指向现存文件。新增版本仍走 PC 发布或
`POST /api/edge/stations/<id>/config`，不要在旧版本上直接改。

## 相关文档

- 目录与接口总览：根目录 `AGENTS.md`
- 两类配置约定：`config/README.md`
- 本机启动参数（可人工调整）：`config/local/.env`
- 动作库与识别原语：`config/pushed/vocabulary.json`
