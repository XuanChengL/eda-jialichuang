"""最小纯标准库 Gerber/Excellon 合成器（M4-P0 骨架）。

从 ``.epcb2`` 的最小信息集合生成确定性制造包 ZIP：
- 铜层：封装焊盘与世界坐标闪绘（GTL/GBL），内层 LINE 与实心 POURED 区域（G{n}L）
- 钢网层：顶层/底层非镀通孔 SMD 焊盘（GTP/GBP）
- 外形层：多环板框与具名槽孔，旧单环夹具沿用铜包围盒外扩 2 mm
- 钻孔：VIA 金属化圆孔和独立 PAD 非金属化圆孔分文件输出（十进制坐标，METRIC）
- 底层丝印：以简化单线字形合成居中的 STRING（GBO）

已实现部分可供 ``casegen`` 的 ``regen_gerber`` 与 ``shrink_paste(ref/pin)`` 使用；
未实现部分在模块注释留 TODO，不影响现有最小闭环。
"""
from __future__ import annotations

import json
import math
from pathlib import Path

from . import ziputil

MIL = 0.0254
BOTTOM_LAYER_IDS = {"2"}
MULTI_LAYER_IDS = {"12"}

# TODO(gerber_synth): PTH 焊盘孔/槽孔（G85）、非直线填充、圆弧 ARC /
#                     多边形 POLY 铜皮，以及顶/底层阻焊层（GTS/GBS）。


def _split_line(line: str) -> tuple[str, str]:
    for eol in ("\r\n", "\n", "\r"):
        if line.endswith(eol):
            return line[: -len(eol)], eol
    return line, ""


def _load_docs(pcb_path: Path) -> list[dict]:
    """解析 .epcb2 成文档列表（遇到空 body 记录按删除处理）。"""
    path = Path(pcb_path)
    raw = path.read_text(encoding="utf-8-sig")
    docs: list[dict] = []
    current: dict | None = None
    for line_no, line in enumerate(raw.splitlines(), 1):
        content = line.strip()
        if not content:
            continue
        try:
            header, rest = content.split("||", 1)
            header_obj = json.loads(header)
            body_text = rest[:-1] if rest.endswith("|") else rest
            body_obj = json.loads(body_text) if body_text else None
        except (ValueError, json.JSONDecodeError) as exc:
            raise ValueError(f"{path}:{line_no}: 记录解析失败: {exc}") from exc
        kind = str(header_obj.get("type", ""))
        if kind == "DOCHEAD":
            if body_obj is None:
                continue
            current = {"docType": str(body_obj.get("docType", "")), "uuid": str(body_obj.get("uuid", "")),
                       "rows": {}, "order": []}
            docs.append(current)
            continue
        if current is None:
            continue
        ident = str(header_obj.get("id", line_no))
        key = (kind, ident)
        if body_obj is None:
            current["rows"].pop(key, None)
            continue
        if key not in current["rows"]:
            current["order"].append(key)
        current["rows"][key] = (header_obj, body_obj)
    return docs


def _attr_map(doc: dict, parent_id: str) -> dict:
    attrs: dict[str, object] = {}
    for key in doc["order"]:
        if key[0] != "ATTR":
            continue
        _, body = doc["rows"][key]
        parent = body.get("parentId")
        if parent is None:
            header, _ = doc["rows"][key]
            parent = header.get("parentId")
        if str(parent) == parent_id and body.get("key"):
            attrs[str(body["key"])] = body.get("value")
    return attrs


def _designator(doc: dict, comp_body: dict, comp_id: str) -> str:
    attrs = _attr_map(doc, comp_id)
    value = attrs.get("Designator")
    if value is None:
        value = (comp_body.get("attrs") or {}).get("Designator")
    return "" if value is None else str(value).strip()


def _footprint_id(doc: dict, comp_body: dict, comp_id: str) -> str:
    attrs = _attr_map(doc, comp_id)
    value = attrs.get("Footprint")
    if value is None:
        value = (comp_body.get("attrs") or {}).get("Footprint")
    return "" if value is None else str(value).strip()


def _num(value, default: float = 0.0) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    return float(value)


