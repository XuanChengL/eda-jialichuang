"""RS-274X artwork in file order. No external commands or macro evaluation."""
import ast
import operator
import re
import zlib
from bisect import bisect_right
from dataclasses import dataclass, field
from math import atan2, cos, dist, pi, radians, sin, tau
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from ..tables.xlsx import _validate
from .drill import deduplicate, parse_drill
from .geometry import Shape, arc, rotate


@dataclass
class Package:
    copper: dict = field(default_factory=dict)
    paste: dict = field(default_factory=dict)
    silk: dict = field(default_factory=dict)
    outline: dict = field(default_factory=dict)
    holes: list = field(default_factory=list)
    drills: bool = False


def layer(name, header):
    ext = Path(name).suffix.upper()[1:]
    fixed = {"GTL": ("copper", 1), "GBL": ("copper", 2), "GTP": ("paste", 1),
             "GBP": ("paste", 2), "GTO": ("silk", 1), "GBO": ("silk", 2),
             "GKO": ("outline", "GKO"), "GM1": ("outline", "GM1")}
    if ext in fixed:
        return fixed[ext]
    if not re.fullmatch(r"G(?:L\d+|\d+L?|BR|ER)", ext):
        return None
    m = re.search(r"G04\s+Layer\s*:?\s*([^*]+)", header, re.I)
    label = re.sub(r"\s", "", m[1]).upper() if m else ""
    if label in ("TOPLAYER", "BOTTOMLAYER"):
        return "copper", 1 if label.startswith("TOP") else 2
    if m := re.match(r"INNER(?:LAYER)?(\d+)", label):
        index = int(m[1])
    elif m := re.match(r"L(\d+)", label):
        index = int(m[1])-1
    elif m := re.fullmatch(r"G(L?)(\d+)(L?)", ext):
        index = int(m[2])-int(bool(m[3]))
    else:
        return None
    if index < 1:
        raise ValueError("invalid inner layer")
    return "copper", 14+index


def _files(path):
    if path.is_dir():
        total = 0
        for i, f in enumerate(path.rglob("*")):
            if i >= 2048 or f.is_symlink() or not f.resolve().is_relative_to(path.resolve()):
                raise ValueError("unsafe or oversized Gerber directory")
            if f.is_file():
                size = f.stat().st_size
                total += size
                if total > 64*1024**2 or size > 24*1024**2:
                    raise ValueError("oversized Gerber directory")
                yield f.relative_to(path).as_posix(), f.read_bytes
    else:
        try:
            with ZipFile(path) as book:
                try:
                    _validate(book)
                except ValueError as exc:
                    raise ValueError(str(exc).replace("XLSX", "Gerber")) from exc
                for f in book.infolist():
                    if not f.is_dir() and f.file_size > 1024**2 and f.compress_size > 0 and f.file_size/f.compress_size > 200:
                        raise ValueError("Gerber ZIP 压缩比异常")
                remaining = [64*1024**2]

                def read_member(info):
                    limit = min(24*1024**2, remaining[0])
                    with book.open(info) as stream:
                        data = stream.read(limit+1)
                    if len(data) > limit:
                        raise ValueError("Gerber 文件实际解压体积超限")
                    if len(data) > 1024**2 and info.compress_size > 0 and len(data)/info.compress_size > 200:
                        raise ValueError("Gerber ZIP 压缩比异常")
                    remaining[0] -= len(data)
                    return data

                for f in book.infolist():
                    if not f.is_dir():
                        yield f.filename, lambda f=f: read_member(f)
        except (BadZipFile, EOFError, zlib.error, RuntimeError) as exc:
            raise ValueError("invalid Gerber ZIP") from exc


