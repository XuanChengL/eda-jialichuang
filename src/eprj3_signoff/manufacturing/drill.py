"""Excellon drill and slot features, independent of local tool numbering."""
import re
from dataclasses import dataclass
from math import dist

from .common import finding


@dataclass
class Hole:
    xy: tuple
    diameter: float
    pth: bool
    end: tuple | None
    sources: list
    line: int

    def key(self):
        a, b = self.xy, self.end
        if b and b < a:
            a, b = b, a
        return (*map(lambda x: round(x, 3), (*a, self.diameter)), self.pth,
                b and tuple(round(x, 3) for x in b))


def parse_drill(text, name):
    pth = not re.search(r"NPTH|NON[-_ ]?PLATED", name.rsplit("/", 1)[-1]+" "+text[:1024], re.I)
    tools, holes = {}, []
    scale = tool = None
    point = (0., 0.)
    fmt = re.search(r"FILE_FORMAT\s*=\s*(\d):(\d)", text, re.I)

    def position(s, last):
        xy = list(last)
        if not s or not re.fullmatch(r"(?:X[+-]?[\d.]+)?(?:Y[+-]?[\d.]+)?", s):
            raise ValueError(f"invalid drill coordinate {s}")
        for k, v in re.findall(r"([XY])([+-]?[\d.]+)", s):
            if "." in v:
                value = float(v)
            else:
                digits = v.lstrip("+-")
                # Excellon LZ retains leading zeros, TZ retains trailing zeros.
                if lz:
                    digits = digits.ljust(whole+fraction, "0")
                value = int(digits) * (-1 if v.startswith("-") else 1) / 10**fraction
            xy[int(k == "Y")] = value*scale
        return tuple(xy)

    for line, row in enumerate(text.upper().splitlines(), 1):
        s = row.partition(";")[0].strip().replace(" ", "")
        if s in ("T0", "T00"):
            tool = None
            continue
        if s in ("", "M48", "%", "G05", "G90", "M95"):
            continue
        if s in ("M30", "M00"):
            if not scale:
                raise ValueError("missing Excellon units")
            return holes
        if s.startswith(("METRIC", "INCH")) or s in ("M71", "M72"):
            scale = 1 if s.startswith(("METRIC", "M71")) else 25.4
            whole, fraction = (3, 3) if scale == 1 else (2, 4)
            lz = ",LZ" in s
            if fmt:
                whole, fraction = map(int, fmt.groups())
            if m := re.search(r"(0+)\.(0+)", s):
                whole, fraction = map(len, m.groups())
            continue
        if not scale:
            raise ValueError("missing Excellon units")
        if m := re.fullmatch(r"T(\d+)(?:(?:[FS]\d+)*C([\d.]+)(?:[FS]\d+)*)?", s):
            code = int(m[1])
            if m[2]:
                tools[code] = float(m[2])*scale
                if not 0 < tools[code] < 1000:
                    raise ValueError("invalid drill diameter")
            elif code in tools:
                tool = tools[code]
            else:
                raise ValueError("undefined drill tool")
            continue
        if not tool:
            raise ValueError("missing drill tool")
        start, slot, end = s.partition("G85")
        a = position(start, point) if start else point
        b = position(end, a) if slot else None
        point = b or a
        holes.append(Hole(a, tool, pth, b, [name], line))
    raise ValueError("incomplete Excellon file")


def deduplicate(holes):
    unique = {}
    for h in holes:
        old = unique.setdefault(h.key(), h)
        if old is not h:
            old.sources.extend(s for s in h.sources if s not in old.sources)
    return list(unique.values())


def check_vias(doc, board, holes, issues):
    pads = [(p["x_mm"], p["y_mm"]) for p in board.physical.values()
            if p["layer"] == "MULTI" and p["x_mm"] is not None]
    candidates = {i: h for i, h in enumerate(holes) if h.pth and not h.end}
    vias = list(doc.records("VIA"))
    matched = extra = 0
    for record in vias:
        b = record.body
        xy = b["centerX"]*.0254, b["centerY"]*.0254
        diameter = b["holeDiameter"]*.0254
        best = min(((dist(h.xy, xy), abs(h.diameter-diameter), i) for i, h in candidates.items()
                    if abs(h.xy[0]-xy[0]) <= .050000001 and
                    abs(h.diameter-diameter) <= .050000001), default=None)
        if best and best[0] <= .050000001:
            matched += 1
            del candidates[best[2]]
        else:
            issues.append(finding("DRILL_VIA_MISMATCH", "过孔缺少匹配的金属化钻孔",
                                  "核对孔位、孔径及钻孔文件版本", nets=[b.get("netName")],
                                  xy_mm=xy, diameter_mm=diameter, line=record.line_no))
    for hole in candidates.values():
        if any(dist(hole.xy, p) <= .050000001 for p in pads):
            continue
        extra += 1
        issues.append(finding("DRILL_VIA_MISMATCH", "多余的金属化钻孔",
                              "检查过孔、通孔焊盘及钻孔文件版本", xy_mm=hole.xy,
                              diameter_mm=hole.diameter, files=hole.sources, line=hole.line))
    slots = sum(h.end is not None for h in holes)
    return dict(features=len(holes), round_holes=len(holes)-slots, slots=slots, vias=len(vias),
                matched_vias=matched, extra=extra, mismatches=len(vias)-matched+extra)