def _pad_dims_mm(body: dict) -> tuple[str, float, float]:
    """从 PAD body 读取 (shape, w_mm, h_mm)。"""
    spec = body.get("defaultPad")
    shape = "C"
    w_mil = h_mil = None
    if isinstance(spec, list) and len(spec) >= 2:
        kind = str(spec[0]).upper()
        dims = [_num(x, 0.0) for x in spec[1:] if isinstance(x, (int, float)) and not isinstance(x, bool)]
        if dims:
            w_mil = dims[0]
            h_mil = dims[1] if len(dims) > 1 else dims[0]
        if kind in ("RECT", "RECTANGLE", "SQUARE"):
            shape = "R"
        elif kind in ("OVAL", "OBLONG"):
            shape = "O"
        else:
            shape = "C" if w_mil == h_mil else "O"
    elif isinstance(spec, dict):
        kind = str(spec.get("padType", "CIRCLE")).upper()
        w_mil = spec.get("width", spec.get("diameter"))
        h_mil = spec.get("height", w_mil)
        if kind in ("RECT", "RECTANGLE"):
            shape = "R"
        elif kind in ("OVAL", "ELLIPSE"):
            shape = "C" if w_mil == h_mil else "O"
        else:
            shape = "C"
    else:
        w_mil = body.get("width", body.get("diameter"))
        h_mil = body.get("height", w_mil)
        if str(body.get("padType", "")).upper() in ("RECT", "RECTANGLE"):
            shape = "R"
    if not w_mil or not h_mil:
        w_mil = h_mil = w_mil or h_mil or 24.0  # 0.61 mm fallback
    w_mm, h_mm = float(w_mil) * MIL, float(h_mil) * MIL
    if shape == "C":
        diameter = min(w_mm, h_mm)
        return "C", diameter, diameter
    if shape == "O" and abs(w_mm - h_mm) < 1e-9:
        return "C", w_mm, w_mm
    return shape, w_mm, h_mm


def _rotate(x: float, y: float, angle_deg: float) -> tuple[float, float]:
    rad = math.radians(angle_deg)
    c, s = math.cos(rad), math.sin(rad)
    return c * x - s * y, s * x + c * y


