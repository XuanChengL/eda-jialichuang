"""Optional manufacturing checks. Preserve missing evidence as coverage gaps."""
from . import creepage, drill, gerber, lvs, source, stencil_silk


def analyze(project, board, rules, path, issues, coverage, gaps, context=None):
    doc = next(d for _, d, _ in project.documents if d.kind == "PCB")
    stack = source.inner_layers(doc) if path else ()
    package = gerber.load_package(path, stack) if path else gerber.Package()
    bands = rules.get("isolation_bands", [])
    regions = None
    artwork, stats, holes = {}, None, None
    try:
        if package.copper:
            regions = sum(s.kind == "region" and s.dark for layer in package.copper.values()
                          for s in layer)
            stats, artwork = lvs.analyze(package, board, issues, context)
            if stats["unknown_pads"] or not stats["expected_pads"]:
                gaps.append("光绘连通性缺少可定位的有网焊盘")
        if package.drills or package.copper:
            holes = drill.check_vias(doc, board, package.holes, issues)
        pours, fills = source.pours(doc, regions, issues)
        distances = creepage.analyze(project, board, doc, fills, package, artwork, bands, issues)
        if context is not None and path:
            context["slots"] = [ring for slot in creepage.slots(package) for ring in slot.rings]
        paste = stencil_silk.stencil(package, rules.get("manufacturing", {}), issues)
        silk = stencil_silk.silkscreen(doc, package, issues)
    except (TypeError, IndexError, KeyError, ArithmeticError) as exc:
        raise ValueError(f"制造几何数据无效 {exc}") from exc
    for band, result in zip(bands, distances):
        if ("min_creepage_mm" in band or "min_clearance_mm" in band) and "creepage_mm" not in result:
            gaps.append(f"隔离带 {band['id']} 缺少可测的同层异域铜或连通板面")
    coverage.update(gerber_lvs=bool(stats and stats["expected_pads"]),
                    creepage_checked=sum("creepage_mm" in row for row in distances),
                    stencil_checked=paste["openings"], silkscreen_checked=silk["verified"])
    return dict(drill=holes, lvs=stats, pours=pours, isolation_bands=distances, stencil=paste,
                silkscreen=silk)
