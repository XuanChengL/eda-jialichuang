"""Project audit data to the self-contained Canvas viewer."""
import base64
import json
import re
from pathlib import Path
import zlib

from .fix_plan import pick
from .manufacturing.source import paths
from .tables.compare import MIL, pad_position


def bbox(points):
    x, y = zip(*points)
    return [min(x), min(y), max(x), max(y)]


def assembly(project, physics):
    _, doc, lib = next(row for row in project.documents if row[1].kind == "PCB")
    outline, parts, points = [], [], []
    for r in doc.records("POLY"):
        if r.body.get("layerId") == 11 and r.body.get("path"):
            outline.extend(ring for ring in paths(r.body["path"], MIL) if len(ring) >= 3)
    for ref, group in sorted(project.pcb.items()):
        for part in group:
            s = part.source
            x, y = (round(v*MIL, 5) if v is not None else None for v in (s.x, s.y))
            pads, first, extents = [], [], []
            if x is not None and y is not None:
                extents.append((x, y))
            for pad in project.pads_for(part):
                xy = pad_position(part, pad)
                if not xy:
                    continue
                body = lib["FOOTPRINT", part.footprint_id].rows["PAD", pad.id].body
                spec = body.get("defaultPad") or body
                if isinstance(spec, list):
                    spec = dict(width=spec[1], height=spec[2]) if len(spec) >= 3 and all(
                        isinstance(n, (int, float)) for n in spec[1:3]) else {}
                w = round((spec.get("width") or spec.get("diameter") or 0)*MIL, 5)
                h = round((spec.get("height") or 0)*MIL, 5) or w
                angle = (s.rotation or 0) + (body.get("padAngle") or 0)*(-1 if s.layer == "BOTTOM" else 1)
                u, v = (round(a, 5) for a in xy)
                pads.append([u, v, w, h, angle])
                radius = max(w, h)/2
                extents.extend([(u-radius, v-radius), (u+radius, v+radius)])
                if pad.num == "1":
                    first.append([u, v])
            points.extend(extents)
            parts.append(dict(ref=ref, side=s.layer, x_mm=x, y_mm=y, rotation_deg=s.rotation,
                              ccode=part.ccode, value=project.attrs(part).get("Value") or part.model,
                              footprint=part.footprint or part.footprint_id, dnp=part.dnp or not part.add_into_bom,
                              pin1_mm=first[0] if len(first) == 1 else None, pads=pads,
                              bbox_mm=bbox(extents) if extents else None))
    for pad in doc.records("PAD"):
        x, y = pad.body.get("centerX"), pad.body.get("centerY")
        if x is not None and y is not None:
            points.append((x*MIL, y*MIL))
    bounds = bbox([p for ring in outline for p in ring]) if outline else physics["board"].get("bbox_mm")
    return dict(board_bbox_mm=bounds or bbox(points or [(0, 0), (1, 1)]), outline_mm=outline, components=parts)


def copper(ctx):
    """Store vector contours and round strokes in µm. No raster tiles."""
    islands, geometry = [], []
    for root, layer, nets, shapes in ctx.get("islands", []):
        box = bbox([p for s in shapes for p in (s.box[:2], s.box[2:])])
        islands.append(dict(id=root, layer=layer, nets=nets, bbox_mm=box))
        vectors = []
        for s in shapes:
            if s.rings:
                vectors.append([[[round(x*1000), round(y*1000)] for x, y in ring] for ring in s.rings])
            else:
                vectors.append([round(x*1000) for x in (*s.a, *s.b, s.r)])
        geometry.append(vectors)
    data = json.dumps(geometry, separators=(",", ":")).encode()
    if len(data) > 80_000:
        # Delta coding preserves all vertices while making repeated strokes compressible.
        x = y = 0

        def delta(u, v):
            nonlocal x, y
            dx, dy = u-x, v-y
            x, y = u, v
            return dx, dy

        for shapes in geometry:
            for i, item in enumerate(shapes):
                if isinstance(item[0], int):
                    shapes[i] = [*delta(*item[:2]), *delta(*item[2:4]), item[4]]
                else:
                    shapes[i] = [[delta(*p) for p in ring] for ring in item]
        data = json.dumps(geometry, separators=(",", ":")).encode()
        return dict(copper_islands=islands, vectors_deflate=base64.b64encode(zlib.compress(data, 9)).decode())
    return dict(copper_islands=islands, vectors=geometry)


