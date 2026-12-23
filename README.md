[![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/gggg2456/endfield-comps-17)

# 终末地 1.7 · 主流配队手册

静态页面：首页六个流派 → 点进流派看主方案 + 副方案 → 点副方案原地展开；另有「全部角色」档案页（36 名干员）、
全角色装备武器速查表、武器基质弹窗、一图流海报与顶部「更新」按钮。
纯 HTML + CSS + 原生 JS，无运行时 CDN、无后端；数据在 `comps.json`，页面在 `index.html`。

在线站点：https://gggg2456.github.io/endfield-comps-17/
仓库：https://github.com/gggg2456/endfield-comps-17

---

## 打开与更新

```bash
双击 index.html                # file:// 走内置快照
python -m http.server 8000     # 本地服务 → http://localhost:8000/
```

- 页面顶部（版本/日期信息旁）有 **「更新」** 按钮：点击后以 `fetch('./comps.json?t=' + Date.now(), {cache:'no-store'})`
  真实拉取最新数据，对比 `version / lastUpdated / changelog`：
  - 有变化 → 重渲染全站并提示「已更新至 1.7 · YYYY-MM-DD」；
  - 无变化 → 提示「当前已是最新（1.7 · YYYY-MM-DD）」；
  - 失败 → 回退内嵌 `comps-snapshot`，提示「拉取失败，已使用内置数据」。
  请求期间按钮禁用并显示「更新中…」。没有「检查B站」等其它更新入口。
- 修改数据后让**线上/本地文件**生效（三步，别跳）：

```bash
1) 改 comps.json
2) python tools/inline_data.py     # 同步 index.html 里的内置快照（file:// 兜底）
3) 刷新页面（或点「更新」）
```

忘了第 2 步：`verify_data.py` 会报「内置快照与 comps.json 不一致」。

---

## 目录

```
index.html                  单文件页面（内联 CSS/JS + 数据快照）
comps.json                  唯一数据源（配队引用 + 36 干员 + 56 武器）
images/characters/*.png     36 张干员头像（228×282）
images/items/*.png          物品/武器图标（endfield.wiki.gg；统一去白底→透明→裁边居中→128×128 PNG）
vendor/html2canvas.min.js   海报渲染库（1.4.1，本地）
tools/                      verify_data / fetch_item_icons / inline_data / smoke_cdp / make_report / make_icon
app.ico app.png             应用图标（Pillow 自绘）
launcher.py                 Windows 便携启动器源码
.github/workflows/          build-exe.yml（onefile + onedir 便携版打包）
```

---

## BOX & 库存页（view-inventory）

- 入口：顶部导航「BOX & 库存」。页内两个页签：**BOX 设置**、**资源库存**（数据不写回 comps.json，全部 localStorage）。
- **BOX 设置**（页面常驻版，复用原弹窗能力）：36 人手动勾选、粘贴名单导入、`.json/.txt/.csv` 文件导入、导出 `endfield-box.json`、清空、养成计划入口；存储 `endfield_owned_ops` / `endfield_plan_ops`。
- 已选角色可填写 **等级 / 基质解锁状态 / 武器练度**，存储 `localStorage["ef_box_extra"]`（`{[file]:{level,matrix,weapon}}`）。
- **资源库存**：JS 常量 `INVENTORY_CATEGORIES` 定义八大分类（原矿、基建加工品、电池、装备原件、瓶类消耗品、植物采集物、货币券类、养成素材，共 34 项）；每项「名称 + 数量输入框」；空 = 未录入（灰色，null），填 0 = 数量 0（正常显示）。
- 功能：搜索资源名、分类筛选、批量保存（`localStorage["ef_inventory_data"]`，`{itemId: number|null}`）、导出 `endfield-inventory.json`、导入库存 JSON（兼容 `{items:{...}}` 与直接映射）。
- 375px：页签/输入/行不撑宽；沿用站点深色直角风格。

## 体检中心（view-healthcheck）

- 入口：顶部导航「体检中心」。内置常量 `HEALTH_CHARACTERS`（13 名角色 + 适配武器）与 `HEALTH_MATRIX_LIST`（14 条基质，字段 `id / name / weapon / slot / statList / materialCost / verifyStatus / note`）；`materialCost` 的 `id` 全部取自库存资源常量 `INVENTORY_CATEGORIES`（升级/刻印消耗），显示名统一 `invNameById()` 解析。
- 角色联动：角色下拉选择后自动带出适配武器基质并显示「已选角色 / 适配武器 / 自动带出 N 条」；支持武器、部位（主槽/技能槽/副槽）、核验状态筛选 + 关键词搜索。
- 汇总区：词条预览（当前筛选所有词条）+ 消耗材料汇总（材料 / 需求 / 当前库存 / 缺口）；库存读取 `localStorage["ef_inventory_data"]`，未录入显示「未录入」并按 0 计缺口。
- 视图：卡片视图 / 表格视图切换；点击卡片/表格行/详情打开 `#health-modal`，展示全部属性、升级/刻印逐项消耗与库存缺口、备注；单条导出 `hm-xxx-matrix.json`。
- 预留：工具栏「导入基质（预留）」与详情「一键扣除库存（预留）」均为禁用占位；搜索候选视图仍为「功能开发中」。


## 基建蓝图库（view-blueprints）

- 正式库 `BLUEPRINT_LIST = []`：只收人工打开原文核对过、带真实 `sourceUrl / sourceAuthor / sourceSummary` 的条目；删除全部虚构测试蓝图。
- 七个分类：新手开荒 / 武陵完整体 / 四号谷地完整体 / 重建禁区阶段 / 单品·模块蓝图 / 优化·衍生 / 历史版本；按标题/简介严格归类。
- 卡片/表格视图切换；分类、版本、作者、核验状态筛选 + 关键词搜索；空态显示「暂无已核对蓝图」；新手开荒显示「新手蓝图待核对」，不编造。
- 卡片/详情展示：UP 主、标题、地图、分类、版本、全部蓝图码、对应布局图（无图显示「原文未提供独立布局图」，记录 imageSource/imageTime）、来源简介、整理说明、待确认项、真实视频链接、播放/点赞/收藏（缺失「热度待确认」）、产能/占地/设备（原文未写显示「产能待确认」等）。单条导出 `bp-xxx-blueprint.json`。

## 蓝图关注（view-follow）

- 首批 10 位关注作者：萧然 Q / 魔法 Zc 目录 / MR 流星飞 / 曳光 UwU / 梦轩 dada / Bio-Hazard / 金乌___ / 良木 / 粉红布丁 / 倒不如黄粱一梦；支持增删、点击作者筛选、恢复首批（`ef_follow_authors`）。
- 导入 `blueprint_candidates.json`（全部 pending，仅候选区；`ef_blueprint_candidates`）：候选区/核对区/排除区分开显示；打开原文 / 标记核对 / 退回候选 / 排除 / 恢复候选。
- 卡片显示标题、UP 主、平台、真实链接、发布时间、播放/点赞/收藏（缺失显示「热度待确认」，不写「全网第一」）、蓝图码、封面（缺失「封面待确认」）、分类、归属注记；排序支持最新发布 / score(`play + like*10 + favorite*20`，仅真实数据)/播放/点赞/收藏；筛选作者、六类、关键词。
- 抓取器 `tools/blueprint_fetcher.py`：B站公开接口低频请求、不绕登录/验证码/反爬；指定 KEYWORDS；从标题/简介提取全部 EF 码、自动分类、全部 pending；简介截断需人工打开原视频抄全，不自动补；SSnighter 优化版归 SSnighter，Zc 与二律背反 s 共用注明「设计：二律背反 s，委托：Zc」。

## 顶部导航

- 切换由 `switchView` 统一处理：仅当前视图可见、滚动到顶部、当前导航高亮；PC 横向排列，手机端 `flex-wrap:nowrap + overflow-x:auto` 可横向滚动不撑宽。原有 home / arch / chars 路由与渲染保持不变。

## 页面结构

### 首页（`#view-home`）

1. 六张流派卡（桌面 3 列 / 平板 2 列 / 手机 1 列）。
2. 「全部角色」入口（`#open-chars`）→ `#view-chars`。
3. 全角色装备武器速查表（36 行 × 角色/装备/武器；缺数据灰字「待补」；窄屏容器内横滑）。
4. 危机合约两张灰卡（`active:false` → 未开启、不可点；改 JSON 的 `active/season` 即激活）。
5. 首页**没有**基质一图流区块；基质属性与地点在武器弹窗里。

### 流派详情（`#view-arch`）

主方案完整展示 + 副方案卡（点击原地 `max-height` 展开）。干员三段式卡片：头像（桌面 64 / 手机 44）/
装备（固定 4 个 `part` 图标槽 2×2：40px 图标 + 名称 + Lv.70；图标为透明背景 128×128 PNG（居中统一占框），不再出现套装指令文字块或大号首字）/
武器分组（专武 / 通行证 / 过渡 / 其他）。底部「生成一图流」→ 750px 宽竖版海报。

### 全部角色（`#view-chars`）

- 锚点：全部 / 物理 / 自然 / 冰 / 电 / 火 / 混伤 / 1.7NEW；桌面 4 列、≤679px 单列上下排布。
- 默认折叠：头像、名字、稀有度、职业、属性色条 + 流派、`1.7 NEW`（仅小刻、米米诺）、功能标签。
- 展开：lore、主/副能力、核心机制、技能专精优先级、获取方式、平替提示、精英化关键材料、
  关联配队（跳对应流派）、武器（点开武器弹窗）。**不渲染**装备、3D 立绘、关键潜能。
- 技能优先级下方注明「技能优先级为职业通用建议，具体以角色机制为准」。

### 武器弹窗（`#weapon-modal`）

配队页和全角色页里，武器整块 `<button class="witem" data-weapon>` 点击 → 标题、基础/附加/技能属性
（`stats.base/sub/skill`；缺 → 「属性待确认」）、刷取地点文字标签（`farmLocations`）、底部「使用谷地刻写券可定向锁定词条」。
无数据 → 「该武器基质刷取地点待确认」，不弹地图。

---

## 数据结构（单源，`comps.json`）

```jsonc
{
  "version": "1.7", "lastUpdated": "2026-12-20",
  "changelog": [ { "date": "2026-12-20", "text": "最新一条文案" }, { "date": "…", "text": "更早…" } ],
  "elements": { "physical": {"label":"物理","color":"#A9B6C4"}, … },
  "archetypes": [ {
    "id": "physical", "name": "物理队", "nameEn": "PHYSICAL", "tagline": "…",
    "mainComp": { "id": "physical-main", "name": "明河弭弗物理队", "tagline": "…",
      "ops": [ {"ref":"明河"}, {"ref":"弥弗"}, {"ref":"陈千语"},
               {"ref":"洁尔佩塔", "alternatives":["骏卫","黎风"]} ],
      "notes": ["…"], "source": "社区 1.7 配队（B站 / NGA / 社区攻略 · 用户整理）" },
    "subComps": [ /* 同结构；自由位写 {"kind":"flex","name":"补位"} */ ]
  } ],
  "characters": [ {
    "name": "米米诺", "file": "Mimino", "element": "physical", "archetype": "物理队", "archIds": ["physical"],
    "rarity": "5", "class": "辅助", "isNew": true, "tags": ["物理增伤","庇护","破防","脆弱"],
    "mainStat": "力量", "subStat": "意志", "lore": "…", "coreMechanic": "…",
    "skillPriority": "战技 > 终结技 > 连携技", "obtain": "活动赠送（满潜）",
    "substitute": "无米米诺可用黎风/骏卫过渡", "keyMaterial": "红矛叶×84",
    "avatar": "https://raw.githubusercontent.com/…/Mimino.png", "avatarLocal": "images/characters/Mimino.png",
    "equipment": [ { "name": "点剑轻装甲", "icon": null, "level": 70, "kind": "part" } ],
    "equipmentSource": "用户提供（未测试）", "warning": "未经测试 纯猜测",
    "comps": ["物理队·物理特化队", "物理队·开荒/萌新队"],
    "weapons": { "signature": ["明日之星"], "battlepass": [], "transition": [], "other": [] }
  } ],
  "weapons": {
    "明日之星": { "name": "明日之星", "icon": "https://…", "iconLocal": "images/items/item_….png",
                  "stats": {"base":"力量提升","sub":"终结技充能效率提升","skill":"强攻"},
                  "farmLocations": ["枢纽区","武陵城","首墩","雪松林"] }
  },
  "endfieldCC": { "active": false, "season": "", "tiers": [] },
  "arknightsCC": { "active": false, "season": "", "tiers": [] }
}
```

- **干员只在 `characters[]` 定义一次**（含装备/来源/武器名桶）；**武器只在 `weapons{}` 定义一次**（图标/属性/地点）；
  配队 `ops[]` 只放 `{ref, alternatives}` 或 `{kind:"flex"}`，不内嵌装备/武器/头像。`matrixTable` 已删除。
- 顶层 `changelog` 是数组（新的在前），页面**只渲染最新 1 条**。
- `isNew: true` 只有小刻、米米诺；洛茜 `false`。36 人按 `name` / `file` 去重。

### 当前六流派配队（B站/社区 1.7 最新整理）

| 流派 | 主方案 | 副方案 |
| --- | --- | --- |
| 物理队 | 明河 + 弭弗 + 陈千语 + 洁尔佩塔（备选：骏卫、黎风） | A 弭弗+明河+骏卫+陈千语 · B 弭弗+明河+米米诺+骏卫 · C1 管理员+陈千语+米米诺+骏卫 · C2 阿列什+陈千语+埃特拉+管理员（物理碎冰） |
| 自然队 | 提弗洛斯 + 小刻 + 诀（意志模式）+ 梨诺 | A 提弗洛斯+萤石+赛希+噗切娜 · B 伊冯+小刻+诀+洁尔佩塔 |
| 冰队 | 别礼 + 祀 + 汤汤 + 诀（意形态） | A 别礼+汤汤+赛希+佩丽卡（别汤赛佩） · B 伊冯+洁尔佩塔+埃特拉+管理员（竞速碎冰） |
| 电队 | 庄方宜 + 佩丽卡 + 梨诺 + 弧光（四号位也可补位） | A 庄方宜+佩丽卡+弧光+诀 · B 艾维文娜+佩丽卡+梨诺+弧光 |
| 火队 | 莱万汀 + 狼卫 + 秋栗 + 安塔尔 | A 莱万汀+佩丽卡+洁尔佩塔+补位（雷火剑） · B 莱万汀+卡缪+狼卫+艾尔黛拉（卡缪热启动） |
| 洛茜混伤队 | 洛茜 + 洁尔佩塔 + 佩丽卡 + 汤汤（备选：狼卫） | A1 洛茜+明河+诀+洁尔佩塔 · A2 洛茜+管理员+陈千语+佩丽卡 · B 洛茜+阿列什（钓鱼）+管理员+埃特拉（备选：陈千语） |

共 6 主方案 + 19 副方案（物理 3 / 自然 2 / 冰 3 / 电 2 / 火 4 / 洛茜 5）。原「明河+米米诺+诀+狼卫」物理主方案已移除；火队主方案改为 莱万汀+祀+诀+卡缪（备选狼卫）。逐条来源标 B站/NGA/TapTap/小黑盒 + 日期，页脚注明「社区汇总，非官方结论」。

---

## 我的 Box

- 首页与全角色页顶部 `.boxbar` 提供「手动勾选 / 文件导入 / 导出 Box / 清空 / 养成计划 (N)」；全角色页额外「只看已拥有」开关。数据存 `localStorage["endfield_owned_ops"]`（干员 `file` 字符串数组）。
- 弹窗只有两个页签：
  - **手动勾选**：36 人复选框，即时保存；页签内「粘贴名单导入」支持逗号/换行分隔，点「按名单勾选」匹配合并。
  - **文件导入**：`.json / .txt / .csv`，FileReader 本地读取、不发起网络请求；JSON 递归识别 name / cnName / charName / file / avatar / id，TXT/CSV 按逗号、空格、换行分隔；成功提示「已从文件导入 X 名干员，忽略 Y 个未识别项」，无匹配提示「未识别到本站干员，请检查格式或改用手动勾选」。
- **导出 Box**：复制名单到剪贴板并下载 `endfield-box.json`（含 owned / names），可再次文件导入闭环。
- **清空**：移除全部已选干员并写回 localStorage。
- 全角色页：已拥有高亮（左侧柠檬黄条）、未拥有降透明并标「未拥有」（仍可展开）；「只看已拥有」开关。

## 养成计划

- 全角色卡展开里勾选「加入养成计划」（`.char-body` 内，不会触发展开/收起）；上限 12 人；存 `localStorage["endfield_plan_ops"]`。
- 首页/全角色页顶部按钮「养成计划 (N)」打开面板：已选干员（可移除）、合并材料表（仅解析 `keyMaterial` 里带数量如「红矛叶×84」的，
  按材料累加；每行可填「已有」本地相减显示缺口，不落库）；无数量条目单列「材料待确认，以游戏内为准」；375px 下面板全屏不撑破。

## 装备多方案（equipmentVariants）

- `characters[].equipmentVariants`：`[{label,isDefault,items:[4×part],note}]`；单方案也转单元素数组、不显示标签。
- 9 名双方案：明河（脉冲套/动火散件）、洁尔佩塔（4长息/3点剑+1长息）、米米诺（长息套/4生物辅助）、小刻（3拓荒+1涉渊/3动火+1旧锋）、洛茜（3警用+1纾难/3警用+1生物辅助）、别礼（点剑+潮涌/拓荒+潮涌手甲+悬河供氧栓×2）、汤汤（碾骨套/清波套）、祀（应龙3件+纾难印章/应龙3件+长息散件）、提弗洛斯（涉渊重手甲低潜/主能力护板高潜）。
- 配队页标签点击原地切换 4 格（不刷新/不折叠/不跳页）；375px 标签可换行不撑宽；祀第 4 格禁止武器名（`


## 全角色页搜索与筛选

搜索框（干员名即时过滤）+ 星级（全部/6/5/4 星）+ 职业（全部/近卫/术师/先锋/重装/辅助/突击），可与属性锚点、只看已拥有叠加；375px 换行不撑宽。

## 危机合约卡片

两张卡改为 `<a target=_blank rel="noopener noreferrer">` 外链，角标「查看 PV ›」；`pvUrl` 优先，空则 B站官方搜索页兜底（不编 BV 号）；保留 active/season。

## 武器弹窗与辅助外链

- 武器弹窗保留：基础/附加/技能属性、刷取地点文字、刻写券提示、无数据「该武器基质刷取地点待确认」；
  新增两个新窗口外链「互动地图查看地点」→ `https://opendfieldmap.cn/`、「基质规划器」→ `https://ef.yituliu.cn/`，
  以及小字「外链为第三方工具，本站不内嵌地图。」；`priority` 字段有数据才显示「词条优先：…」，当前无数据故不显示。
- **补录武器基质数据（维护）**：当前有 27 把角色引用武器没有公开 stats/farmLocations，弹窗照常显示「属性待确认」与
  「该武器基质刷取地点待确认」，不编造词条与地点，也不隐藏整把武器。后续补到数据时，**只改 `comps.json` 里对应武器的
  `stats`（`base` / `sub` / `skill`）与 `farmLocations` 数组**，再跑 `python tools/inline_data.py` 更新内嵌快照并部署即可；
  **页面代码不动**（武器名、图标、弹窗与外链逻辑已就绪）。
- 每套配队（主方案 + 每张副方案）底部除「生成一图流」外新增「生成速览图」：750×420 横版海报
  （ENDFIELD // 1.7 + 队伍名 + 每名干员一行：头像/名字/武器/装备摘要 + 底部来源/日期/非官方），失败同样提示「截图生成失败，请直接截屏」。
- 每套配队要点旁有排轴工具外链（新窗口、第三方）：「在 Endaxis 中打开此轴」→ `https://www.end-axis.com/`、
  「RotPilot 轴提示」→ `https://github.com/HermesStar37/EndfieldRotPilot`。

## 图标与来源

| 类型 | 来源 | 本地镜像 |
| --- | --- | --- |
| 干员头像 | [Moonholder/JASM-GameAssets](https://github.com/Moonholder/JASM-GameAssets)（社区拆包） | `images/characters/`（36） |
| 装备 / 武器 | [endfield.wiki.gg](https://endfield.wiki.gg/) `Category:Gear images` / `Category:Weapon images` | `images/items/` |

**加载顺序（头像、武器、装备一致）**：`./images/...` 本地（`avatarLocal`/`iconLocal`）→ 远程 `avatar`/`icon`
（`data-raw`）→ 元素色块 + 名称首字。色块为绝对定位小尺寸（随容器缩放），只在 `.is-fallback` 时出现，不会压住
名字/星级/职业。重抓：

```bash
python tools/fetch_item_icons.py            # 缺的才抓，缓存 verify-out/wiki-icons.json
python tools/download_icons.py --verify
```

已知：大潘武器「榜样」wiki 无条目 → 首字回退并标「图标待补」；「拓荒增量供养拴」实为「拓荒增量供氧栓」；
「显赫声明」以 wiki cnname「显赫声名」为准；社区称呼「钓鱼」= 阿列什。

---

## Windows 启动器 / 发布

- 便携版（Release `v1.7-portable`）：Actions `build-exe.yml` 构建，`EndfieldComps17-portable.zip`（onedir + 内置离线页面）
  与 `EndfieldComps17.exe`（onefile）。启动器先播约 1.8 秒开场动画，再 `msedge --app` 打开站点，断网回退本地 `index.html`。
- 单文件版在部分本机会被 PyInstaller 自解包拦截，用便携包；未签名 exe 首次运行点「更多信息 → 仍要运行」。
- 推 `v*` tag 或手动 `workflow_dispatch` 触发构建；tag 时自动挂 Release 资产（离线包内页面随 tag 更新）。

---

## 验收

```bash
python tools/verify_data.py        # 数据 / 引用 / 单源 / 快照一致性 → RESULT PASS
python tools/inline_data.py --check
python tools/smoke_cdp.py          # Edge 无头 CDP：100 项
python tools/make_report.py        # 回填 P0-EXEC.yml（90 行 P0）/ P1-TARGETS.yml（10 项）
```

覆盖：首页/详情/全角色/海报/武器弹窗、新配队、更新按钮三态（loading/最新/有更新/拉取失败）、本地优先与回退、
375px 单列不重叠、数据单源、更新记录只显示最新 1 条、子路径部署等。

---

## 已知限制（如实）

- 角色档案：`skillPriority` 为职业通用建议（米米诺用给定值）；`keyMaterial` 除米米诺外与无记录的 `substitute` 写「以游戏内为准」；
  `lore` / `coreMechanic` 据元素、职业、功能标签与配队资料写成。
- 装备：全部干员均为 4 个 `part` 图标槽（无 `kind:"set"`、无占位图、无「通用散件」）；135 个物品图标统一为透明 128×128 PNG（`tools/process_icons.py` 复跑即可）；`equipmentSource` 标「用户提供 1.7 配装」；米米诺不再有「纯猜测」警告。
- 武器属性：矩阵 26 条 + 指定 15 条 + 「联结点」地点；其余武器 `stats`/地点为空，弹窗显示待确认，不编造。
- 纯静态前端不爬 B站、不写回仓库；新配队由外部流程整理进 `comps.json` 并提交，页面「更新」拉取最新提交。
- 不做版本切换 / 搜索 / 后端；布局数值由 CDP 实测，**观感由用户截图终检**。


## 管理员侧边栏与基建排班（view-riic）

- 排班页面：五个设施（总控中枢/会客室/培养舱/制造舱 Ⅰ/制造舱 Ⅱ），每卡 A/B 班、干员头像名称、工作时段、整体效率「待确认」、心情回复/消耗速率「待确认」、总控信赖位；顶部：森空岛同步、编辑名单、生产配置、生成排班、详细报告、保存、导出/导入 JSON。
- 手动排班校验：跨设施重复、同设施重复、A/B 时段重叠、未覆盖 24 小时、超过设施人数、结束早于开始；仅提示不阻止编辑。导入 JSON 先确认再覆盖；数据存 `ef_riic_schedule`、名单 `ef_riic_roster`，不含任一 token。
- 编辑名单来自 BOX 持有清单，可搜索/勾选；等级/精英化/基建技能接口未返回时显示「接口不支持」。生产配置只保存选择不推算产量；生成排班仅按既定规则给出「推荐方案」；报告固定显示效率/心情/等效产出「待确认」，注明「等效产出仅供参考，不等同实际物品数量。」，支持导出排班图与 JSON。
- 森空岛同步页：必须勾选服务条款与隐私政策才能生成二维码或导入凭证；扫码接口不可用显示「当前接口不支持扫码登录」；凭证导入作为备选经后端 `/api/skland/token` 转服务端内存会话，前端不写入 localStorage/URL/DOM/console；未返回字段显示「接口不支持/未知/待确认」，不做效率计算。


## RIIC-Web 轻量增强（2026-12-22）

- **全角色功能标签筛选**：从 `comps.json characters[].tags` 动态生成标签（含 破防/脆弱/治疗/充能/挂附着 等），多选组内 OR、与搜索/星级/职业/流派/只看已拥有叠加（AND），支持清除；375px 换行不撑宽。
- **使用帮助**：首页与我的 Box 提供「使用帮助」按钮，弹窗说明 Box 三种设置方式（手动勾选/文件导入/粘贴名单；森空岛同步需配置 Worker 代理）、装备备选切换、武器弹窗内容（基础/附加/技能属性、基质地点、第三方外链）与生成分享图（竖版海报/横版速览图）。
- **文件导入格式说明与示例文件**：Box 文件导入页签署名支持 `.json`（owned/names/weapons 示例）、`.txt`、`.csv`，提供「下载示例文件」生成 `endfield-box-sample.json`（现有数据中取 3 名干员与专武），不写用户数据；库存页 Box 导入区同样可下载。
- **我的 Box 模拟模式**：临时勾选/取消不写 localStorage；实时预览「可组队伍 X / 25」与缺员干员/缺失方案；退出模拟丢弃，点击「应用到我的 Box」才持久化并联动刷新。
- **范围说明**：仓库仅有终末地干员/武器/配队数据，本轮 4 项增强基于终末地数据实现，保留原有「明日方舟危机合约」外链卡片不变；不虚构明日方舟角色/Box 数据。
- **森空岛 Worker**：新增 `worker/skland-proxy.js` + `wrangler.toml`（Cloudflare Worker：`/qr/create`、`/qr/check`、`/auth/exchange`、`/box/fetch`、`/clear`、`/token`，签名在 Worker 内完成，凭证仅服务端内存）；前端未配置 `window.__SKLAND_PROXY_BASE__` 时隐藏扫码入口并引导手动/文件/粘贴，不再出现 405 红错与空白二维码框；移除假条款勾选，凭证仅提交给配置的代理。
- **专武基质补漏**：补 唤月（意志提升/攻击提升/附术；应龙关/首墩/源石研究园/供能高地）、玉中身、寒夜幽影、甜美交易、孤舟的公开攻略属性与地点；其余无公开数据武器保持待确认。


## RIIC-Web 直接移植（2026-12-22）

- **基建排班（帝江号）**：页面彻底替换为 Closure-RIIC/RIIC-Web 的终末地求解器：
  - `riic/` 内移植 `packages/endfield-solver`（`index.mjs`、`model.mjs`、`simulation.mjs`、`upstream/*`、`data/ship-data.mjs`，来源于 Arr_Solver pinned 455d7f17，去掉 Node 专用 `process.env` 调试开关）；
  - `riic/worker.mjs` 在 Web Worker 中运行 `solve` / `evaluateManual`；页面读取「我的 Box」已拥有干员（为空/示例时使用示例 Box 全部 36 人），可配置总控中枢/制造舱1/2/培养舱/会客室等级与制造布局，一键「自动排班」输出设施 → 班次 → 干员 → 加成/综合产出/心情消耗恢复结果表；支持「重新计算」「微调（改派后复用 evaluateManual 重验）」「导出 JSON」；不再提供手填 A/B 时间、待确认、接口不支持等空壳内容。
  - 求解器输出含总控中枢、会客室、制造舱1/2、培养舱与真实评分/产物；结果来自求解器，非手填或假数据。
- **森空岛同步（skland-kit 0.3.5 真实协议）**：
  - 新增 `server/skland-proxy.mjs`（Node 后端，`npm install && npm run skland-proxy`，默认 `127.0.0.1:8787`），直接依赖 `skland-kit@0.3.5`：真实数美设备 dId、HMAC-SHA256+MD5 签名、`gen_scan/login → scan_status → token_by_scan_code → grant → generate_cred_by_code`，用 `getBinding` + `getEndfieldDetails` 拉取终末地干员/等级/精英化/设施等级并映射 36 名干员；token/cred 仅保存在 Node 进程内存，TTL 清理，不返回前端、不写日志/localStorage/URL。
  - `worker/skland-proxy.js` 改为薄转发 Worker（环境变量 `SKLAND_BACKEND_URL` 指向 Node 后端；未配置返回中性 503），不再使用随机 dId/假签名；`wrangler.toml` 保留配置说明。
  - 前端仅配置 `window.__SKLAND_PROXY_BASE__` 后启用扫码入口；未配置时隐藏扫码/假条款入口，保留手动勾选/文件导入/粘贴名单兜底；中性失败提示，不出现 405 红错/空白二维码白框。
  - 凭证导入格式为 `cred,token`（skland-kit/RIIC-Web 导出的完整凭证），仅提交给配置的代理。
- **构建门禁修复**：`tools/build.py` 在正式蓝图/矿点为空时记录“建设中”提示但不再阻断，保留 GitHub Pages 正常发布；冒烟由 CI 独立步骤执行。




## 森空岛代理部署与启用（Render / Vercel / 任意 Node 托管）

- 后端 `server/skland-proxy.mjs`：监听 `0.0.0.0:$PORT`（默认 8787）；CORS 允许 `https://gggg2456.github.io`、`http://localhost:*`、`http://127.0.0.1:*` 并处理 OPTIONS；`GET /health` 返回 200 供平台探活；`/api/skland/qr/create|qr/check|auth/exchange|box/fetch|token|clear` 使用 `skland-kit@0.3.5` 的真实设备 dId、HMAC-SHA256+MD5 签名与扫码三步；token/cred 仅进程内存、TTL 清理、不写日志、不返回前端。
- 部署方式：Render 直接使用根目录 `render.yaml`（Web Service，启动 `node server/skland-proxy.mjs`，health check `/health`）；Vercel 使用根目录 `vercel.json`（`@vercel/node` 指向 `server/skland-proxy.mjs`）；任意 Node 平台执行 `npm install && npm start`（或 `npm run skland-proxy`）。
- 前端启用两种方式：
  1. 在 `index.html` 的 `window.__SKLAND_PROXY_BASE__ = ""` 处回填真实 HTTPS 地址；
  2. 直接打开「我的 Box → 森空岛同步」，在弹窗「代理地址」里填写服务地址（如 `http://127.0.0.1:8787` 或已部署的 HTTPS 地址）并点击「保存代理地址」，保存到 `localStorage["ef_skland_proxy_base"]`（优先级高于页面默认值）。
- 用户端「森空岛同步」弹窗只保留登录功能：扫码登录（二维码/120 秒倒计时/轮询）与代码/凭证输入；登录前必须勾选协议（默认不勾选）：《用户协议》《隐私政策》可点开，未勾选时扫码/凭证按钮锁定并提示「请先阅读并同意《用户协议》与《隐私政策》。」；协议内容为本工具为社区非官方工具、与鹰角网络/森空岛无隶属关系，凭证仅用于获取当前账号干员 Box、不保存账号密码，仅提交给配置的同步后端并在服务端内存短期使用、不写入浏览器持久存储/URL/日志，用户可随时断开会话/清空 Box，手动勾选/文件导入无需登录。
- 未配置/连不上时显示中性提示「请先启动或部署 skland-proxy 后端，或填写可用的 HTTPS 代理地址；也可改用手动勾选 / 文件导入。」，不出现部署引导、405 红错、空白二维码框、假条款勾选；手动勾选/文件导入/粘贴名单继续兜底。
- 登录弹窗不再显示「代理地址」；站长通过 `window.__SKLAND_PROXY_BASE__` 内置默认地址（当前 Netlify），调试时仍可写入 `localStorage["ef_skland_proxy_base"]` 覆盖；扫码登录与代码/凭证输入（data.content / OAuth 代码 / cred,token）始终可见；未配置/失败只显示中性提示，不出现 405 红错、空白二维码框、假条款勾选；手动/文件/粘贴名单兜底。
- 凭证输入支持 `data.content` 原始 JSON、单独 OAuth 代码或 `cred,token` 完整凭证；提交给配置的代理后由后端换取会话并写入 Box。

## 用户端森空岛登录体验

- 左侧栏底部固定账号入口：未登录显示「未登录」+「账号登录 / 森空岛同步」；已同步显示「森空岛已同步 · 已拥有 X / 36」，点击直接打开同步弹窗；同步成功实时更新，清空 Box 恢复未登录。
- 登录弹窗结构：协议同意区 → 扫码登录 → 代码 / 凭证输入 → 「高级设置」折叠区（代理地址覆盖，默认收起）。
- 协议同意：默认不勾选；未勾选时「生成二维码」「刷新二维码」「导入凭证」锁定并提示「请先阅读并同意《用户协议》与《隐私政策》。」；《用户协议》《隐私政策》可点开，内容与真实行为一致。
- 普通用户弹窗不出现任何 Render/部署按钮或文案；部署说明仅保留在 README。
- 中性失败提示：`请先启动或部署 skland-proxy 后端，或填写可用的 HTTPS 代理地址；也可改用手动勾选 / 文件导入。`
- 站长回填 `window.__SKLAND_PROXY_BASE__` 后，所有用户直接勾选协议即可扫码/贴凭证同步。


## B站指定 UP 终末地 1.7 蓝图抓取

- 数据源仅限三位 UP：魔法ZC目录、流星飞（MR流星飞）、萧然Q（萧然）；确认视频：BV1WVzWBuEoF、BV1sfzxBjEhJ（魔法ZC）；BV1j1yBzwE8z / BV12xy6zXEuN（流星飞重建/水坝阶段，BV12 为国际服复刻并已按 EF01 规范化）；BV1E6yBzvEk1、BV16QCbzGEyR（萧然Q 重建一/二/三阶段、应龙关与武陵毕业基建，b23.tv/NVgREgl → BV16QCbzGEyR 并注明实际 B 站作者）。蓝图库已按地图/地区拆分为 73 张蓝图卡片（64 个唯一码，新手 11 张），详见下文。
- 抓取脚本 `scripts/fetch_bilibili_blueprints.mjs`（Node，非前端直连）：按 UP 关键词调用 B 站搜索接口 `web-interface/search/type?search_type=video&order=pubdate`（每 UP 最多取 10 条）、逐条 `view` 详情与 `reply` 评论区提取 EF01 蓝图码；请求间低频 sleep，触发 -352/-412 时保留已有确认结果不清空；结果落盘为 `blueprints.json`（字段：`up, title, bvId, videoUrl, region, output, blueprintCodes, notes, sourceDate`）。运行：`node scripts/fetch_bilibili_blueprints.mjs --sleep 1000 --limit 10`。
- `tools/build.py` 直接读取 `blueprints.json` 生成蓝图库静态数据；`tools/verify_data.py` 校验仅三位 UP、BV 链接一致、蓝图码 EF01 格式与无码标注「码在简介/评论区」。
- 蓝图库卡片展示 UP 主、区域/产物、蓝图码（点击一键复制）、查看原视频（新窗口 B 站外链，不内嵌视频、不弹地图）；无公开蓝图码条目只显示视频链接并标注「码在简介/评论区」。


## 技能 Wiki 与基建求解器增强

- 技能 Wiki（主导航「技能 Wiki」）：从 RIIC-Web / ship-data 提取 35 名终末地干员帝江号技能；构建时写入 `window.__BUILD_STATIC__.wiki`。支持按星级（6/5/4）、职业、工作房间（总控中枢/会客室/制造舱/培养舱）、技能标签与关键词（干员名/技能名/效果）筛选、清除筛选；卡片显示真实头像、干员名、星级、职业、房间标签、技能名、解锁阶段（E1/E3…）与效果描述；手机端筛选横向滚动不撑宽。
- 基建排班（帝江号）：浏览器 Web Worker 运行 RIIC-Web 终末地求解器；输入支持「我的 Box」或「使用示例 Box」、精英化阶段（跟随账号/Box 或 E0–E4）、设施等级、制造布局、产物优先级与培养舱产物槽位配置；输出排班表（设施/班次/干员/加成/产出/心情消耗恢复），支持重新计算、微调（`evaluateManual` 重验）、导出 JSON。
- 森空岛同步入口在侧栏底部与「我的 Box」始终可见，支持扫码/凭证与手动/文件/粘贴兜底；未配置后端时仅显示中性提示，不出现部署引导、405 红错或空白二维码框。
- **移动端导航与首页**：≤679px 显示「☰ 导航」抽屉按钮与遮罩，侧栏滑入抽屉，点击导航/遮罩/Esc 自动收起；首页移除重复“欢迎管理员”大卡与“无后端”矛盾文案，副标题改为「静态网页｜数据随打包构建更新｜蓝图与排班离线可用」。

## 蓝图地图/地区分类与新手蓝图

- `blueprints.json` 按地图/地区拆分为 11 条（来源仍为三位指定 UP 的 6 个确认视频，73 个码位组合去重后 64 个唯一码）：四号谷地、武陵（武陵城/首墩/旧水坝）、北部禁区（重建禁区/水坝亚服）、应龙关。
- 每条记录含 `map`（大地图）、`region`（地区）、`items`（每个蓝图码的中文名称、code、是否新手）与 `blueprintCodes`；卡片显示地图/地区与每个码的名称，一键复制。
- 蓝图库新增「全部地图」筛选与「新手蓝图」分类：新手码（前期/中期简易基地、植物自循环、热能池、低/中容电池等）标注「新手」并可在分类中单独筛选。

## 视觉增强与交互优化

- 已删除矿点查询页面（导航、视图、首页统计/快捷入口、弹窗与相关脚本全部清理）。
- 新增 8 项轻量视觉增强：流体导航高亮、卡片鼠标追光、滚动错落浮现、卡片原位全屏展开（⤢ 按钮，Esc/遮罩关闭）、磁吸按钮、一键总览面板（点击导航）、六大流派 3D 透视轮播（已按要求删除底部玻璃停靠栏）；375px 下不横向溢出。
- 蓝图库按地图/地区拆分并加入新手蓝图：11 条分组（四号谷地/武陵/北部禁区/应龙关等）、每个码显示中文名并可复制、新手码带「新手」标签与「新手蓝图」分类筛选，原视频外链与 6 个 BV 来源全部保留。

## 活动倒计时与全站搜索

- 首页新增「活动倒计时」卡片：读取 `comps.json` 的 `activityCountdown`（若提供）或本机 `localStorage["ef_event_end_at"]`，每秒刷新「距活动结束：X 天 HH:MM:SS」；未设置官方时间时显示「活动时间待公布」，可在卡片内设置本机提醒时间，不编造官方日期。
- 侧边栏新增全站搜索框：一次搜索干员、武器、配队流派、基建蓝图（地图/地区/码/中文标签）、技能 Wiki 与页面；结果按类分组，点击干员跳全角色筛选、武器打开基质弹窗、蓝图打开详情、技能跳 Wiki 筛选、页面直接切换。

## Vercel 免费部署（无需信用卡；仅代码/凭证同步）

- Vercel Serverless 无法稳定保存扫码轮询内存会话，因此本部署只推荐用「代码 / 凭证输入」（`data.content`、OAuth 代码或 `cred,token`）；「生成二维码」会返回中性提示「当前部署不支持扫码轮询，请使用下方代码/凭证输入；如需扫码请使用本地常驻 Node 后端」。
- 步骤：打开 `https://vercel.com/new/clone?repository-url=https://github.com/gggg2456/endfield-comps-17`（或 Vercel 控制台 New Project 选该仓库）→ 用 GitHub 登录 → 直接 Deploy（不要改 Build Command；`vercel-build` 已跳过构建，`vercel.json` 已把全部路由交给 `server/skland-proxy.mjs`）→ 得到 `https://xxxx.vercel.app`。
- 打开 `https://xxxx.vercel.app/health` 应为 200；回到站点「我的 Box → 森空岛同步」，代理地址填该 Vercel 地址并保存；粘贴凭证即可同步干员（无需扫码）。扫码请在本机运行 `npm start` + 代理地址 `http://127.0.0.1:8787`。
- `vercel.json` 若被 Vercel 新版识别异常，可在项目 Settings → Build & Development Settings 选择 Framework Preset: Other，Root Directory `./`，Build Command 覆盖为 `echo skip`，Output Directory 留空后重新部署。

## Vercel 后端已回填

- 前端默认代理地址已设为 `https://endfield-comps-17.vercel.app`（弹窗「代理地址」仍可手动覆盖，优先级更高）。
- CORS 白名单已加入 `https://endfield-comps-17.vercel.app`。
- 访问 `https://endfield-comps-17.vercel.app/health` 应返回 `{"ok":true,...}`；二维码轮询在 Vercel Serverless 下不可用，请使用「代码 / 凭证输入」同步干员。
- 若该 `*.vercel.app` 域名在本地网络打不开，属于网络可达性问题，可改用本地 `npm start` + 代理地址 `http://127.0.0.1:8787`，或后续绑定自有正式域名。

## Netlify 免费部署（无需信用卡；仅代码/凭证同步）

- 当前 `*.vercel.app` 域名在部分网络不可达（DNS 被解析到受限地址），已移除 Vercel 默认代理地址；前端恢复空默认，仍可在弹窗「代理地址」手动填写。
- 新增 `netlify.toml` 与 `netlify/functions/skland.mjs`（Netlify Functions v2，复用 `server/skland-core.mjs`）：`/api/skland/*` 与 `/health` 由函数处理，代码/凭证同步在单次请求内完成；扫码轮询在 Serverless 下返回中性提示「当前部署不支持扫码轮询，请使用下方代码/凭证输入；如需扫码请使用本地常驻 Node 后端」。
- 部署步骤：打开 `https://app.netlify.com/start/deploy?repository=https://github.com/gggg2456/endfield-comps-17` → GitHub 登录授权 → 直接 Deploy（Build command 保持 `echo skip`，Functions 目录 `netlify/functions`）→ 得到 `https://xxxx.netlify.app`；打开 `/health` 应为 200；把该地址填入站点弹窗「代理地址」即可用凭证/代码同步。

## Netlify 后端已部署并回填

- 前端默认代理地址：`https://gilded-vacherin-d51c84.netlify.app`（`window.__SKLAND_PROXY_BASE__`）；登录弹窗不显示代理地址，调试可通过 `localStorage["ef_skland_proxy_base"]` 覆盖。
- 实测 `GET /health` 与 `/api/skland/health` 返回 `{"ok":true,"service":"skland-proxy","runtime":"node","backend":"skland-kit","version":"0.3.5"}`；CORS 预检对 `https://gggg2456.github.io` 返回 204，`Access-Control-Allow-Headers: Content-Type, Accept, X-Session-Id`。
- Netlify 扫码：已实现无状态扫码（`statelessQr`）：`/qr/create` 返回设备 dId，`/qr/check` 在确认后于同一次请求内完成换取会话与拉取角色卡，不向浏览器返回 scanCode/token/cred；前端用 `vendor/qrcode.js` 将 `hypergryph://scan_login?...` 转成二维码图片显示。若 Netlify 函数超时或上游失败，请改用「代码 / 凭证输入」或本地常驻后端扫码。
- 注意 Netlify 新站点默认 Private（401 Login Redirect），需在 Site configuration → General → Visitor access 改为 Public。

## 导航精简与蓝图关注合并

- 已删除「搜索候选」页面、导航入口、视图与首页快捷卡；`更多 / 建设中` 分组不再存在，主导航为：首页、配队、基建排班（帝江号）、技能 Wiki、基建蓝图库、BOX & 库存。
- 「蓝图关注」已合并进「基建蓝图库」页面底部（作者关注、候选导入、核对/排除区），不再单独占导航页。
- 首页「快捷功能」补齐全部模块：配队归档、技能 Wiki、基建蓝图库、基建排班、BOX & 库存、全站搜索。
- 首页删除「森空岛账号同步」区域；森空岛入口保留在侧边栏底部「账号登录 / 森空岛同步」。
- 修复蓝图库只显示首屏 6 张、下方空白：滚动浮现观察器在重绘后重新观察未显示卡片。

- 首页六大流派已放入顶部 3D 透视轮播（6 张可点击卡片 + 6 个流派标签），点任意流派/标签直接跳转到对应配队筛选；下方重复的「六大流派」列表已删除。

- 扫码确认链路改为 Netlify Blobs 持久化分步会话（create → check 单次上游 → auth/exchange 3 次 → box/fetch 2 次），不再依赖单个函数实例内存；扫码中途跨实例不丢会话。
- 首页活动区恢复并升级：多活动倒计时卡片 + 活动流程图（进度条/当前时间线/官方公告链接）；时间按官方公告服务器时间 UTC+8 整理，未公布结束时间显示待公布。
