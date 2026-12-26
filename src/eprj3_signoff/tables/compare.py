"""沿用 SCH ↔ PCB 的判断，以单张 PCB 的放置实例为外表基准。"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from dataclasses import asdict
from statistics import median

from ..extract import Placement, Project
from .bom import Group
from .common import normalize
from .cpl import Pick, Point

MIL = 0.0254


class Audit:
    def __init__(self, project: Project, result: dict, strict: bool):
        self.project = project
        self.board = {ref: parts[0] for ref, parts in project.pcb.items()}
        self.fitted = {ref for ref, part in self.board.items() if not part.dnp}
        self.result = result
        self.strict = strict
        self.dnp_rows = defaultdict(list)

    def issue(self, rule, ref, detail, rows=(), *, warn=False, **evidence):
        sources = [asdict(p.source) for p in self.project.pcb.get(ref, ())]
        self.result["issues"].append(dict(
            rule_id=rule, designator=ref, detail=detail, sources=sources,
            severity="WARN" if warn and not self.strict else "ERROR",
            confidence="INFERRED" if warn else "CONFIRMED",
            locations=sources + [row.location() for row in rows], evidence=evidence,
        ))

    def notices(self, notices):
        for note in notices:
            self.issue(note.rule, note.ref, note.detail, [note.row], warn=True)

    def quantities(self, group: Group):
        refs = group.refs
        expected = 0 if group.dnp else len(refs)
        if group.qty is not None and group.qty != expected:
            self.issue("BOM_QTY_MISMATCH", ", ".join(refs), "分组数量不符", [group.row],
                       expected=expected, observed=group.qty)
        if group.top is None and group.bottom is None:
            return
        layers = Counter(self.board[r].source.layer for r in refs if r in self.board and not group.dnp)
        known = layers["TOP"] + layers["BOTTOM"] == expected
        observed = {"TOP": group.top, "BOTTOM": group.bottom}
        wrong_side = known and any(n is not None and layers[k] != n for k, n in observed.items())
        wrong_total = (None not in observed.values() and group.top + group.bottom !=
                       (group.qty if group.qty is not None else expected))
        if wrong_side or wrong_total:
            self.issue("BOM_SIDE_QTY_MISMATCH", ", ".join(refs), "顶底面分列数量不符",
                       [group.row], expected=dict(layers), observed=observed, total=expected)

    def bom(self, groups: list[Group], notices):
        self.notices(notices)
        purchased = defaultdict(list)
        for group in groups:
            self.quantities(group)
            row = group.row
            for ref in group.refs:
                (self.dnp_rows if group.dnp else purchased)[ref].append(row)
                if group.conflict:
                    self.issue("BOM_DNP_CONFLICT", ref, "行内装配状态矛盾", [row])
                part = self.board.get(ref)
                if not part:
                    continue
                code = normalize(row.cells.get("ccode", "")).upper()
                if part.ccode and re.fullmatch("C[0-9]+", code) and code != part.ccode:
                    self.issue("BOM_CCODE_MISMATCH", ref, "立创 C 编号不一致", [row],
                               expected=part.ccode, observed=code)
                fp = normalize(row.cells.get("footprint", ""))
                if (fp and part.footprint and part.footprint != part.footprint_id
                        and fp.casefold() not in {normalize(part.footprint).casefold(),
                                                  part.footprint_id.casefold()}):
                    self.issue("BOM_FOOTPRINT_MISMATCH", ref, "封装不一致", [row],
                               expected=part.footprint, observed=fp)
        for ref in sorted(purchased.keys() | self.dnp_rows.keys() | self.fitted):
            buy, skip = purchased.get(ref, []), self.dnp_rows.get(ref, [])
            rows = buy + skip
            if len(buy) > 1 or len(skip) > 1:
                self.issue("BOM_DUPLICATE_DESIGNATOR", ref, "同一装配状态重复位号", rows)
            if ref not in self.board:
                self.issue("BOM_EXTRA_COMPONENT", ref, "PCB 无此位号", rows)
            if skip and (buy or ref in self.fitted):
                self.issue("BOM_DNP_CONFLICT", ref, "DNP 与实装状态冲突", rows)
            if buy and (skip or ref in self.board and ref not in self.fitted):
                self.issue("BOM_DNP_LEAK", ref, "DNP 混入采购表", rows)
            if ref in self.fitted and not rows:
                self.issue("BOM_MISSING_COMPONENT", ref, "采购表缺少实装器件")
        self.result["summary"]["bom"] = dict(
            groups=sum(not g.dnp for g in groups), fitted=len(purchased),
            matched=len(self.fitted.intersection(purchased)), dnp=sorted(self.dnp_rows),
        )

    def cpl(self, picks: list[Pick], notices, *, scope, origin, pos_tol, pin_tol, angle_tol):
        self.notices(notices)
        expected = self.fitted.copy()
        if scope == "smd-only":
            for ref in sorted(self.fitted):
                layers = {p.layer_id for p in self.project.pads_for(self.board[ref]) if p.num}
                if "12" in layers:
                    expected.remove(ref)
                elif not layers or not layers <= {"1", "2"}:
                    expected.remove(ref)
                    self.issue("CPL_FRAME_UNRESOLVED", ref, "无法从编号焊盘确认贴片范围", warn=True)
        by_ref = defaultdict(list)
        for pick in picks:
            by_ref[pick.ref].append(pick)
        matched = {}
        for ref in sorted(expected | by_ref.keys()):
            items = by_ref.get(ref, [])
            rows = [p.row for p in items]
            if len(items) > 1:
                self.issue("CPL_DUPLICATE_DESIGNATOR", ref, "贴装表重复位号", rows)
            if not items:
                self.issue("CPL_MISSING_COMPONENT", ref, "贴装表缺少实装器件")
                continue
            if ref not in self.board:
                self.issue("CPL_EXTRA_COMPONENT", ref, "PCB 无此位号", rows)
            if ref in self.dnp_rows or ref in self.board and ref not in self.fitted:
                self.issue("CPL_DNP_LEAK", ref, "DNP 混入贴装表", rows + self.dnp_rows.get(ref, []))
            if ref in expected and len(items) == 1 and len(self.project.pcb[ref]) == 1:
                matched[ref] = items[0]

        centers = {ref: _center(self.board[ref]) for ref in matched}
        shift = (0.0, 0.0)
        if origin is not None:
            shift = tuple(-v for v in origin)
        else:
            shift, affected = _offset(matched, centers, pos_tol)
            if shift != (0.0, 0.0):
                self.issue("CPL_ORIGIN_OFFSET", "", "全板中心存在统一平移，已按该偏移核对残差",
                           warn=True, offset_mm=shift, affected=affected)

        stats = {side: dict(count=0, checked=0, passed=0, max_residual_mm=None)
                 for side in ("TOP", "BOTTOM")}
        position, rotation = [], []
        for ref, pick in matched.items():
            part = self.board[ref]
            src = part.source
            missing = []
            if src.layer not in stats:
                missing.append("PCB 层面")
            else:
                stats[src.layer]["count"] += 1
                if pick.side != src.layer:
                    self.issue("CPL_LAYER_MISMATCH", ref, "层面不一致", [pick.row],
                               expected=src.layer, observed=pick.side)
            if src.rotation is None:
                missing.append("PCB 角度")
            else:
                angle = _number(src.rotation) % 360
                diff = abs((pick.rotation - angle + 180) % 360 - 180)
                rotation.append(diff)
                if _exceeds(diff, angle_tol):
                    self.issue("CPL_ROTATION_DRIFT", ref, "旋转角超差", [pick.row],
                               expected=angle, observed=pick.rotation, residual_deg=diff)
            if centers[ref] is None:
                missing.append("PCB 中心")
            else:
                center = _add(centers[ref], shift)
                distances = {"mid": math.dist(center, pick.mid)}
                if pick.anchor is not None:
                    distances["ref"] = math.dist(center, pick.anchor)
                residual = max(distances.values())
                position.append(residual)
                if _exceeds(residual, pos_tol):
                    self.issue("CPL_POS_DRIFT", ref, "中心或参考点超差", [pick.row],
                               expected=center, observed=dict(mid=pick.mid, ref=pick.anchor),
                               residual_mm=distances)
            if pick.pin1 is None:
                missing.append("CPL 一脚坐标")
            if not missing:
                pin = _pin1(self.project, part, center, angle)
                if pin is None:
                    missing.append("唯一的 1 号焊盘中心")
                else:
                    residual = math.dist(pin, pick.pin1)
                    side = stats[src.layer]
                    side["checked"] += 1
                    side["max_residual_mm"] = max(side["max_residual_mm"] or 0, residual)
                    if _exceeds(residual, pin_tol):
                        self.issue("CPL_PIN1_DRIFT", ref, "一脚坐标超差", [pick.row],
                                   expected=pin, observed=pick.pin1, residual_mm=residual)
                    else:
                        side["passed"] += 1
            if missing:
                self.issue("CPL_FRAME_UNRESOLVED", ref, "无法确认 " + "、".join(missing),
                           [pick.row], warn=True, missing=missing)
        self.result["summary"]["cpl"] = dict(
            scope=scope, expected=len(expected), rows=len(picks), matched=len(matched),
            offset_mm=shift, pin1=stats, position_checked=len(position), rotation_checked=len(rotation),
            max_position_mm=max(position, default=None), max_angle_deg=max(rotation, default=None),
        )

    def finish(self):
        result = self.result
        summary = result["summary"]
        for issue in result["issues"]:
            issue.setdefault("locations", issue["sources"])
            issue.setdefault("confidence", "CONFIRMED" if issue["severity"] == "ERROR" else "INFERRED")
            issue.setdefault("evidence", {"detail": issue["detail"]})
        counts = Counter(i["severity"] for i in result["issues"])
        summary.update(errors=counts["ERROR"], warnings=counts["WARN"])
        coverage = {"sch_pcb": True, "bom": "bom" in summary, "cpl": "cpl" in summary}
        if "cpl" in summary:
            coverage["pin1_checked"] = sum(s["checked"] for s in summary["cpl"]["pin1"].values())
            coverage["unresolved"] = sum(i["rule_id"] == "CPL_FRAME_UNRESOLVED" for i in result["issues"])
        status = "FAIL" if summary["errors"] else "WARN" if summary["warnings"] else "PASS"
        result.update(schema="eprj3-signoff/report@1", status=status, coverage=coverage)


def _exceeds(value: float, tolerance: float) -> bool:
    # 单位换算和三角函数会在恰好等于容差时引入浮点尾差。
    return value > tolerance and not math.isclose(value, tolerance, rel_tol=0, abs_tol=1e-12)


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError("PCB 坐标或角度必须是有限数字")
    return value


def _center(part: Placement):
    s = part.source
    if s.x is None or s.y is None:
        return None
    return _number(s.x) * MIL, _number(s.y) * MIL


def _add(a: Point, b: Point) -> Point:
    return a[0] + b[0], a[1] + b[1]


def _offset(matched, centers, tol):
    # 至少两个不同位置，且严格多数（≥60%，至少 2 颗）中心均超差并落在同一平移容差内；
    # 允许存在少量真漂移离群件，统一平移后再单独检出它们的 CPL_POS_DRIFT。
    valid = [(r, centers[r], p.mid) for r, p in matched.items() if centers[r] is not None]
    if len(valid) < 2:
        return (0.0, 0.0), []
    deltas = [(r, c, (m[0] - c[0], m[1] - c[1])) for r, c, m in valid]
    med = tuple(median(axis) for axis in zip(*(d for _, _, d in deltas)))
    inliers = [(r, c, d) for r, c, d in deltas
               if _exceeds(math.hypot(*d), tol) and not _exceeds(math.dist(d, med), tol)]
    required = max(2, math.ceil(0.6 * len(deltas)))
    if len(inliers) < required or len({c for _, c, _ in inliers}) < 2:
        return (0.0, 0.0), []
    shift = tuple(median(axis) for axis in zip(*(d for _, _, d in inliers)))
    if (not _exceeds(math.hypot(*shift), tol)
            or any(_exceeds(math.dist(d, shift), tol) for _, _, d in inliers)):
        return (0.0, 0.0), []
    return shift, sorted(r for r, _, _ in deltas)


def _pin1(project: Project, part: Placement, center: Point, angle: float):
    pads = [p for p in project.pads_for(part) if p.num == "1"]
    if len(pads) != 1 or pads[0].center_x is None or pads[0].center_y is None:
        return None
    return pad_position(part, pads[0], center, angle)


def pad_position(part, pad, center=None, angle=None):
    if center is None:
        center = _center(part)
    if center is None or pad.center_x is None or pad.center_y is None:
        return None
    if angle is None:
        angle = _number(part.source.rotation if part.source.rotation is not None else 0)
    x, y = _number(pad.center_x), _number(pad.center_y)
    if part.source.layer == "BOTTOM":
        y = -y
    radians = math.radians(angle)
    c, s = math.cos(radians), math.sin(radians)
    return _add(center, (MIL * (c*x - s*y), MIL * (s*x + c*y)))
