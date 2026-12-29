"""Project findings into evidence-based actions without editing the design."""

import json
from math import ceil

# Rule, module, summary, English criterion, corrective action.
_GROUPS = {
    "reconcile": """
MULTI_PART_SPLIT 多单元符号拆分 Split_multi-unit_symbol 复核各单元位号与归属
MISSING_CCODE 采购编号缺失 Missing_supplier_code 补录实装件采购编号
DUPLICATE_PCB_COMPONENT 板上位号重复 Duplicate_PCB_reference 复核重复实例并重新编号
PCB_ONLY_COMPONENT 原理图缺件 Missing_schematic_part 核对原理图和板图版本
SCH_ONLY_COMPONENT 板图缺件 Missing_PCB_part 核对转板状态
CCODE_MISMATCH 采购编号不符 Different_supplier_codes 统一两侧器件选型
FOOTPRINT_MISMATCH 封装不符 Different_footprints 核对封装与引脚映射
DNP_MISMATCH 装配状态不符 Assembly_flags_differ 统一装配版本与DNP
NETLIST_SCH_PCB_MISMATCH 同脚网络不一致 Pin_nets_differ 核对原理图引脚与焊盘映射
BOM_RANGE_REVERSED 位号区间倒序 Reversed_reference_range 复核位号范围
BOM_ENCODING_FALLBACK 表格编码回退 Encoding_fallback 显式指定文本编码
BOM_DNP_UNKNOWN 装配状态未知 Unknown_population 确认装配标志
BOM_DNP_CONFLICT 装配声明冲突 Conflicting_population 核对实装和不装表
BOM_DNP_LEAK 不装件进入实装表 DNP_in_BOM 核对装配版本并重新导出
BOM_DUPLICATE_DESIGNATOR 采购位号重复 Duplicate_BOM_reference 核对采购表重复行
BOM_EXTRA_COMPONENT 采购多件 Unexpected_BOM_part 排查采购表多余位号
BOM_MISSING_COMPONENT 采购缺件 Missing_BOM_part 补核实装清单
BOM_QTY_MISMATCH 采购数量不符 Quantity_mismatch 按展开位号核对数量
BOM_SIDE_QTY_MISMATCH 分面数量不符 Side_count_mismatch 核对顶底面数量
BOM_CCODE_MISMATCH 采购选型不符 BOM_code_mismatch 复核采购编号
BOM_FOOTPRINT_MISMATCH 采购封装不符 BOM_package_mismatch 核对实装封装
CPL_DNP_LEAK 不装件进入坐标表 DNP_in_placement_file 核对不装件筛选
CPL_DUPLICATE_DESIGNATOR 坐标位号重复 Duplicate_placement 核对坐标表重复行
CPL_EXTRA_COMPONENT 多余贴片位号 Unexpected_placement 核对导出范围
CPL_MISSING_COMPONENT 贴片坐标缺失 Missing_placement 补核贴片坐标
CPL_FRAME_UNRESOLVED 无法核对坐标系 Unresolved_placement_frame 核对原点与焊盘定义
CPL_LAYER_MISMATCH 贴片面不符 Wrong_board_side 核对顶底面定义
CPL_ORIGIN_OFFSET 原点存在偏移 Origin_translation 核对坐标原点
CPL_PIN1_DRIFT 一脚位置偏差 Pin_one_offset 核对一脚朝向
CPL_POS_DRIFT 贴片中心偏差 Center_offset 核对封装中心和导出单位
CPL_ROTATION_DRIFT 贴片角度偏差 Rotation_error 核对贴片旋转基准
""",
    "power": """
POWER_DEPENDENCY_CYCLE 供电依赖成环 Cyclic_power_dependencies 修正依赖顺序
POWER_MUTEX_VIOLATION 互斥组超装 Too_many_links_fitted 核对互斥组装配上限
POWER_SELECTION_MISSING 选通组缺装 Too_few_links_fitted 核对选通组装配下限
POWER_SOURCE_COLLISION 电源低阻汇合 Sources_connected 核对并联许可和隔离跳线
POWER_RAIL_GND_SHORT 电源对地低阻 Rail_ground_path 排查对地低阻通路
POWER_BATTERY_BACKFEED 存在反灌路径 Reverse_path 核对反灌隔离措施
POWER_VREF_VDDA_SHORT 禁止路径可达 Forbidden_path 隔离基准与供电
POWER_ASSEMBLY_UNKNOWN 关键装配不确定 Unknown_link_state 核实关键件装配
""",
    "safety": """
CONNECTOR_POWER_GND_SWAP 电源地互换 Supply_ground_swap 核对接插件脚序
CONNECTOR_REVERSE_SHORT 反插短路 Reversed_connector_short 复核防反插设计
CONNECTOR_VOLTAGE_CONFLICT 接口电压冲突 Incompatible_voltages 核对接口额定电压
POLARITY_REVERSED 极性异常 Wrong_polarity 核对正负极
LED_OVERCURRENT 电流超限 Excess_LED_current 核对限流电阻
EN_FLOATING 使能浮空 Floating_enable 核对使能偏置
EN_DEFAULT_STATE_UNSAFE 使能默认态不安全 Unsafe_default_enable 校正默认态
AFE_CLAMP_MISSING 钳位支路缺失 Missing_clamp 补核钳位
AFE_TIA_FEEDBACK_MISSING 跨阻反馈不完整 Missing_feedback 核对反馈支路
AFE_GUARD_RING_WRONG_NET 保护环网络不符 Wrong_guard_net 核对保护环驱动
AFE_RC_STAGE_COUNT 滤波级数不符 Wrong_RC_count 核对滤波支路
INTERLOCK_BYPASSED 联锁被旁路 Interlock_bypass 消除旁路
INTERLOCK_DYNAMIC_UNVERIFIED 联锁动态未验证 Dynamic_check_pending 实板测量联锁时序
""",
    "manufacturing": """
CLEARANCE_VIOLATION 电气间隙不足 Clearance_below_limit 增加间隔
CREEPAGE_VIOLATION 爬电距离不足 Creepage_below_limit 核对隔离与铣槽
ISO_BAND_INTRUSION 铜侵入隔离区 Copper_in_isolation_zone 移开铜并重新铺铜
DRILL_VIA_MISMATCH 钻孔与过孔不符 Drill_mismatch 核对钻孔导出
GERBER_LVS_OPEN 光绘分岛或缺铜 Split_or_missing_copper 排查断点与孔
GERBER_LVS_SHORT 光绘铜岛多网 Multiple_nets_on_island 排查桥接
POUR_RESULT_UNVERIFIED 铺铜未经核实 Unverified_pour 重新铺铜
SILK_EXPORT_ORIENTATION_MISMATCH 丝印方向不符 Wrong_silk_orientation 核对导出方向
SILK_SOURCE_MIRROR_SUSPECT 丝印镜像可疑 Possible_mirrored_silk 从背面复核
STENCIL_AREA_RATIO_LOW 钢网面积比低 Low_area_ratio 复核开窗和厚度
""",
    "physics": """
STACKUP_UNIT_AMBIGUOUS 叠层单位未裁决 Ambiguous_stack_units 向板厂核实叠层，显式声明stackup.unit
VIA_PLATING_UNKNOWN 孔壁镀铜厚度未知 Unknown_plating 向板厂核实孔壁镀铜厚度后声明
POWER_PATH_DISCONNECTED 负载与电源分岛 Load_disconnected_from_source 核对源侧铜、热焊盘与过孔，补齐铜路径
IPC2221_NECK_BOTTLENECK 载流超过铜截面能力 Current_above_IPC_capacity_and_neck_threshold 按目标温升加宽并复核
IR_DROP_EXCEEDED 供电压降超限 Drop_above_limit 加宽或增加并联路径
VIA_CURRENT_OVERLOAD 孔段电流超限 Barrel_current_above_limit 增加并联孔或复核孔径
""",
    "thermal": "THERMAL_HOTSPOT_EXCEEDED 估算温度或温升超限 Heat_above_limit INFERRED近似，增加散热铜或散热过孔并实板热像复测",
    "return_path": "RETURN_PATH_SPLIT_CROSSING 跨参考层缺口 Reference_gap_crossing 复核成对缝合孔与参考层连通性",
    "kelvin": "KELVIN_SENSE_ERROR 采样偏差超限 Sense_error_above_limit 从分流电阻两端焊盘中心独立引出Kelvin线至采样脚",
    "hot_loop": "HOT_LOOP_AREA_LARGE 输入热环路过大 Loop_area_above_limit 将输入电容移近转换器并缩短地回流，复核投影面积",
}
RULES = {rule: (module, zh, en.replace("_", " "), hint)
         for module, rows in _GROUPS.items() for row in rows.strip().splitlines()
         for rule, zh, en, hint in [row.split(maxsplit=3)]}