def _pads_for_pcb(pcb_path: Path, docs: list[dict] | None = None) -> tuple[list[dict], list[dict], list[dict], list[dict]]:
    """返回 (pads, lines, vias, standalone_pads) 最小模型。"""
    if docs is None:
        docs = _load_docs(pcb_path)
    footprints = {doc["uuid"]: doc for doc in docs if doc["docType"] == "FOOTPRINT" and doc["uuid"]}
    pcbs = [doc for doc in docs if doc["docType"] == "PCB"]
    if not pcbs:
        raise ValueError(f"{pcb_path}: 缺少 PCB 文档")
    pcb = pcbs[0]
    pads: list[dict] = []
    pad_nets: dict[tuple[str, str, str], str] = {}
    for key in pcb["order"]:
        if key[0] != "PAD_NET":
            continue
        header, body = pcb["rows"][key]
        ident = header.get("id")
        if not isinstance(ident, str) or not ident.startswith("["):
            continue
        try:
            parts = json.loads(ident)
        except json.JSONDecodeError:
            continue
        if isinstance(parts, list) and len(parts) >= 4 and parts[0] == "PAD_NET":
            pad_nets[(str(parts[1]), str(parts[2]), str(parts[3]))] = "" if body.get("padNet") is None else str(body.get("padNet"))
    for key in pcb["order"]:
        if key[0] != "COMPONENT":
            continue
        header, comp_body = pcb["rows"][key]
        comp_id = str(header.get("id", ""))
        ref = _designator(pcb, comp_body, comp_id)
        fp_id = _footprint_id(pcb, comp_body, comp_id)
        fp_doc = footprints.get(fp_id)
        if not fp_doc:
            continue
        cx_mm = _num(comp_body.get("x")) * MIL
        cy_mm = _num(comp_body.get("y")) * MIL
        angle = _num(comp_body.get("angle", 0))
        comp_layer = str(comp_body.get("layerId", "1"))
        bottom = comp_layer in BOTTOM_LAYER_IDS
        for fp_key in fp_doc["order"]:
            if fp_key[0] != "PAD":
                continue
            pad_header, pad_body = fp_doc["rows"][fp_key]
            px, py = _num(pad_body.get("centerX")), _num(pad_body.get("centerY"))
            if bottom:
                py = -py
            dx, dy = _rotate(px * MIL, py * MIL, angle)
            pad_layer_id = str(pad_body.get("layerId", "1"))
            if pad_layer_id in MULTI_LAYER_IDS:
                layer = "MULTI"
            else:
                # PAD layers are local to the footprint. Flipping a placement swaps both sides.
                layer = "BOTTOM" if (pad_layer_id in BOTTOM_LAYER_IDS) != bottom else "TOP"
            shape, w_mm, h_mm = _pad_dims_mm(pad_body)
            num = str(pad_body.get("num", ""))
            pad_id = str(pad_header.get("id", ""))
            net = pad_nets.get((comp_id, num, pad_id), pad_nets.get((comp_id, num, ""), ""))
            pads.append({
                "ref": ref, "num": num, "pad_id": pad_id, "comp_id": comp_id,
                "x_mm": cx_mm + dx, "y_mm": cy_mm + dy,
                "shape": shape, "w_mm": w_mm, "h_mm": h_mm,
                "net": net, "layer": layer, "layer_id": pad_layer_id,
                "plated": bool(pad_body.get("plated")),
                "hole": pad_body.get("hole"),
                "padType": str(pad_body.get("padType", "NORMAL")),
            })
    lines: list[dict] = []
    vias: list[dict] = []
    standalone: list[dict] = []
    for key in pcb["order"]:
        kind = key[0]
        header, body = pcb["rows"][key]
        if kind == "LINE":
            lines.append({
                "layerId": int(_num(body.get("layerId", 0))),
                "net": str(body.get("netName", "")),
                "x1": _num(body.get("startX")) * MIL, "y1": _num(body.get("startY")) * MIL,
                "x2": _num(body.get("endX")) * MIL, "y2": _num(body.get("endY")) * MIL,
                "width": _num(body.get("width", 0)) * MIL,
            })
        elif kind == "VIA":
            hole = _num(body.get("holeDiameter"))
            dia = _num(body.get("viaDiameter"), hole * 1.6) if body.get("viaDiameter") is not None else hole * 1.6
            vias.append({
                "x_mm": _num(body.get("centerX")) * MIL,
                "y_mm": _num(body.get("centerY")) * MIL,
                "hole_mm": hole * MIL, "dia_mm": dia * MIL,
                "net": str(body.get("netName", "")),
            })
        elif kind == "PAD":
            pad_id = str(header.get("id", ""))
            shape, w_mm, h_mm = _pad_dims_mm(body)
            layer_id = str(body.get("layerId", "1"))
            layer = {"1": "TOP", "2": "BOTTOM", "12": "MULTI"}.get(layer_id, "TOP")
            standalone.append({
                "ref": "", "num": str(body.get("num", "")), "pad_id": pad_id, "comp_id": "",
                "x_mm": _num(body.get("centerX")) * MIL, "y_mm": _num(body.get("centerY")) * MIL,
                "shape": shape, "w_mm": w_mm, "h_mm": h_mm,
                "net": str(body.get("netName", "")), "layer": layer, "layer_id": layer_id,
                "plated": bool(body.get("plated")), "hole": body.get("hole"),
                "padType": str(body.get("padType", "NORMAL")),
            })
    return pads, lines, vias, standalone


def pad_world_positions(pcb_path: str | Path) -> list[dict]:
    """返回所有封装焊盘 + 独立焊盘的世界坐标（mm），供 casegen 定位闪绘图元。"""
    pads, _lines, _vias, standalone = _pads_for_pcb(Path(pcb_path))
    return pads + standalone


def _fmt_num(value: float) -> str:
    text = f"{float(value):.6f}".rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


def _coord(mm: float, decimals: int = 6) -> str:
    return str(int(round(float(mm) * 10 ** decimals)))


def _golden(v: float) -> str:
    """消除浮点负零，保证跨平台输出稳定。"""
    return "0" if abs(v) < 1e-12 else f"{v:.6f}"


def _aperture_key(item: dict) -> tuple:
    shape = item["shape"]
    if shape == "C":
        return ("C", round(item["w_mm"], 4))
    if shape == "R":
        return ("R", round(item["w_mm"], 4), round(item["h_mm"], 4))
    return ("O", round(item["w_mm"], 4), round(item["h_mm"], 4))


def _aperture_spec(key: tuple) -> str:
    if key[0] == "C":
        return f"C,{_fmt_num(key[1])}"
    return f"{key[0]},{_fmt_num(key[1])}X{_fmt_num(key[2])}"


