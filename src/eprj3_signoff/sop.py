"""One conservative stage model shared by the printable SOP and the workbench."""
import html
import re

from .fix_plan import pick
from .rules.power_sequence import PENDING

TITLES = ("断电测阻", "限流上电", "逐级装 0Ω/使能", "全载复测")
SCOPE = ("输入热插拔过冲/跌落", "上电时序与 Enable-PowerGood 延迟", "各轨纹波（空载/满载）",
         "负载阶跃", "复位/启动", "SW 振铃（如有 Buck）", "反灌/断电时序", "互锁动态")


def stages(result, ctx):
    groups = [dict(id=f"S{n}", order=n, title=t, fit=[], do_not_fit=[], require=[], rails=[],
                   testpoints=[], expected_voltage_v=None, tolerance=None, current_limit_a=None,
                   verify=[], stop_on_fail=True, steps=[]) for n, t in enumerate(TITLES)]
    for seq, row in enumerate(result["power_sequence"]):
        key = row["id"].upper()
        n = int(key[1]) if re.fullmatch("S[0-3]", key) else (1 if seq == 0 and not row["fit"] else 2)
        group = groups[n]
        step = dict(id=row["id"], require=row["input_conditions"], rails=row["target_rails"],
                    verify=[row["pass_criteria"]], fit=row["fit"], do_not_fit=row["do_not_fit"],
                    testpoints=[pick(p, "ref pin net x_mm y_mm layer manual_confirm_required")
                                for p in row["testpoints"]], values={})
        group["steps"].append(step)
        for field in ("fit", "do_not_fit", "require", "rails", "verify", "testpoints"):
            for value in step[field]:
                if value not in group[field]:
                    group[field].append(value)
        for net, expected in row["expected_values"].items():
            step["values"][net] = {k: v if isinstance(v, (int, float)) else None
                                   for k, v in expected.items() if k in ("voltage_v", "tolerance_v", "current_limit_a")}
        spec = step["values"].get(group["rails"][0], {}) if len(group["rails"]) == 1 else {}
        group.update(expected_voltage_v=spec.get("voltage_v"), tolerance=spec.get("tolerance_v"),
                     current_limit_a=spec.get("current_limit_a"))
    probes = []
    for row in ctx["rules"].get("testpoints", []):
        pad = next((p for p in ctx["board"].nets[row["net"]]
                    if p["ref"] == row["ref"] and str(row.get("pin", p["pin"])) == p["pin"]), row)
        probes.append(pick(pad, "ref pin net x_mm y_mm layer"))
    for g in groups:
        g["do_not_fit"] = [r for r in g["do_not_fit"] if r not in g["fit"]]
        for p in g["testpoints"]:
            if p not in probes:
                probes.append(p)
    rails = list(dict.fromkeys(r["net"] for k in ("sources", "rails", "testpoints")
                               for r in ctx["rules"].get(k, [])))
    for p in probes:
        if p["net"] not in rails:
            rails.append(p["net"])
    for n in (0, 3):
        if not groups[n]["steps"]:
            groups[n].update(rails=rails, testpoints=probes)
    if result["power_sequence"] and not groups[3]["steps"]:
        groups[3]["values"] = {net: spec for g in groups for step in g["steps"]
                               for net, spec in step["values"].items()}
    errors = [f"I{i}" for i, r in enumerate(result["issues"], 1) if r["severity"] == "ERROR"]
    tests = list(SCOPE) + [f"{b['id']} · {b['ref']}.{b['pin']} / {b['net']}"
                           for b in result["coverage"].get("bench_tests", [])]
    return dict(stages=groups, scope_tests=tests, blocked=bool(errors), blocking_issue_ids=errors)


def cell(value):
    if isinstance(value, (tuple, list)):
        value = "、".join(map(str, value))
    if value is None or str(value).strip() in ("", "None", "undefined", "null", "NaN"):
        return PENDING
    text = html.escape(" ".join(str(value).splitlines()), quote=False)
    return re.sub(r"([\\|\x60*\[\]])", r"\\\1", text)


def probes(group, net=None):
    out = []
    for p in group["testpoints"]:
        if net is not None and p.get("net") != net:
            continue
        xy = f"({p['x_mm']:.3f}, {p['y_mm']:.3f}) mm" if "x_mm" in p else "测点坐标待人工确认"
        out.append(f"{p.get('ref', PENDING)}.{p.get('pin', PENDING)} / {p['net']} {xy}"
                   + (" 待人工确认" if p.get("manual_confirm_required") else ""))
    return out or ["测点坐标待人工确认"]


