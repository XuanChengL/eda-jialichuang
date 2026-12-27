"""Validate physical units and actual selected-board pad references."""
from math import isfinite

SECTIONS = {"stackup", "power_integrity", "thermal", "return_path", "kelvin_sense", "hot_loops"}


def fields(row, allowed, required=""):
    if not isinstance(row, dict):
        raise ValueError("物理规则应为对象")
    missing = set(required.split())-row.keys()
    extra = row.keys()-set(allowed.split())-set(required.split())
    if missing or extra:
        raise ValueError(f"物理规则缺少字段 {sorted(missing)}，未知字段 {sorted(extra)}")


def numbers(row, skip=""):
    for key, v in row.items():
        if key in skip.split() or v is None and key in ("max_drop_v", "via_current_limit_a"):
            continue
        if type(v) not in (int, float) or not isfinite(v):
            raise ValueError(f"{key} 必须是有限数")
        if key in ("ambient_c", "max_temp_c"):
            continue
        if v < 0 or not v and key not in ("voltage_v", "current_a", "neck_min_current_a",
                                         "alpha_20_per_k", "clearance_mm", "edge_clearance_mm",
                                         "min_pitch_mm") and not key.startswith("max_"):
            raise ValueError(f"{key} 数值越界")


def integer(row, key, lo, hi):
    if key in row and (type(row[key]) is not int or not lo <= row[key] <= hi):
        raise ValueError(f"{key} 必须为 {lo} 至 {hi} 的整数")


def validate(data, check_ref, check_net, check_pin, pcb):
    from .schema import _rows, _string

    def actual(ref, num, net=None):
        check_ref(ref, True)
        check_pin(ref, num)
        if pcb is not None and not any(net is None or p["net"] == net
                                       for p in pcb.pins.get(f"{ref}.{num}", ())):
            raise ValueError(f"{ref}.{num} 与板上焊盘网络不符")

    stack = data.get("stackup", {})
    fields(stack, "unit copper_resistivity_20c_ohm_m alpha_20_per_k via_plating_mm layer_count")
    if stack.get("unit", "auto") not in ("auto", "mil", "decimm", "unknown"):
        raise ValueError("stackup.unit 无效")
    numbers(stack, "unit")
    integer(stack, "layer_count", 1, 34)
    cfg = data.get("power_integrity", {})
    fields(cfg, "grid_step_mm max_nodes_per_net pcg_rel_tol pcg_max_iter max_drop_pct max_drop_v "
           "ipc2221_delta_t_c ipc2221_k_outer ipc2221_k_inner neck_min_current_a via_ipc_k "
           "via_ipc_delta_t_c via_current_limit_a via_plating_mm sources loads")
    numbers(cfg, "sources loads")
    integer(cfg, "max_nodes_per_net", 2000, 8000)
    if cfg.get("grid_step_mm", .5) > 1.25:
        raise ValueError("grid_step_mm 不可超过 1.25")
    integer(cfg, "pcg_max_iter", 1, 100000)
    if cfg.get("pcg_rel_tol", 1e-5) >= 1:
        raise ValueError("pcg_rel_tol 应小于 1")
    for section in ("sources", "loads"):
        for r in _rows(cfg.get(section, []), section):
            fields(r, "voltage_v" if section == "sources" else "",
                   "net ref pin" if section == "sources" else "net ref pin current_a")
            numbers(r, "net ref pin")
            check_net(r["net"])
            actual(r["ref"], r["pin"], r["net"])
    thermal = data.get("thermal", {})
    fields(thermal, "ambient_c h_conv_w_m2k convection_faces k_copper_w_mk k_fr4_inplane_w_mk "
           "max_temp_rise_c max_temp_c electro_thermal_iterations delta_t_c copper_oz")
    numbers(thermal)
    integer(thermal, "convection_faces", 1, 2)
    integer(thermal, "electro_thermal_iterations", 1, 3)
    if "return_path" in data:
        cfg = data["return_path"]
        fields(cfg, "reference_net min_gap_mm max_detour_ratio max_loop_area_increment_mm2 stitching",
               "critical_nets")
        check_net(cfg.get("reference_net", "GND"))
        numbers(cfg, "critical_nets reference_net stitching")
        if not isinstance(cfg["critical_nets"], list) or not cfg["critical_nets"]:
            raise ValueError("critical_nets 应为非空列表")
        for row in cfg["critical_nets"]:
            if isinstance(row, str):
                check_net(row)
                continue
            fields(row, "reference_layer layers", "net")
            check_net(row["net"])
            if "layers" in row and not isinstance(row["layers"], list):
                raise ValueError("layers 应为列表")
            for k in row.get("layers", [])+([row["reference_layer"]] if "reference_layer" in row else []):
                if type(k) not in (int, str) or not str(k).strip():
                    raise ValueError("无效层号")
        stitch = cfg.get("stitching", {})
        fields(stitch, "enabled via_hole_mm via_diameter_mm clearance_mm min_pitch_mm "
               "edge_clearance_mm max_candidates search_radius_mm")
        numbers(stitch, "enabled")
        integer(stitch, "max_candidates", 1, 2)
        if (type(stitch.get("enabled", True)) is not bool or stitch.get("search_radius_mm", 5) > 100
                or stitch.get("via_hole_mm", .3) >= stitch.get("via_diameter_mm", .6)):
            raise ValueError("缝合过孔参数错误")
    for section in ("kelvin_sense", "hot_loops"):
        seen = set()
        for row in _rows(data.get(section, []), section):
            _string(row.get("id"), "id")
            if row["id"] in seen:
                raise ValueError(f"{section} 重复 id")
            seen.add(row["id"])
            if section == "kelvin_sense":
                fields(row, "max_error_mv max_error_pct", "id resistor high_net low_net sense_high sense_low")
                check_ref(row["resistor"])
                if not {"max_error_mv", "max_error_pct"} & row.keys():
                    raise ValueError("缺少采样误差阈值")
                numbers(row, "id resistor high_net low_net sense_high sense_low")
                for side in ("high", "low"):
                    net = row[side+"_net"]
                    check_net(net)
                    p = row["sense_"+side]
                    fields(p, "", "ref pin")
                    actual(p["ref"], p["pin"], net)
                    if pcb is not None and not any(a["ref"] == row["resistor"] for a in pcb.nets[net]):
                        raise ValueError("分流器焊盘与网络不符")
            else:
                fields(row, "switch_pin", "id converter input_cap vin_net gnd_net vin_pin gnd_pin "
                       "cap_pos_pin cap_neg_pin max_area_mm2")
                numbers({"max_area_mm2": row["max_area_mm2"]})
                for side, end in (("vin", "pos"), ("gnd", "neg")):
                    net = row[side+"_net"]
                    check_net(net)
                    actual(row["converter"], row[side+"_pin"], net)
                    actual(row["input_cap"], row["cap_"+end+"_pin"], net)
                if "switch_pin" in row:
                    actual(row["converter"], row["switch_pin"])