ACTIONS = {
    "STACKUP_UNIT_AMBIGUOUS": ("edit_rules", "reason"),
    "VIA_PLATING_UNKNOWN": ("declare_process", "assumed_mm via_count"),
    "POWER_PATH_DISCONNECTED": ("add_copper", "min_gap_to_source_mm load_refs nearest_source_mm layers source_trace_width_mm"),
    "IPC2221_NECK_BOTTLENECK": ("widen_trace", "width_mm required_width_mm current_a capacity_a coords_mm from_mm to_mm"),
    "IR_DROP_EXCEEDED": ("widen_or_add_parallel_path", "max_drop_mv limit_mv worst_location_mm"),
    "VIA_CURRENT_OVERLOAD": ("add_parallel_via_or_enlarge_drill", "hole_mm current_a limit_a plating_source"),
    "THERMAL_HOTSPOT_EXCEEDED": ("spread_heat", "max_delta_t_c worst_xy_mm"),
    "RETURN_PATH_SPLIT_CROSSING": ("add_stitching_vias", "gap_mm detour_ratio loop_area_increment_mm2 stitch_count stitching_status"),
    "KELVIN_SENSE_ERROR": ("reroute_kelvin_sense", "error_mv error_pct shared_path_mm resistor pad_coords_mm sense_coords_mm"),
    "HOT_LOOP_AREA_LARGE": ("shrink_hot_loop", "area_mm2 limit_mm2"),
}