def load_package(path, stack=()):
    result = Package()
    for name, read in _files(Path(path)):
        ext = Path(name).suffix.upper()
        if not re.fullmatch(r"\.(?:DRL|XLN|G(?:TL|BL|TP|BP|TO|BO|KO|M1|L\d+|\d+L?|BR|ER))", ext):
            continue
        try:
            text = read().decode("utf-8-sig")
            if ext in (".DRL", ".XLN"):
                result.holes.extend(parse_drill(text, name))
                result.drills = True
            elif info := layer(name, text[:2048]):
                group, key = info
                if group == "copper" and key >= 15 and key-15 < len(stack):
                    key = stack[key-15]
                table = getattr(result, group)
                if key in table:
                    raise ValueError("duplicate manufacturing layer")
                parsed = parse_gerber(text)
                if group == "copper" and not parsed:
                    raise ValueError("铜层缺少有效几何图元")
                table[key] = parsed
        except (ValueError, KeyError, IndexError, ArithmeticError, SyntaxError, RecursionError,
                TypeError, BadZipFile, zlib.error, EOFError, RuntimeError) as exc:
            raise ValueError(f"{name}: {exc}") from exc
    if not any(vars(result).values()):
        raise ValueError("no manufacturing layers")
    result.holes = deduplicate(result.holes)
    return result


def expression(s, variables):
    operations = {ast.Add: operator.add, ast.Sub: operator.sub,
                  ast.Mult: operator.mul, ast.Div: operator.truediv}

    def value(node):
        if isinstance(node, ast.Constant) and type(node.value) in (float, int):
            return float(node.value)
        if isinstance(node, ast.Name) and re.fullmatch(r"v\d+", node.id):
            return variables.get(node.id, 0.)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            return value(node.operand) * (-1 if isinstance(node.op, ast.USub) else 1)
        if isinstance(node, ast.BinOp) and type(node.op) in operations:
            return operations[type(node.op)](value(node.left), value(node.right))
        raise ValueError("invalid aperture expression")

    if len(s) > 512:
        raise ValueError("aperture expression too long")
    return value(ast.parse(s.replace("$", "v").replace("x", "*").replace("X", "*"), mode="eval").body)


def macro(rows, params, unit):
    variables = {f"v{i}": x for i, x in enumerate(params, 1)}
    for row in rows:
        if row.startswith("0"):
            continue
        if row.startswith("$"):
            key, expr = row.split("=")
            variables["v"+key[1:]] = expression(expr, variables)
            continue
        code, on, *v = [expression(s, variables) for s in row.split(",")]
        angle = radians(v[-1]) if code != 1 or len(v) == 4 else 0
        if code == 1:
            w, x, y = v[:3]
            yield bool(on), "C", [rotate((x*unit, y*unit), angle)], w*unit/2
            continue
        if code == 4:
            n = int(v[0])+1
            if len(v) != 2*n+2:
                raise ValueError("invalid outline primitive")
            points = list(zip(v[1:-1:2], v[2:-1:2]))
        elif code == 5:
            if len(v) != 5:
                raise ValueError("invalid polygon macro primitive")
            n, cx, cy, diameter = int(v[0]), v[1], v[2], v[3]
            if not 3 <= n <= 1000 or diameter <= 0:
                raise ValueError("invalid polygon macro primitive")
            r = diameter/2
            points = [(cx+r*cos(tau*i/n), cy+r*sin(tau*i/n)) for i in range(n)]
        elif code == 21:
            w, h, x, y, _ = v
            points = [(x+i*w/2, y+j*h/2) for i, j in CORNERS]
        elif code == 20:
            w, x, y, u, z, _ = v
            t = atan2(z-y, u-x)
            dx, dy = -sin(t)*w/2, cos(t)*w/2
            points = [(x+dx, y+dy), (x-dx, y-dy), (u-dx, z-dy), (u+dx, z+dy)]
        else:
            raise ValueError("unsupported aperture macro primitive")
        yield bool(on), "polygon", [rotate((x*unit, y*unit), angle) for x, y in points], 0


CORNERS = [(-1, -1), (1, -1), (1, 1), (-1, 1)]


