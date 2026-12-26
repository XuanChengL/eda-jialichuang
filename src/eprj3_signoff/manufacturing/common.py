def finding(rule, detail, hint, *, warn=False, inferred=False, nets=(), refs=(), locations=(), **evidence):
    refs = sorted(set(filter(None, refs)))
    return dict(rule_id=rule, severity="WARN" if warn else "ERROR",
                confidence="INFERRED" if inferred else "CONFIRMED", detail=detail,
                designator=", ".join(refs), designators=refs, nets=sorted(set(filter(None, nets))),
                locations=list(locations), evidence=evidence, fix_target=refs, fix_hint=hint)
