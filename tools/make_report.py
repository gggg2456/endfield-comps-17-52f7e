#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 smoke_cdp.py 的实测结果写成验收产物：P0-EXEC.yml + P1-TARGETS.yml。

原则：只抄实测值，没有实测就不写 PASS。运行顺序：

    python tools/verify_data.py
    python tools/smoke_cdp.py
    python tools/make_report.py
"""
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPORT = os.path.join(ROOT, "verify-out", "smoke-report.json")

# id -> (assert 一句话, expect 可观察结果)
P0 = {
    "P0-01": ("骨架文件与头像/物品目录齐全", "全部骨架文件存在、36 张头像在 images/characters"),
    "P0-02": ("comps.json schema / 引用 / 单源校验", "verify_data.py 打印 RESULT PASS 且 exit 0"),
    "P0-03": ("36 张头像存在且大小写与 file 一致", "36/36 文件名精确匹配、228×282 且 >10KB"),
    "P0-04": ("头像/武器图标双链与本地文件一致", "avatar/avatarLocal 与 file 对应、本地图标文件齐全"),
    "P0-05": ("首页渲染 6 张流派卡且读 comps.json", "6 张、data-source=json"),
    "P0-06": ("桌面网格 3 列、gap 20px", "列数=3、gap=20px"),
    "P0-07": ("卡片内边距 20px", "computed padding=20px"),
    "P0-08": ("点卡片进入对应流派详情", "物理队 → 主方案「明河弭弗物理队」"),
    "P0-09": ("干员卡片三段式布局（头像 64px）", "头像 [64,64]、装备格 4、武器组 ≥2"),
    "P0-10": ("点副方案原地展开配队", "aria-expanded=true、高度>40px、含干员卡"),
    "P0-11": ("再次点击收起副方案", "aria-expanded=false、高度=0px"),
    "P0-12": ("详情页可返回流派总览", "home 可见、arch 隐藏、6 张卡"),
    "P0-13": ("配队页本地图标全部解码成功", "naturalWidth>0 数 == 总数"),
    "P0-14": ("头像失败回退：小尺寸色块首字、不盖名字", "display=grid absolute、字号≤容器一半、不与名字重叠"),
    "P0-15": ("桌面 1440 无横向溢出", "scrollWidth-clientWidth ≤ 1px"),
    "P0-15b": ("手机 390 单列无横向溢出", "列数=1、溢出 ≤1px"),
    "P0-16": ("入场动画逐张 +60ms 阶梯", "animation-delay 0/0.06/…/0.3s"),
    "P0-17": ("悬停：柠檬黄边框 + 上移 2px / 150ms", "border=rgb(232,255,89)、translateY=-2px"),
    "P0-18": ("流派页切换 180ms 淡入淡出", "view transition-duration=0.18s"),
    "P0-19": ("副方案展开 200ms max-height 过渡", "sub-body transition-duration=0.2s"),
    "P0-20": ("prefers-reduced-motion 全量降级", "matchMedia=true、动画/过渡 ≤1ms"),
    "P0-21": ("主流程无 console/JS 错误", "error 级事件 = 0"),
    "P0-22": ("file:// 双击直开走内置快照", "卡片=6、data-source=snapshot"),
    "P0-23": ("无外部运行时依赖", "外部资源引用 0 处，仅 data: favicon"),
    "P0-24": ("配队 DOM 干员集合 == comps.json 引用", "DOM 集合与 ref+备选+补位一致"),
    "P0-25": ("明河/小刻/米米诺 三张卡片数据完整", "装备、武器分组正确；米米诺无「纯猜测」红字"),
    "P0-26": ("干员卡装备来源与汇总说明", "卡内来源 ≥3 条、汇总含更新说明"),
    "P0-27": ("过期提示 14/30 天两级", "0 天隐藏、20 天 is-warn、40 天 is-stale"),
    "P0-28": ("README 写清改数据三步", "命中 inline_data.py / comps.json / 刷新 / 三步"),
    "P0-29": ("首页无基质一图流、有「全部角色」入口", "#matrix-block 不存在、#open-chars 文案正确"),
    "P0-30": ("危机合约两张卡改外链「查看 PV ›」", "2 张 A 标签、新窗口 _blank+noopener、href 非空（不留死链）"),
    "P0-31": ("一图流海报 750 宽、高度自适应", "PNG 750×1000–2600、dataURL >20KB"),
    "P0-32": ("无数据武器弹窗显示待确认", "唤月 → 属性待确认 + 刷取地点待确认 + 无地图"),
    "P0-33": ("有数据武器弹窗：属性+地点+刻写券提示", "十二问 → 敏捷/攻击/附术、供能高地、无外链"),
    "P0-34": ("配队页装备固定 4 格图标槽（真图）", "梨诺 4 槽（长息装甲/重手甲/重护板/加固板）img=4、套装块 0"),
    "P0-35": ("装备/武器图标落地本地（榜样已标注）", "装备部件与角色引用武器本地图标齐全"),
    "P0-36": ("海报失败时提示「截图生成失败，请直接截屏」", "html2canvas 不可用时弹窗出现该文案"),
    "P0-37": ("file:// 直开海报有确定结果", "出图或兜底文案，不卡住"),
    "P0-38": ("全页不再出现「未收录」", "6 流派+副方案展开后出现 0 次"),
    "P0-39": ("配队页点武器整块弹属性+地点", "显赫声名：属性正确、地点供能高地、无地图链接"),
    "P0-40": ("配队页每把武器都能点开", "有词条或无数据提示，二者必有其一"),
    "P0-41": ("无套装指令块：全部 4 格图标槽", "自然队 12 张干员卡全部 4 格、套装块 0、空槽 0、套装文字 0"),
    "P0-42": ("/<repo>/ 子路径部署不踩根路径", "子路径打开：6 卡、source=json、图标全载、0 报错"),
    "P0-43": ("配队引用干员装备全部补齐", "装备为空 0 个；页面未知/未收录 0"),
    "P0-44": ("武器弹窗显示基础/附加/技能属性", "显赫声名：敏捷提升/物理伤害提升/残暴"),
    "P0-45": ("无数据武器弹窗文案", "唤月 → 该武器基质刷取地点待确认"),
    "P0-46": ("全部角色页：36 卡默认折叠 + 属性锚点 + 星级/职业筛选 + 搜索", "桌面 4 列、属性 8 锚点、星级 4 项、职业 7 项、#char-search"),
    "P0-47": ("首页全角色装备武器速查表", "36 行、表头角色/装备/武器、390 下横滑"),
    "P0-48": ("全角色卡展开显示所有字段", "米米诺：文案/主副能力/机制/优先级/获取/平替/材料/配队/武器"),
    "P0-49": ("1.7 NEW 仅小刻、米米诺", "洛茜无 NEW"),
    "P0-50": ("全角色页不渲染装备/立绘/潜能", "装备类节点 0、潜能 0、头像数=卡片数"),
    "P0-51": ("全角色页锚点筛选", "全部/物理/混伤/1.7NEW 结果正确"),
    "P0-52": ("关联配队跳转到流派详情", "明河 → 物理队/明河弭弗物理队/干员顺序正确"),
    "P0-53": ("全角色页武器弹窗", "明日之星：三属性+四地点+刻写券提示"),
    "P0-54": ("375px 全角色页可用", "1 列、溢出 0、折叠/展开正常"),
    "P0-55": ("补齐 3 人武器 + 大潘图标待补", "卡契尔/埃特拉/阿列什武器齐全、有 stats 的带 stats"),
    "P0-56": ("危机合约 active/pvUrl 生效；pvUrl 空走搜索兜底", "active=true 标签进行中·测试赛季；pvUrl 优先，空 pvUrl 走 search.bilibili.com"),
    "P0-57": ("海报功能保留", "6 流派共 25 个生成一图流按钮（6 主+19 副，4+3+4+3+5+6）"),
    "P0-58": ("本地优先：头像与武器图标走 ./images/", "36 头像本地且加载成功、武器图标全本地"),
    "P0-59": ("375px 单列；头像 40–48；色块不盖名、标签不溢出", "单列、字号≤容器一半、不重叠"),
    "P0-60": ("数据单源：配队只放引用、角色/武器各定义一次", "36 干员唯一、56 武器单表、无 matrixTable"),
    "P0-61": ("更新记录只显示最新 1 条；顶部「更新」按钮就位", "footer 1 条最新；#update-btn 在 meta 行；无假按钮"),
    "P0-62": ("1.7 新六流派配队 6 主 + 19 副", "物理 3 副/自然 2/冰 3/电 2/火 4/洛茜 5；火队主 莱万汀/祀/诀/卡缪(备选狼卫)；旧有毒物理清除；来源含平台+日期"),
    "P0-63": ("装备/武器图标本地优先，失败回退小色块", "src 为 ./images/items；回退首字字号≤12px 不超出"),
    "P0-64": ("「更新」按钮：loading 态 + 已是最新提示", "点击瞬间禁用「更新中…」→「当前已是最新（1.7 · 2026-12-20）」"),
    "P0-65": ("「更新」按钮：拉到新数据重渲染全站", "夹具改 comps.json 后提示「已更新至 1.7 · 2026-12-21」、页面更新"),
    "P0-66": ("「更新」按钮：拉取失败回退快照并提示", "提示「拉取失败，已使用内置数据」、data-source=snapshot"),
    "P0-67": ("六流派每名干员 4 格真实图标槽 + 武器（多方案标签）", "100 张干员卡全部 4 格、套装块 0、placeholder 0；明河 2 个方案标签；陈千语/洁尔佩塔/弭弗部件正确"),
    "P0-68": ("武器弹窗两个第三方外链+说明（无 priority 不显示该行）", "opendfieldmap.cn / ef.yituliu.cn 新窗口、第三方工具说明、嵌入地图 0"),
    "P0-69": ("我的 Box 入口、手动勾选、持久化与清空", "首页+全角色页可见；勾选 2 人写入 endfield_owned_ops，刷新保留，清空归零"),
    "P0-70": ("我的 Box 全站联动", "拥有 4 人：全角色 已拥有/未拥有+只看已拥有；配队显示缺员不删队；首页仅显示可组"),
    "P0-71": ("同步实验页签提示/中性失败文案/默认手动/凭证不落盘", "页签顺序 手动勾选/文件导入/森空岛凭证/UID 查询；成功文案；失败中性提示无 is-err；凭证不落盘"),
    "P0-72": ("养成计划：勾选/持久化/材料汇总与缺口/上限", "米米诺+梨诺持久化；红矛叶 84 已有 80 → 缺口 4；梨诺列待确认；第 13 人提示上限"),
    "P0-73": ("横版速览图 750×420 + 竖版保留 + 失败提示", "速览图 PNG 750×420、下载 -overview.png；竖版仍 750×1182；失败提示出现"),
    "P0-74": ("排轴工具外链", "每套主/副方案都有 Endaxis 与 RotPilot 外链，target=_blank + noopener"),
    "P0-75": ("375px 下 Box/养成计划/速览图不撑破", "勾选不收起卡片、页面溢出 0；Box 弹窗/计划面板 375px 宽；速览图显示 301px"),
    "P0-76": ("无公开数据武器保持待确认；改 JSON+inline_data 后弹窗显示新属性/地点", "引用武器无 stats 27 把且 farmLocations 空；夹具改「唤月」后弹窗显示新属性/地点、无待确认、外链 2、iframe 0"),
    "P0-77": ("全站装备 100% 真实图标：128×128 透明 PNG、无占位/套装/假名；375px 2×2", "图标 132 个均 128×128 透明；物理主 16 图全载、gicon 40px/contain/背景 #1B1F24；弭弗 4 真图；页面无 placeholder/套装/通用散件/纯猜测；375px 溢出 0"),
    "P0-78": ("未设置 Box 只给引导不出「缺：」；设置后才显示缺员", "未设置：引导按钮/文案齐、缺：0、cannot-run 0、各 miss 0；设置 4 人后：卡片「缺：」、miss-line、sub-miss≥1、oc-miss≥1"),
    "P0-79": ("装备多方案 equipmentVariants 原地切换", "9 名双方案；明河 主推/备选 原地换 4 格不跳页；单方案无标签；祀无悠久传承；375px 不撑宽"),
    "P0-80": ("武器基质补全（赤缨/幻想苦痛/典范/灯火使命/镀红祝福/显赫声名）", "6 把三词条+地点正确；赤缨弹窗 巧技+三地点、外链 2、iframe 0、刻写券提示"),
    "P0-81": ("我的 Box 文件导入/粘贴名单/导出 endfield-box.json 闭环", "txt 导入 2 名忽略 1；粘贴匹配 2；导出 names=明河/米米诺/陈千语 并可再导入 3 名；坏文件给未识别提示"),
    "P0-82": ("未设置 Box 示例预览（不写存储）与设置后补强建议", "示例预览 36 已拥有、灰卡 0、缺：0、localStorage 不写；退出归零；补强建议 8 条含 补上/参与"),
    "P0-83": ("全角色页搜索 + 星级/职业筛选可叠加", "搜索明=明河；6星=19；6星+近卫=5；物理 11；375px 溢出 0、不撑宽"),
    "P0-84": ("顶部 7 入口导航与 5 个占位视图", "7 项标签正确；5 个新视图仅「功能开发中」且初始隐藏；切换仅 1 个可见、scrollY=0、高亮正确；375px 横向滚动不撑宽"),
    "P0-85": ("BOX & 库存页：BOX 设置 + 资源库存", "两页签；页面级勾选/粘贴/文件导入/导出/清空/养成计划与 ef_box_extra 字段；资源 8 类 34 行、null/0 区分、搜索/分类/批量保存/导入导出 JSON、刷新持久化；375px 溢出 0"),
    "P0-86": ("基建蓝图库：按地图/地区分组、新手蓝图分类、码中文名/一键复制、原视频外链、筛选/搜索/表格与 375px", "73 张蓝图卡片按地图/地区拆分（四号谷地/武陵/北部禁区/应龙关，含武陵城/首墩/旧水坝/应龙关/重建禁区/水坝亚服）；每个码带中文标签；新手卡 11 张+11 个新手徽标；6 个 BV 外链 target=_blank；复制成功 toast；地图/UP/新手/按码搜索/表格视图正常；无 iframe/地图；375px 溢出 0"),
    "P0-87": ("矿点查询页面已删除：导航/视图/首页统计与入口/弹窗/JS 残留均清空", "导航无矿点地图、无 view-oremap、无 ore-modal、首页无矿点统计与快捷卡；页面无矿点地图/矿点待核对/ORE MAP/openOreModal/renderOreMap 残留"),
    "P0-88": ("体检中心：角色联动基质、词条/消耗汇总+库存缺口、筛选/视图、详情、导出、预留、375px", "HEALTH_CHARACTERS 13 人+HEALTH_MATRIX_LIST 14 条；明河→2 条唤月基质；汇总 源石矿 200/100/100、钢 40/40/0、谷地券 200/0/200、培养皿 4/未录入/4；详情成本/备注/扣除 disabled；导出 hm-001-matrix.json；候选占位；375px 溢出 0"),
    "P0-89": ("蓝图关注：默认作者/增删、导入候选、分类排序（真实热度）、候选/核对/排除、热度待确认、375px", "默认 10 作者；增删 11→10；导入 4 条 fixture 分类=新手开荒/重建禁区/优化衍生/武陵完整体；最新/score 排序正确；候选→核对→排除分区；缺失热度显示「热度待确认」；375px 溢出 0"),
    "P0-90": ("首页着陆页：Hero/概览统计/流派导航跳转筛选/快捷卡/森空岛入口/页脚，无配队正文与速查表", "概览 4 项（干员/武器/流派/蓝图）；流派卡 6、快捷卡 5；流派跳转筛选、快捷跳蓝图；375px 溢出 0"),
    "P0-91": ("基建排班（帝江号）：RIIC-Web 求解器 Worker、名单/精英化/设施等级/产物配置、结果表、微调、重算、导出、375px", "配置 5 设施等级+布局+精英化+产物优先级+培养槽；示例 Box 求解 9 行结果含总控/会客室/制造舱/培养舱、心情/校验/评分；无待确认/手填空壳；导出无 token；微调/重算；375px 溢出 0"),
    "P0-92": ("森空岛用户端：协议未勾选阻断/可点开真实条款、无部署内容、代理地址输入、侧栏登录入口、中性提示、凭证不落地", "侧栏未登录入口；弹窗无 Render/部署内容、协议默认未勾选且按钮锁定；登录弹窗不显示代理地址；未勾选提示协议；未配置只给中性提示且无请求/无图/无红错；保存代理覆盖；凭证导入后侧栏显示已同步 1/36、凭证不落盘；清空 Box 恢复未登录"),
    "P0-98": ("视觉增强：流体导航/卡片追光/错落浮现/原位展开/磁吸按钮/一键总览/透视轮播/玻璃停靠栏与 375px", "玻璃停靠栏已删除；总览 6 卡；透视轮播 4 张 perspective 900px；追光/浮现/磁吸/流体导航/展开按钮存在；原位展开/关闭正常；375px 溢出 0"),
    "P0-99": ("活动倒计时（可设置并每秒更新）与全站搜索（干员/武器/流派/蓝图/技能/页面）", "倒计时卡片可设置时间并显示距活动结束 X 天 HH:MM:SS；全站搜索命中干员 6、武器/蓝图/技能 Wiki 分类；点击干员跳全角色并筛选、点击蓝图打开详情；375px 溢出 0"),
    "P0-93": ("全角色页功能标签多选筛选（OR 组内、与搜索/星级/职业叠加）与 375px", "30 个标签含破防/脆弱/治疗/充能/挂附着；破防 5 人；+脆弱 OR 5；+6星 3；+搜索明河 1；清除恢复 36；375px 溢出 0"),
    "P0-94": ("使用帮助弹窗：Box 三方式/装备备选/武器弹窗/分享图，可关闭", "首页入口打开弹窗；4 节内容齐全；武器属性/海报说明；关闭按钮生效"),
    "P0-95": ("Box 文件导入格式说明（json/txt/csv）+ 示例文件下载（3 干员+武器，不落盘）", "文件页签格式说明与示例；下载 endfield-box-sample.json 含 3 名干员/3 把武器；不写 localStorage；库存页示例按钮存在"),
    "P0-97": ("技能 Wiki：35 名干员基建技能，星级/职业/房间/标签/关键词筛选，头像/解锁阶段/描述与 375px", "35 名干员、13 个技能标签；房间含总控中枢/会客室/制造舱/培养舱；6 星 19 人、术师 5 人、制造舱 46 条技能；搜索明河命中 1 人；清除恢复 35；头像为真实角色图；E1-E4 解锁阶段；375px 溢出 0"),
    "P0-96": ("我的 Box 模拟模式：临时勾选不写 localStorage、缺员/可组实时预览、退出丢弃、确认后应用", "模拟初始可组 0/25；勾 2 人 localStorage 不变且预览变化；退出不落盘；全选预览 25/25；应用后持久化 36 人且退出模拟"),
}

P1 = {
    "P1-01": ("移动端单列断点生效", "390px 下 1 列", "CDP 量卡片 left 去重值"),
    "P1-02": ("首屏 DCL 在预算内", "<500ms", "navigation timing"),
    "P1-03": ("静态资源总量可控", "<4MB", "images/** + vendor/** + index.html + comps.json 字节求和"),
    "P1-04": ("键盘可达且焦点环可见", "Tab 可到达 .card 按钮，outline 2px solid", "CDP dispatchKeyEvent Tab"),
    "P1-05": ("文字对比度达标", "正文≥7:1、次要≥4.5:1", "WCAG 相对亮度公式计算"),
    "P1-06": ("移动端触控目标高度达标", "≥44px", "390px 下卡片 getBoundingClientRect"),
    "P1-07": ("无障碍语义齐全", "aria-expanded/aria-controls/alt/lang 全有", "DOM 属性统计"),
    "P1-08": ("数据缺字段时降级不崩", "6 卡正常、出现「装备待补」占位槽、无崩溃", "临时目录放删字段副本"),
    "P1-09": ("320px 极窄仍不溢出", "溢出 ≤1px", "CDP 设备模拟"),
    "P1-10": ("展开时页面不跳动", "scrollY 与点击处位置 Δ≤1px", "展开前后 rect 对比"),
}


def q(text):
    return '"' + str(text).replace("\\", "\\\\").replace('"', '\\"') + '"'


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

    if not os.path.exists(REPORT):
        print("FAIL 找不到 %s，先跑 tools/smoke_cdp.py" % os.path.relpath(REPORT, ROOT))
        return 1
    with open(REPORT, encoding="utf-8") as fh:
        data = json.load(fh)
    checks = {c["id"]: c for c in data["checks"]}
    s = data["summary"]

    p0_rows = [cid for cid in P0 if cid in checks]
    p1_rows = [cid for cid in P1 if cid in checks]
    missing = [cid for cid in list(P0) + list(P1) if cid not in checks]

    # P0-EXEC 只收 P0 行，summary 必须与自己的行数一致（P1 单独一份）
    passed = sum(1 for cid in p0_rows if checks[cid]["result"] == "PASS")
    failed = sum(1 for cid in p0_rows if checks[cid]["result"] == "FAIL")
    skipped = sum(1 for cid in p0_rows if checks[cid]["result"] == "SKIP")

    all_passed = sum(1 for c in checks.values() if c["result"] == "PASS")
    note = ("终末地 1.7 配队手册 · %s 实测（%s，%.1fs）；本文件 %d 行，全量 %d 项 %d/%d 通过（P1 见 P1-TARGETS.yml）%s" % (
        data["summary"]["when"], data["summary"]["engine"], data["summary"]["elapsed_s"],
        len(p0_rows), len(checks), all_passed, len(checks),
        "" if not missing else "；未出现在报告中的检查：" + ",".join(missing)))

    lines = ["version: 1",
             "summary: { total: %d, passed: %d, failed: %d }" % (len(p0_rows), passed, failed),
             "note: " + q(note + ("；SKIP %d" % skipped if skipped else "")),
             "checks:"]
    for cid in p0_rows:
        c = checks[cid]
        assertion, expect = P0[cid]
        lines += [
            "  - id: %s" % cid,
            '    assert: %s' % q(assertion),
            '    run: %s' % q("python tools/smoke_cdp.py --only " + cid),
            '    expect: %s' % q(expect),
            '    measured: %s' % q("%s — %s" % (c["result"], c["measured"])),
            "    result: %s" % ("pass" if c["result"] == "PASS" else "fail"),
        ]
    with open(os.path.join(ROOT, "P0-EXEC.yml"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(lines) + "\n")

    p1 = ["version: 1",
          "summary: { total: %d, passed: %d, failed: %d }" % (
              len(p1_rows),
              sum(1 for cid in p1_rows if checks[cid]["result"] == "PASS"),
              sum(1 for cid in p1_rows if checks[cid]["result"] == "FAIL")),
          "note: " + q("P1 量化目标 · 数值来自 verify-out/smoke-report.json（同一轮实测）"),
          "targets:"]
    for cid in p1_rows:
        c = checks[cid]
        name, target, method = P1[cid]
        p1 += [
            "  - id: %s" % cid,
            '    name: %s' % q(name),
            '    target: %s' % q(target),
            '    method: %s' % q(method),
            '    measured: %s' % q(c["measured"]),
            "    result: %s" % ("pass" if c["result"] == "PASS" else "fail"),
        ]
    with open(os.path.join(ROOT, "P1-TARGETS.yml"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(p1) + "\n")

    print("P0-EXEC.yml    rows=%d passed=%d failed=%d" % (len(p0_rows), passed, failed))
    print("P1-TARGETS.yml rows=%d passed=%d" % (
        len(p1_rows), sum(1 for cid in p1_rows if checks[cid]["result"] == "PASS")))
    if missing:
        print("WARN 报告里缺少: " + ",".join(missing))
    return 0 if failed == 0 and not missing else 2


if __name__ == "__main__":
    sys.exit(main())