def aperture(name, v, unit, macros):
    count = {"C": 1, "O": 2, "R": 2, "P": 3}.get(name)
    if count and len(v) > count:
        if len(v) != count+1 or v[-1] <= 0:
            raise ValueError("invalid aperture hole")
        return aperture(name, v[:count], unit, macros)+[(False, "C", [(0, 0)], v[-1]*unit/2)]
    if name in macros:
        return list(macro(macros[name], v, unit))
    if not v or v[0] <= 0:
        raise ValueError("invalid aperture")
    w = v[0]*unit/2
    if name == "C":
        return [(True, name, [(0, 0)], w)]
    if name == "P":
        n = int(v[1])
        if not 3 <= n <= 1000:
            raise ValueError("invalid polygon sides")
        t = radians(v[2]) if len(v) > 2 else 0
        return [(True, name, [rotate((w, 0), t+tau*i/n) for i in range(n)], 0)]
    h = v[1]*unit/2
    if h <= 0:
        raise ValueError("invalid aperture height")
    if name == "R":
        return [(True, name, [(i*w, j*h) for i, j in CORNERS], 0)]
    if name == "O":
        x, y = max(w-h, 0), max(h-w, 0)
        return [(True, name, [(-x, -y), (x, y)], min(w, h))]
    raise ValueError(f"unknown aperture {name}")


def stroke(start, end, selected, dark, path, line):
    if not selected or len(selected) != 1:
        raise ValueError("stroke requires a simple aperture")
    _, kind, points, radius = selected[0]
    if kind == "C":
        return Shape(start, end, radius, dark=dark, path=path, line=line, kind="draw")
    if kind not in ("R", "O", "P"):
        raise ValueError("unsupported stroke aperture")
    # A translated convex aperture sweeps the hull of its two end positions.
    if kind == "O":
        points = Shape(*points, r=radius).outline()[0]
    cloud = sorted({(x+u, y+v) for x, y in (start, end) for u, v in points})

    def chain(seq):
        result = []
        for p in seq:
            while len(result) >= 2:
                a, b = result[-2:]
                if (b[0]-a[0])*(p[1]-a[1]) > (b[1]-a[1])*(p[0]-a[0]):
                    break
                result.pop()
            result.append(p)
        return result[:-1]

    ring = chain(cloud)+chain(reversed(cloud))
    return Shape(rings=[ring], dark=dark, path=path, line=line, kind="draw")


def _arc(a, b, i, j, ccw, multi):
    candidates = []
    for sx, sy in ([(1, 1)] if multi else CORNERS):
        c = a[0]+sx*i, a[1]+sy*j
        diff = abs(dist(a, c)-dist(b, c))
        if not multi:
            start, end = (atan2(y-c[1], x-c[0]) for x, y in (a, b))
            if ((end-start)*(1 if ccw else -1)) % tau > pi/2+.001:
                continue
        candidates.append((diff, c))
    if not candidates or min(candidates)[0] > .05:
        raise ValueError("invalid arc centre")
    return arc(a, b, min(candidates)[1], ccw)


_COMMAND = re.compile(r"(?:G0?([123]))?(?:X([+-]?[\d.]+))?(?:Y([+-]?[\d.]+))?"
                      r"(?:I([+-]?[\d.]+))?(?:J([+-]?[\d.]+))?(?:D0?([123]))?")


def commands(text):
    for m in re.finditer(r"%[^%]*%|[^%*]+\*|[^%*]+|[%*]", text):
        token = m[0].strip()
        if not token:
            continue
        if token.startswith("%") and token.endswith("*%"):
            body = "".join(token[1:-2].split())
            if body.startswith("AM"):
                yield body, m.start()
            else:
                for part in body.split("*"):
                    yield part, m.start()
        elif token.endswith("*"):
            yield token[:-1], m.start()
        else:
            raise ValueError("unterminated Gerber command")


def parse_gerber(text):
    try:
        return _parse(text)
    except (KeyError, IndexError, ArithmeticError, SyntaxError, RecursionError, TypeError) as exc:
        raise ValueError(f"invalid Gerber data: {exc}") from exc