def _render_gerber(flashes: list[dict], draws: list[dict], regions: list[str] | None = None) -> bytes:
    """把闪绘与走线渲染成 FSLAX46Y46 / MOMM 的确定性 Gerber 文本。"""
    apertures: dict[tuple, int] = {}

    def code_for(key: tuple) -> int:
        if key not in apertures:
            apertures[key] = 10 + len(apertures)
        return apertures[key]

    ops: list[tuple] = []
    ordered_flashes = sorted(
        flashes,
        key=lambda item: (round(item["x_mm"], 4), round(item["y_mm"], 4), item["shape"],
                          round(item["w_mm"], 4), round(item["h_mm"], 4)),
    )
    for item in ordered_flashes:
        code = code_for(_aperture_key(item))
        ops.append(("flash", code, item["x_mm"], item["y_mm"]))
    ordered_draws = sorted(
        draws,
        key=lambda item: (round(item["width"], 4), round(item["x1"], 4), round(item["y1"], 4),
                          round(item["x2"], 4), round(item["y2"], 4)),
    )
    for item in ordered_draws:
        width = item["width"] if item["width"] > 0 else 0.25
        code = code_for(("C", round(width, 4)))
        ops.append(("draw", code, item["x1"], item["y1"], item["x2"], item["y2"]))

    lines = [
        "%TF.GenerationSoftware,eprj3-casegen,gerber_synth,1.0*%",
        "%FSLAX46Y46*%",
        "%MOMM*%",
        "%LPD*%",
    ]
    for key, code in apertures.items():
        lines.append(f"%ADD{code}{_aperture_spec(key)}*%")
    for op in ops:
        if op[0] == "flash":
            _, code, x, y = op
            lines.append(f"D{code}*")
            lines.append(f"X{_coord(x)}Y{_coord(y)}D03*")
        else:
            _, code, x1, y1, x2, y2 = op
            lines.append(f"D{code}*")
            lines.append(f"X{_coord(x1)}Y{_coord(y1)}D02*")
            lines.append(f"X{_coord(x2)}Y{_coord(y2)}D01*")
    if regions:
        lines.extend(regions)
    lines.append("M02*")
    return ("\n".join(lines) + "\n").encode("utf-8")


def _render_drill(holes: list[dict]) -> bytes:
    # 按 (直径, x, y) 排序，工具号按直径升序分配，输出十进制 METRIC 坐标。
    tools: dict[float, int] = {}
    diameters = sorted({round(max(h["hole_mm"], 0.01), 3) for h in holes})
    for idx, diameter in enumerate(diameters, 1):
        tools[diameter] = idx
    lines = ["M48", "; DRILL file generated by eprj3-casegen gerber_synth", "METRIC"]
    for diameter, code in sorted(tools.items(), key=lambda kv: kv[1]):
        lines.append(f"T{code}C{diameter:.3f}")
    lines.extend(["%", "G90", "G05"])
    ordered = sorted(holes, key=lambda h: (round(max(h["hole_mm"], 0.01), 3),
                                         round(h["x_mm"], 4), round(h["y_mm"], 4)))
    current = None
    for hole in ordered:
        diameter = round(max(hole["hole_mm"], 0.01), 3)
        code = tools[diameter]
        if code != current:
            lines.append(f"T{code}")
            current = code
        lines.append(f"X{hole['x_mm']:.3f}Y{hole['y_mm']:.3f}")
    lines.append("M30")
    return ("\n".join(lines) + "\n").encode("utf-8")


# Independent plotter glyphs on an 8-unit grid. Unknown characters occupy one box.
_GLYPHS = {
    "S": "876828070524648381602001", "I": "0888 4840 0080", "O": "602001072868878160",
    "4": "60680383", "5": "880804648381602001", "6": "876828070120608385652504",
    "7": "088820", "8": "2464876828070524012060818464", "0": "206081876828070120 0167",
    "T": "0888 4840", "U": "080120608188", "-": "0484", "_": "0080", ".": "4050",
    "P": "00086887856404", "C": "8768280701266081", "B": "00086887766404 6483816000",
    "R": "00086887856404 4480", "E": "88080080 0464", "V": "084088",
    "1": "064840", "2": "0728688785040080", "J": "887872502001", "3": "072868878554 548381602001",
}