def render(meta, power, issues, inputs, artifacts, coverage, command):
    lines = [f"# {cell(meta['project'])} · {cell(meta['board'])} 分级上电 SOP", ""]
    errors = [i for i in issues if i["severity"] == "ERROR"]
    if errors:
        refs = "、".join(cell(" ".join([i["rule_id"], *i["designators"], *i["nets"]])) for i in errors)
        lines.append(f"> ⛔ 防烧板阻断：检查发现 {len(errors)} 个 ERROR（{refs}）。在修复并复检 PASS 前禁止上电。")
    if not coverage["complete"]:
        lines.append("> ⚠️ 覆盖不足/求解未收敛：相关限值或结论必须人工确认。")
    if meta["status"] == "FAIL" and not errors:
        lines.append("> ⛔ 签核未放行，禁止上电。")
    lines.extend(["> ⚠️ 本 SOP 为静态检查推导，任何上电前必须完成 S0 实测；软件 PASS 不等于实板安全。",
                  "", f"生成时间 {meta['generated_at']} · 版本 {meta['tool_version']} · {meta['status']}",
                  "", "命令 " + cell(command), "", meta["disclaimer"], ""])

    def table(header, rows):
        lines.extend(["| " + header + " |", "|" + "---|"*(header.count("|")+1)])
        for values in rows:
            lines.append("| " + " | ".join(cell(v) for v in values) + " |")
        lines.append("")

    table("输入文件 | SHA-256", inputs.items())
    lines.extend(["## 目的、安全边界与工具", "",
                  "核对装配和各轨实测。准备可调限流直流电源、万用表/毫欧表、示波器（≥2 通道）、"
                  "ESD 手环和防短路耗材，建议备热像仪或热电偶。待人工确认表示缺少已核实的规格或测点，"
                  "须核实后才能继续。负载电流不能替代电源限流。", "", "## 分级上电总览", ""])
    groups = power["stages"]
    table("阶段 | 目标 | 必须满足前置 | 安装/跳线 | 禁止装配 | 测量点 | 放行判据 | 不通过动作",
          [(g["id"], g["title"], g["require"], g["fit"], g["do_not_fit"], probes(g),
            g["verify"], "停止，断电复查") for g in groups])
    lines.extend(["## S0 断电测阻", "", "确认断电并放电。禁止直接用蜂鸣档判定低阻轨。", ""])
    g = groups[0]
    table("# | 检查项/装配状态 | 测点(位号/网络/坐标) | 预期电阻/判据 | 仪器档位 | 放行判据 | 不通过处置",
          [(i, f"{net} 对地电阻、短路、二极管压降、装配/DNP/0Ω 状态及极性", probes(g, net), PENDING,
            "电阻档/二极管档", g["verify"], "保持断电，核查装配") for i, net in enumerate(g["rails"] or [PENDING], 1)])
    columns = "# | 输入电源/极性 | 允许装配与禁止装配 | 限流(A) | 测点(位号/网络/坐标) | 预期电压(V) | 容差(V) | 放行判据 | 不通过处置"
    notes = ["核实输入极性、输入过冲、反接保护、静态电流和应关闭的各轨。",
             "前置阶段必须 PASS。断电后每一步只允许一个变化，逐轨记录电压、容差、极性与回授。",
             "只有 S0–S2 全部 PASS 后进入。记录输入功率、静态电流、温升、复位启动及 SWD IDCODE（如适用）。"]
    extra = ["", " | 本步新增 0Ω/跳线/使能 | 互锁/接触状态 | 前置阶段必须 PASS",
             " | 负载/使能状态 | 稳态电压/纹波判据 | 动态复测项 | 热检查"]
    for g, note, suffix in zip(groups[1:], notes, extra):
        lines.extend([f"## {g['id']} {g['title']}", "", note, "", "**失败立即断电。**", ""])
        rows = []
        for step in g["steps"] or [g]:
            for net in step["rails"] or [PENDING]:
                spec = step.get("values", {}).get(net, {})
                state = "允许 " + ("、".join(step["fit"]) or PENDING) + " / 禁止 " + ("、".join(step["do_not_fit"]) or PENDING)
                row = [step["id"], f"{net} / {PENDING}", state, spec.get("current_limit_a"), probes(step, net),
                       spec.get("voltage_v"), spec.get("tolerance_v"), step["verify"], "失败立即断电"]
                if g["order"] == 2:
                    row.extend([step["fit"], PENDING, step["require"] or "S1"])
                elif g["order"] == 3:
                    row.extend([PENDING, PENDING, "见动态复测表", "记录温升，限值待人工确认"])
                rows.append(row)
        table(columns+suffix, rows)
    lines.extend(["## 动态示波器复测项（必须实板执行，软件不可自动判定）", ""])
    table("# | 项目 | 测点/探头地 | 条件 | 探针/带宽/时基建议 | 通过判据 | 实测记录",
          [(n, test, PENDING, "必须实板动态复测", "核实参考地、探头额定值及带宽，按事件时长设时基",
            PENDING, "待测") for n, test in enumerate(power["scope_tests"], 1)])
    lines.extend(["## 防烧板紧急处置与记录", "",
                  "过流或进入限流、反接、异味烟雾、局部异常温升（限值待人工确认）、异常高压或时序倒置时立即断电。"
                  "断电放电后核查极性、短路和装配。禁止带疑点重复上电或绕过限流。", ""])
    table("日期 | 操作者 | 电源限值 | 各测点实测值 | 照片 | 示波器截图", [[PENDING]*6])
    lines.extend(["## 附录 · 缺陷与文件哈希", "", "完整缺陷见 [签核工作台](signoff_report.html)。",
                  "", "覆盖缺口 " + (cell(coverage["gaps"]) if coverage["gaps"] else "无已列缺口"), ""])
    def location(i):
        if not i["locations"]:
            return PENDING
        p = i["locations"][0]
        layer = f"L{p['layer_id']} " if p.get("layer_id") is not None else ""
        return f"{layer}({p['x_mm']:.4f}, {p['y_mm']:.4f}) mm"

    table("不通过项 | 规则 | 位号 | 网络 | 位置 | 修复建议",
          [(i["severity"], i["rule_id"], i["designators"], i["nets"], location(i), i["fix_hint"])
           for i in sorted(issues, key=lambda x: x["severity"])[:20]])
    table("产物 | SHA-256", [(k, v["sha256"]) for k, v in artifacts.items()])
    lines.append("生成命令 " + cell(command) + "\n")
    return "\n".join(lines)