def manufacturing(result, ctx, present):
    stats = result["summary"]["manufacturing"]
    m = dict(gerber_present=present, lvs=stats["lvs"] or {}, shorts=[], opens=[], stitching=[],
             isolation_bands=[], creepage_paths=[], slots=ctx.get("slots", []), **copper(ctx))
    if "project" in ctx:
        doc = next(d for _, d, _ in ctx["project"].documents if d.kind == "PCB")
        for region in doc.records("REGION"):
            body = region.body
            if body.get("regionType") == "PROHIBIT" and body.get("path"):
                layer = body.get("layerId", 12)
                for ring in paths(body["path"], MIL):
                    m["isolation_bands"].append(dict(id="PROHIBIT", polygon_mm=ring,
                                                     layers=[] if layer == 12 else [layer], nets=[]))
    for band, row in zip(ctx["rules"].get("isolation_bands", []), stats["isolation_bands"]):
        nets = band.get("domain_a_nets", []) + band.get("domain_b_nets", [])
        m["isolation_bands"].append(dict(id=band["id"], polygon_mm=band["polygon"],
                                         layers=band.get("layers", []), nets=nets))
        m["slots"].extend(band.get("slots", []))
        if row.get("creepage_path_mm"):
            # Report a slot width only for an unambiguous, axis-aligned rectangle.
            width = None
            if len(band.get("slots", [])) == 1:
                slot = band["slots"][0]
                x, y = zip(*slot)
                if len(set(x)) == len(set(y)) == 2 and len(set(map(tuple, slot))) == 4:
                    width = min(max(x)-min(x), max(y)-min(y))
            m["creepage_paths"].append(dict(id=band["id"], polyline_mm=row["creepage_path_mm"],
                slot_width_mm=width,
                layer=row["creepage_layer"], nets=nets, required_mm=band.get("min_creepage_mm"),
                **pick(row, "clearance_mm creepage_mm")))
    for i, finding in enumerate(result["issues"], 1):
        e = finding.get("evidence", {})
        rule = finding["rule_id"]
        tag = dict(rule_id=rule, issue=f"I{i}", nets=finding["nets"])
        if rule == "RETURN_PATH_SPLIT_CROSSING":
            m["stitching"].append(dict(tag, layer=e["reference_layer"],
                **pick(e, "crossing_points_mm trace_segment stitching_candidates stitching_reason reference_net")))
        if rule in ("GERBER_LVS_SHORT", "GERBER_LVS_OPEN"):
            group = m["shorts" if rule.endswith("SHORT") else "opens"]
            clusters = e.get("clusters") or [dict(pads=e.get("contacts", []))]
            group.append(dict(tag, clusters=[[[p["x_mm"], p["y_mm"], p["layer"]]
                                             for p in c["pads"] if p.get("x_mm") is not None] for c in clusters]))
    return m


def safe_json(data):
    text = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    # Keep the exact parsed value even if a design name contains a scanner keyword.
    pattern = r"[&<>\u2028\u2029]|https?://|cdn|@import|innerHTML|outerHTML|insertAdjacentHTML|document\.write|eval\(|new Function|fetch|XMLHttpRequest|WebSocket|EventSource"
    return re.sub(pattern, lambda m: "\\u%04x" % ord(m[0][0]) + m[0][1:], text, flags=re.I)


def render(meta, result, ctx, issues, power, present):
    physics = ctx["physics"]
    solve = physics["solve"]["converged"]
    stats = result["summary"]
    summary = pick(stats, "errors warnings total_issues pcb nets")
    summary["netlist"] = pick(stats["netlist"], "matched")
    summary.update(pick(stats["power_integrity"], "total_solve_ms"))
    data = dict(schema="eprj3-signoff/workbench@1", meta=meta, summary=summary, coverage=result["coverage"],
                stackup=physics.get("stackup", {}), issues=issues, physics=physics,
                physics_status=dict(available=bool(physics["networks"]), solve_ok=solve,
                                    reason=None if solve else physics["gaps"] or "NO_FIELDS"),
                manufacturing=manufacturing(result, ctx, present), hand_solder=assembly(ctx["project"], physics),
                power_up=power, ui=dict(version="1", modules=["power", "physics", "thermal", "return_path",
                    "kelvin", "hot_loop", "manufacturing", "reconcile", "safety"]))
    template = Path(__file__).with_suffix(".html").read_text("utf-8")
    return template.replace("%%SIGNOFF_DATA%%", safe_json(data)).encode()