def _bottom_silk(pcb: dict) -> list[dict]:
    draws = []
    for (kind, _), (_, body) in pcb["rows"].items():
        if kind != "STRING" or str(body.get("layerId")) != "4":
            continue
        if body.get("origin", "CENTER_MIDDLE") != "CENTER_MIDDLE":
            raise ValueError("GBO 合成仅支持 CENTER_MIDDLE 文字")
        text = body["text"]
        height = body["fontSize"] * MIL
        width = body["strokeWidth"] * MIL
        sign = -1 if body.get("mirror") else 1
        for i, char in enumerate(text):
            if char.isspace():
                continue
            offset = (i - (len(text) - 1) / 2) * .92
            glyph = _GLYPHS.get(char, "0008888000")
            if char == "1" and body.get("fontFamily") == "Simplex":
                glyph = "064840 0080"  # full baseline for the monospaced digit
            for stroke in glyph.split():
                previous = None
                for x, y in zip(stroke[::2], stroke[1::2]):
                    dx = sign * height * (offset + .68 * (int(x) / 8 - .5))
                    dy = height * (int(y) / 8 - .5)
                    u, v = _rotate(dx, dy, -body.get("angle", 0))
                    point = body["x"] * MIL + u, body["y"] * MIL + v
                    if previous:
                        draws.append(dict(x1=previous[0], y1=previous[1],
                                          x2=point[0], y2=point[1], width=width))
                    previous = point
    return draws


def _contour(path: list, scale: float) -> list[str]:
    """Emit a single closed, straight-edged contour. Reject unsupported arcs."""
    if (len(path) < 8 or len(path) % 2 or path[:2] != path[-2:]
            or not all(isinstance(v, (int, float)) for v in path)):
        raise ValueError("需要显式闭合的直线轮廓")
    return [f"X{_coord(x * scale)}Y{_coord(y * scale)}D{2 if i == 0 else 1:02d}*"
            for i, (x, y) in enumerate(zip(path[::2], path[1::2]))]


def _profile(board: dict) -> bytes | None:
    outlines = [(key, b) for (kind, key), (_, b) in board["rows"].items()
                if kind == "POLY" and b.get("layerId") == 11 and b.get("polyType") == "BOARD_OUTLINE"]
    if len(outlines) < 2:
        return None  # Preserve byte-identical fixture archives without cutouts.
    lines = ["%FSLAX46Y46*%", "%MOMM*%", "%LPD*%", "%ADD10C,0.1*%", "D10*"]
    for key, body in outlines:
        if not key.isascii() or not key.replace("_", "").isalnum():
            raise ValueError("板框标识仅支持字母、数字和下划线")
        lines.append(f"G04 BEGIN {key}*")
        lines.extend(_contour(body["path"], MIL))
        lines.append(f"G04 END {key}*")
    return ("\n".join(lines + ["M02*"]) + "\n").encode("ascii")


def _inner_regions(board: dict) -> dict[int, list[str]]:
    layers = {}
    for (kind, _), (_, body) in board["rows"].items():
        if kind != "POURED":
            continue
        layer = int(body.get("layerId", 0))
        if not 15 <= layer <= 46:
            continue
        for fill in body["pourFill"]:
            if not fill["fill"]:
                raise ValueError("内层仅支持实心填充")
            lines = layers.setdefault(layer, [])
            lines.append("G36*")
            # POURED uses 10 mil units. A single region includes all its holes.
            paths = fill["path"]
            if not paths:
                raise ValueError("内层实心填充缺少轮廓")
            for path in paths if isinstance(paths[0], list) else [paths]:
                lines.extend(_contour(path, 10 * MIL))
            lines.append("G37*")
    return layers