def _parse(text):
    lines = [m.start() for m in re.finditer("\n", text)]
    unit = fmt = selected = op = region = None
    macros, tools, shapes = {}, {}, []
    point = (0., 0.)
    dark = multi = True
    mode, path = 1, 0

    def coord(s, axis):
        if "." in s:
            return float(s)*unit
        whole, fraction = fmt[axis]
        if trailing:
            digits = s.lstrip("+-").ljust(whole+fraction, "0")
            s = ("-" if s.startswith("-") else "")+digits
        return int(s)*unit / 10**fraction

    for s, offset in commands(text):
        if s.startswith(("G04", "G4 ", "TF.", "TO.", "TA.", "TD")) or s == "IPPOS":
            continue
        if s == "M02":
            if region is not None or not unit or not fmt:
                raise ValueError("incomplete Gerber header or region")
            return shapes
        if s in ("MOMM", "MOIN", "G70", "G71"):
            unit = 1 if s in ("MOMM", "G71") else 25.4
            continue
        if s.startswith("FS"):
            m = re.fullmatch(r"FS([LT])([AI])X(\d)(\d)Y(\d)(\d)", s)
            if not m:
                raise ValueError("invalid coordinate format")
            trailing, incremental = m[1] == "T", m[2] == "I"
            fmt = ((int(m[3]), int(m[4])), (int(m[5]), int(m[6])))
            continue
        if s.startswith("AM"):
            name, *rows = s[2:].split("*")
            macros[name] = rows
            continue
        if s.startswith("ADD"):
            m = re.fullmatch(r"ADD(\d+)([a-zA-Z_.$][\w.$]*)(?:,(.+))?", s)
            if not m or not unit:
                raise ValueError("invalid aperture definition")
            params = [float(v) for v in m[3].split("X")] if m[3] else []
            tools[int(m[1])] = aperture(m[2], params, unit, macros)
            continue
        if s in ("LPD", "LPC"):
            dark = s == "LPD"
            continue
        if s in ("G74", "G75"):
            multi = s == "G75"
            continue
        if s == "G36" and region is None:
            region, first = [], bisect_right(lines, offset)+1
            continue
        if s == "G37" and region:
            shapes.append(Shape(rings=region, kind="region", dark=dark, line=first))
            region = None
            continue
        if s.startswith(("D", "G54D")) and (m := re.fullmatch(r"(?:G54)?D(\d+)", s)) and int(m[1]) >= 10:
            selected = tools[int(m[1])]
            continue
        m = _COMMAND.fullmatch(s)
        if not m or not unit or not fmt:
            raise ValueError(f"unsupported Gerber command {s[:40]}")
        g, x, y, i, j, d = m.groups()
        if g:
            mode = int(g)
        if d:
            op = int(d)
        if not (x or y or i or j or d):
            continue
        target = ((coord(x, 0)+(point[0] if incremental else 0)) if x else point[0],
                  (coord(y, 1)+(point[1] if incremental else 0)) if y else point[1])
        if any(abs(t) > 100000 for t in target):
            raise ValueError("coordinate out of range")
        if op == 2:
            path += 1
            if region is not None:
                region.append([target])
        elif op == 1:
            chain = [target] if mode == 1 else _arc(point, target, coord(i or "0", 0),
                                                   coord(j or "0", 1), mode == 3, multi)
            if region is not None:
                if not region:
                    region.append([point])
                region[-1].extend(chain)
            else:
                line = bisect_right(lines, offset)+1
                for end in chain:
                    shapes.append(stroke(point, end, selected, dark, path, line))
                    point = end
        elif op == 3 and selected and region is None:
            local = []
            for on, kind, pts, r in selected:
                points = [(target[0]+u, target[1]+v) for u, v in pts]
                shape = Shape(*points, r=r) if r else Shape(rings=[points])
                shape.kind, shape.line, shape.dark = "flash", bisect_right(lines, offset)+1, on
                local.append(shape)
            if any(not a.dark for a in local):
                from .polarity import compose
                local = compose(local)
            for shape in local:
                shape.dark = dark
            shapes.extend(local)
        else:
            raise ValueError("invalid drawing operation")
        point = target
    raise ValueError("missing M02")