def pick(data, fields):
    return {k: data[k] for k in fields.split() if data.get(k) is not None}


def locations(issue):
    e = issue.get("evidence", {})
    points = []
    for row in issue.get("locations", []):
        if row.get("x_mm") is not None and row.get("y_mm") is not None:
            layer = row.get("layer_id", row.get("layer"))
            points.append(dict(x_mm=row["x_mm"], y_mm=row["y_mm"],
                               layer_id={"TOP": 1, "BOTTOM": 2}.get(layer, layer)))
        elif (str(row.get("file", "")).lower().endswith(".epcb2")
              and row.get("x") is not None and row.get("y") is not None):
            points.append(dict(x_mm=row["x"]*.0254, y_mm=row["y"]*.0254,
                               layer_id={"TOP": 1, "BOTTOM": 2}.get(row.get("layer"))))
    if not points:
        xy = e.get("xy_mm") or e.get("worst_xy_mm") or e.get("worst_location_mm") or e.get("via_coord_mm")
        path = e.get("creepage_path_mm") or e.get("clearance_segment_mm") or e.get("coords_mm")
        if not xy and path:
            xy = path[0]
        if xy:
            points.append(dict(x_mm=xy[0], y_mm=xy[1], layer_id=e.get("layer", xy[2] if len(xy) > 2 else None)))
    return points


def project_issue(i, number):
    rule = i["rule_id"]
    module, _, _, hint = RULES.get(rule, ("other", "", "", "按证据人工核对"))
    e = i.get("evidence", {})
    if rule in ACTIONS:
        key = pick(e, ACTIONS[rule][1])
        if rule == "RETURN_PATH_SPLIT_CROSSING":
            count = len(e.get("stitching_candidates", []))
            key.update(stitch_count=count, stitching_status=e.get("stitching_reason") or
                       ("CANDIDATES" if count else "NO_VALID_STITCHING_SITE"))
    else:
        key = {k: v for k, v in e.items() if type(v) in (int, float)}
    return dict(id=f"I{number}", module=module, rule_id=rule, severity=i["severity"],
                confidence=i.get("confidence", "CONFIRMED"), designators=i.get("designators", []),
                nets=i.get("nets", []), locations=locations(i), detail=i.get("detail", ""),
                key_numbers=key, fix_hint=i.get("fix_hint") or hint)