def synthesize(pcb_path: str | Path) -> dict[str, bytes]:
    """从 .epcb2 生成 Gerber/Excellon 条目字典（名称 → bytes）。"""
    pcb = Path(pcb_path)
    docs = _load_docs(pcb)
    pads, lines, vias, standalone = _pads_for_pcb(pcb, docs)
    board = next(d for d in docs if d["docType"] == "PCB")
    npth = []
    for pad in standalone:
        hole = pad["hole"]
        if hole and not pad["plated"]:
            if hole.get("holeType") != "ROUND" or hole["width"] != hole["height"]:
                raise ValueError("仅支持圆形非金属化孔")
            npth.append(dict(x_mm=pad["x_mm"], y_mm=pad["y_mm"], hole_mm=hole["width"] * MIL))
    standalone = [p for p in standalone if p["plated"] or not p["hole"]]
    stem = pcb.stem or "board"

    def is_smd(pad: dict) -> bool:
        return (not pad.get("plated") and not pad.get("hole")
                and str(pad.get("padType", "NORMAL")).upper() not in ("VIA", "THERMAL"))

    top_flashes = [p for p in pads + standalone if p["layer"] in ("TOP", "MULTI")]
    bottom_flashes = [p for p in pads + standalone if p["layer"] in ("BOTTOM", "MULTI")]
    for via in vias:
        top_flashes.append({"x_mm": via["x_mm"], "y_mm": via["y_mm"], "shape": "C",
                            "w_mm": via["dia_mm"], "h_mm": via["dia_mm"]})
        bottom_flashes.append({"x_mm": via["x_mm"], "y_mm": via["y_mm"], "shape": "C",
                               "w_mm": via["dia_mm"], "h_mm": via["dia_mm"]})

    top_draws = [ln for ln in lines if ln["layerId"] == 1]
    bottom_draws = [ln for ln in lines if ln["layerId"] == 2]

    entries: dict[str, bytes] = {}
    silk = _bottom_silk(board)
    if silk:
        entries[f"{stem}.GBO"] = _render_gerber([], silk)
    if top_flashes or top_draws:
        entries[f"{stem}.GTL"] = _render_gerber(top_flashes, top_draws)
    if bottom_flashes or bottom_draws:
        entries[f"{stem}.GBL"] = _render_gerber(bottom_flashes, bottom_draws)

    regions = _inner_regions(board)
    inner_draws = {}
    for ln in lines:
        if 15 <= ln["layerId"] <= 46:
            inner_draws.setdefault(ln["layerId"], []).append(ln)
    for layer_id in sorted(regions.keys() | inner_draws.keys()):
        entries[f"{stem}.G{layer_id - 13}L"] = _render_gerber(
            [], inner_draws.get(layer_id, []), regions.get(layer_id))

    top_paste = [p for p in pads + standalone
                 if p["layer"] in ("TOP",) and is_smd(p)]
    bottom_paste = [p for p in pads + standalone
                    if p["layer"] in ("BOTTOM",) and is_smd(p)]
    if top_paste:
        entries[f"{stem}.GTP"] = _render_gerber(
            [{"x_mm": p["x_mm"], "y_mm": p["y_mm"], "shape": p["shape"],
              "w_mm": p["w_mm"], "h_mm": p["h_mm"]} for p in top_paste], [])
    if bottom_paste:
        entries[f"{stem}.GBP"] = _render_gerber(
            [{"x_mm": p["x_mm"], "y_mm": p["y_mm"], "shape": p["shape"],
              "w_mm": p["w_mm"], "h_mm": p["h_mm"]} for p in bottom_paste], [])

    xs = [p["x_mm"] for p in top_flashes + bottom_flashes]
    ys = [p["y_mm"] for p in top_flashes + bottom_flashes]
    for ln in lines:
        xs.extend([ln["x1"], ln["x2"]])
        ys.extend([ln["y1"], ln["y2"]])
    if xs and ys:
        xmin, xmax, ymin, ymax = min(xs), max(xs), min(ys), max(ys)
    else:
        xmin, ymin, xmax, ymax = 0.0, 0.0, 50.0, 50.0
    margin = 2.0
    rect = [(xmin - margin, ymin - margin), (xmax + margin, ymin - margin),
            (xmax + margin, ymax + margin), (xmin - margin, ymax + margin)]
    outline_draws = [
        {"x1": rect[0][0], "y1": rect[0][1], "x2": rect[1][0], "y2": rect[1][1], "width": 0.1},
        {"x1": rect[1][0], "y1": rect[1][1], "x2": rect[2][0], "y2": rect[2][1], "width": 0.1},
        {"x1": rect[2][0], "y1": rect[2][1], "x2": rect[3][0], "y2": rect[3][1], "width": 0.1},
        {"x1": rect[3][0], "y1": rect[3][1], "x2": rect[0][0], "y2": rect[0][1], "width": 0.1},
    ]
    entries[f"{stem}.GKO"] = _profile(board) or _render_gerber([], outline_draws)

    if npth:
        entries[f"{stem}-NPTH.DRL"] = _render_drill(npth)
    holes = [via for via in vias if via["hole_mm"] > 0]
    if holes:
        entries[f"{stem}.DRL"] = _render_drill(holes)
    return entries


def write_package(project_dir: str | Path, zip_path: str | Path, pcb_path: str | Path | None = None) -> Path:
    """生成制造包并写出确定性 ZIP。pcb_path 缺省时在 project_dir 下查找唯一 .epcb2。"""
    if pcb_path is None:
        root = Path(project_dir)
        hits = sorted(root.rglob("*.epcb2"))
        if len(hits) != 1:
            raise ValueError(f"{root}: 需要恰好一个 .epcb2（实际 {len(hits)} 个）")
        pcb_path = hits[0]
    entries = synthesize(pcb_path)
    return ziputil.write_deterministic(zip_path, entries)


__all__ = ["pad_world_positions", "synthesize", "write_package"]