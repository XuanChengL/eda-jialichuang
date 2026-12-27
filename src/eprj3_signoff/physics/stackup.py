"""Thickness inference. Solder masks do not conduct or count towards core thickness."""
import json
from math import isfinite

from ..manufacturing.source import MIL


def rho(temperature=20., config=None):
    config = config or {}
    result = config.get("copper_resistivity_20c_ohm_m", 1.724e-8) * (
        1 + config.get("alpha_20_per_k", .00393)*(temperature-20))
    if not isfinite(result) or result <= 0:
        raise ValueError("invalid resistivity")
    return result


def resolve(doc, config):
    layers = []
    types = {int(r.body["layerId"]): r.body.get("layerType") for r in doc.records("LAYER")
             if "layerId" in r.body}
    for row in doc.records("LAYER_PHYS"):
        key = row.header["id"]
        if isinstance(key, str):
            key = json.loads(key)
        k = int(key[1])
        cu = k in (1, 2) or 15 <= k <= 46 or types.get(k) in ("COPPER", "SIGNAL", "PLANE")
        if cu or 361 <= k <= 400 or types.get(k) == "DIELECTRIC":
            layers.append((row.body["zIndex"], k, float(row.body["thickness"]), cu))
    layers.sort()
    raw = {k: t for _, k, t, _ in layers}
    if not all(map(isfinite, raw.values())):
        raise ValueError("invalid thickness")
    unit = config.get("unit", "auto")
    result = dict(raw_thickness_by_layer=raw, rules_unit=unit, unit_resolved=None,
                  canvas_unit=next((r.body.get("unit") for r in doc.records("CANVAS")), None),
                  candidates={}, layers=[k for _, k, _, cu in layers if cu])
    valid = {}
    scales = {"mil": MIL, "decimm": .1}
    for name, scale in scales.items():
        copper = [t*scale for _, _, t, cu in layers if cu]
        core = [t*scale for _, _, t, cu in layers if not cu]
        total = sum(copper)+sum(core)
        result["candidates"][name] = dict(T_sum_mm=total, copper_mm=copper, dielectric_mm=core)
        if (len(copper) >= 2 and core and .3 <= total <= 5 and len(raw) == len(layers)
                and all(.005 <= t <= .30 for t in copper) and all(.02 <= t <= 5 for t in core)):
            valid[name] = (min(abs(total-s) for s in (.4, .6, .8, 1, 1.2, 1.6, 2, 2.4, 3, 3.2, 4)),
                           max(min(abs(t-s) for s in (.0175, .035, .07)) for t in copper))
    source = "declared"
    if unit == "auto":
        if len(valid) == 1:
            unit, source = next(iter(valid)), "auto_unique"
        elif valid:
            for name, (board, cu) in valid.items():
                if board <= .15 and cu <= .006 and max(x[0] for x in valid.values()) > .5:
                    unit, source = name, "auto_standard"
            if unit == "auto":
                return dict(result, reason="multiple_feasible_units")
        else:
            return dict(result, reason="no_feasible_unit")
    elif unit not in valid:
        return dict(result, reason="unit_missing" if unit == "unknown" else "declared_unit_implausible")
    z, thickness, centers, sheet = 0., {}, {}, {}
    for _, k, t, cu in layers:
        t *= scales[unit]
        if cu:
            thickness[k], centers[k], sheet[k] = t, z+t/2, rho(config=config)*1000/t
        z += t
    return dict(result, unit_resolved=unit, unit_source=source, thickness_mm=z,
                copper_mm=thickness, dielectric_mm=z-sum(thickness.values()), z_mm=centers,
                delta_z_mm=[centers[b]-centers[a] for a, b in zip(centers, list(centers)[1:])],
                sheet_ohm=sheet, sheet_s={k: 1/v for k, v in sheet.items()})