def action(row, e):
    rule = row["rule_id"]
    kind = ACTIONS.get(rule, ("manual_inspect",))[0]
    target = pick(e, "net layer_id")
    if row["nets"]:
        target.setdefault("net", row["nets"][0])
    if row["designators"]:
        target["refs"] = row["designators"]
    if row["locations"]:
        target.update(pick(row["locations"][0], "layer_id x_mm y_mm"))
    params = {}
    hint = RULES[rule][-1] if rule in ACTIONS else row["fix_hint"]
    if kind == "edit_rules":
        target["blocks_current_pass"] = True
        params.update(field="stackup.unit", choices=["mil", "decimm"], candidates=e.get("candidates", {}),
                      blocks_current_pass=True)
    elif kind == "declare_process":
        params.update(field="stackup.via_plating_mm")
    elif kind == "add_copper":
        target.update(pick(e, "load_refs min_gap_to_source_mm component_bbox_mm layers source_trace_width_mm"))
        if e.get("nearest_source_mm"):
            params["connections"] = [dict(from_mm=a, to_mm=b) for a, b in
                                     zip(e["load_coords_mm"], e["nearest_source_mm"])]
    elif kind == "widen_trace":
        params.update(pick(e, "current_a capacity_a"))
        if e.get("coords_mm"):
            target.update(from_mm=e["coords_mm"][0], to_mm=e["coords_mm"][1])
        target.update(pick(e, "from_mm to_mm"))
        required = e.get("required_width_mm")
        if required:
            width = e.get("width_mm", e.get("current_width_mm", 0))
            params.update(current_width_mm=width, min_width_mm=required, required_width_mm=required,
                          recommended_width_mm=ceil(max(required, width)*1.05*20)/20)
            hint = f"保持端点与网络不变，线宽至少 {ceil(required*1000)/1000:g} mm，建议 {params['recommended_width_mm']} mm，复检载流。"
    elif kind == "widen_or_add_parallel_path":
        target.update(pick(e, "worst_location_mm"))
        params.update(pick(e, "max_drop_mv limit_mv"))
    elif kind == "add_parallel_via_or_enlarge_drill":
        params.update(pick(e, "current_a limit_a"))
        target.update(pick(e, "via_coord_mm hole_mm"))
        if e.get("limit_a") and e.get("current_a"):
            params.update(required_parallel_count=ceil(e["current_a"]/(e["limit_a"]*.8)))
    elif kind == "spread_heat":
        target.update(pick(e, "worst_xy_mm"))
        params.update(pick(e, "total_power_w max_delta_t_c"))
    elif kind == "add_stitching_vias":
        target.update(pick(e, "reference_layer reference_net crossing_points_mm"))
        if e.get("stitching_candidates") and e.get("stitching_reason") != "NO_VALID_STITCHING_SITE":
            params.update(stitching_candidates=e["stitching_candidates"])
        else:
            kind, hint = "manual_reroute", "无有效候选，人工改参考层或重新布局并复检。"
    elif kind == "reroute_kelvin_sense":
        target.update(pick(e, "resistor pad_coords_mm sense_coords_mm"))
        params.update(pick(e, "shared_path_mm error_mv"))
    elif kind == "shrink_hot_loop":
        target.update(pick(e, "converter input_cap polygon_mm"))
        if e.get("polygon_mm"):
            x, y = zip(*(p[:2] for p in e["polygon_mm"]))
            target["bbox_mm"] = [min(x), min(y), max(x), max(y)]
        params.update(pick(e, "area_mm2 limit_mm2"))
    return dict(kind=kind, target=target, parameters=params, instruction=hint, apply_by="manual|lceda-pro")


def blocking(i):
    return i["severity"] == "ERROR" or bool(i.get("evidence", {}).get("blocks_current_pass"))


def build_fix_plan(result, rules_ctx=None, max_items=20):
    unique = {}
    for i in result["issues"]:
        row = project_issue(i, 0)
        loc = (row["locations"] or [{}])[0]
        order = (i["severity"] != "ERROR", not blocking(i), i["rule_id"], tuple(row["designators"]),
                 loc.get("x_mm", 0), loc.get("y_mm", 0))
        # Ignore variable solver timings when recognizing duplicate actions.
        item = dict(priority=1 if blocking(i) else 2, location=loc, problem=row["detail"],
                    fix_action=action(row, i.get("evidence", {})),
                    acceptance=dict(rule_cleared=True, verify_command="eprj3-signoff check <project> --rules <rules> --json --compact"),
                    **pick(row, "rule_id severity confidence designators nets key_numbers"))
        identity = json.dumps([item, i.get("sources"), i.get("locations")], sort_keys=True, ensure_ascii=False)
        unique[order + (identity,)] = item
    ordered = [unique[k] for k in sorted(unique)]
    plan = [dict(id=f"FP{n:03}", **v) for n, v in enumerate(ordered[:max_items], 1)]
    blocked = [i for i in ordered if i["priority"] == 1]
    return dict(schema="eprj3-signoff/fix-plan@1", generated_by="eprj3-signoff",
                **pick(result, "project board status strict"),
                summary=dict(**pick(result["summary"], "errors warnings"), blocking=len(blocked),
                             total_issues=len(result["issues"]), plan_items=len(plan), truncated=len(ordered) > max_items),
                blocking_rule_ids=sorted({i["rule_id"] for i in blocked}), plan=plan,
                skipped_unknown_rules=sorted({i["rule_id"] for i in ordered if i["rule_id"] not in RULES}))
