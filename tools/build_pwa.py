#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build the public PWA from Vite's frontend/dist output.

The source tree is never modified.  A complete staging tree is validated and
scanned before it replaces pwa/, so a failed build cannot publish a partial or
credential-bearing shell.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
from html.parser import HTMLParser
import json
import os
from pathlib import Path, PurePosixPath
import posixpath
import re
import shutil
import tempfile
from urllib.parse import unquote, urlsplit
import xml.etree.ElementTree as ET

from PIL import Image, ImageDraw


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SOURCE = ROOT / "frontend" / "dist"
DEFAULT_PUBLIC = ROOT / "frontend" / "public"
DEFAULT_OUTPUT = ROOT / "pwa"
CACHE_PREFIX = "pulse-atlas-shell-"
# 数据缓存名与版本归前端管（frontend/src/api/mirror.ts 的 MIRROR_DATA_CACHE），
# 构建侧不写第二份，免得两边版本号各自漂移。
ICON_FILES = (
    "icon-192.png",
    "icon-512.png",
    "icon-maskable-192.png",
    "icon-maskable-512.png",
    "apple-touch-icon.png",
)
TEXT_SUFFIXES = {
    ".cjs", ".css", ".csv", ".htm", ".html", ".ini", ".js", ".json",
    ".map", ".md", ".mjs", ".svg", ".text", ".toml", ".txt", ".webmanifest",
    ".xml", ".yaml", ".yml",
}
FORBIDDEN_PUBLIC_NAMES = {".env", "credentials.json", "id_rsa", "id_ed25519"}


class PwaBuildError(RuntimeError):
    """A validation failure whose message is safe to show in build logs."""


@dataclass(frozen=True)
class BuildResult:
    output: Path
    cache_name: str
    file_count: int
    asset_count: int


# Match credential values, not ordinary source-code identifiers such as
# ``auth.token`` or the empty defaults used by the settings form.
SECRET_RULES = (
    ("github-token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b")),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b")),
    ("private-key", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |ENCRYPTED )?PRIVATE KEY-----")),
    ("cloud-key", re.compile(r"\b(?:AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{35})\b")),
    ("api-token", re.compile(r"\b(?:sk-(?:proj-)?[A-Za-z0-9_-]{20,}|xox[baprs]-[A-Za-z0-9-]{16,}|glpat-[A-Za-z0-9_-]{16,})\b")),
    ("bearer-value", re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{20,}", re.IGNORECASE)),
    ("url-userinfo", re.compile(r"https?://[^\s/:@]+:[^\s/@]+@", re.IGNORECASE)),
    ("cookie-value", re.compile(
        r"\b(?:dbcl2|sessionid|session|sid|xhs_sid|xhs_id_token|a1)\s*=\s*[\"']?[A-Za-z0-9._~+/=-]{8,}",
        re.IGNORECASE,
    )),
    ("credential-field", re.compile(
        r"\b(?:(?:[A-Za-z0-9]+[_-])?(?:token|api[_-]?key|apikey|password|passwd|secret|cookie)|"
        r"giteeToken|githubToken|access[_-]?token|refresh[_-]?token|auth[_-]?token|id[_-]?token|"
        r"client[_-]?secret|authorization|webhook(?:[_-]?url)?)\b[\"']?\s*[:=]\s*(?:"
        r"([\"'])(?!\s*\1)([^\"'\r\n]{8,})\1|[A-Za-z0-9_./+=-]{24,})",
        re.IGNORECASE,
    )),
)


def _fail(message: str) -> None:
    raise PwaBuildError(message)


def _relative(path: Path, root: Path) -> str:
    return path.relative_to(root).as_posix()


def _reject_symlinks(root: Path) -> None:
    for current, directories, files in os.walk(root, followlinks=False):
        for name in [*directories, *files]:
            if (Path(current) / name).is_symlink():
                _fail(f"symlinks are not allowed in public build trees: {_relative(Path(current) / name, root)}")


def _copy_dist(source: Path, stage: Path) -> None:
    _reject_symlinks(source)
    shutil.copytree(source, stage, symlinks=False)


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise PwaBuildError(f"invalid or unreadable JSON: {path.name}") from exc


def _local_reference(reference: str, base_file: Path, root: Path, *, external_ok: bool = True):
    """Resolve a relative URL and return (file, normalized ./path), or None."""
    if not isinstance(reference, str) or not reference.strip():
        _fail("empty local asset reference")
    reference = reference.strip()
    if reference.startswith("#"):
        return None
    if "\\" in reference or "\x00" in reference:
        _fail("unsafe local asset reference")
    parsed = urlsplit(reference)
    if parsed.scheme or parsed.netloc:
        if external_ok and parsed.scheme.lower() in {"http", "https", "data", "blob", "mailto", "tel"}:
            return None
        _fail("manifest and icon references must be local relative files")
    if parsed.path.startswith("/"):
        _fail("absolute asset references are incompatible with the Vite './' base")
    try:
        decoded = unquote(parsed.path, errors="strict")
    except UnicodeError as exc:
        raise PwaBuildError("invalid percent-encoding in asset reference") from exc
    if not decoded:
        return None
    normalized = posixpath.normpath(decoded)
    if normalized == ".." or normalized.startswith("../"):
        _fail("asset reference escapes the public output directory")
    parts = PurePosixPath(normalized).parts
    target = base_file.parent.joinpath(*parts)
    try:
        target.resolve().relative_to(root.resolve())
    except ValueError as exc:
        raise PwaBuildError("asset reference escapes the public output directory") from exc
    if target.is_dir():
        target = target / "index.html"
    if not target.is_file():
        _fail(f"missing referenced public file: {_relative(target, root)}")
    return target, "./" + _relative(target, root)


class _HtmlReferences(HTMLParser):
    RESOURCE_ATTRIBUTES = {
        "script": ("src",),
        "img": ("src", "srcset"),
        "source": ("src", "srcset"),
        "audio": ("src",),
        "video": ("src", "poster"),
        "iframe": ("src",),
        "embed": ("src",),
        "object": ("data",),
        "link": ("href",),
        "use": ("href",),
    }

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.references: list[tuple[str, str]] = []
        self.manifest_links: list[str] = []
        self.icon_links: list[str] = []
        self.apple_links: list[str] = []
        self.module_scripts: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        values = dict(attrs)
        for attribute in self.RESOURCE_ATTRIBUTES.get(tag, ()):
            reference = values.get(attribute)
            if not reference:
                continue
            candidates = reference.split(",") if attribute == "srcset" else [reference]
            for candidate in candidates:
                candidate = candidate.strip().split()[0] if candidate.strip() else ""
                if candidate:
                    self.references.append((f"{tag}[{attribute}]", candidate))
        if tag == "link":
            rel = set((values.get("rel") or "").lower().split())
            href = values.get("href")
            if href and "manifest" in rel:
                self.manifest_links.append(href)
            if href and "icon" in rel:
                self.icon_links.append(href)
            if href and "apple-touch-icon" in rel:
                self.apple_links.append(href)
        if tag == "script" and values.get("src"):
            script_type = (values.get("type") or "").lower()
            if script_type == "module":
                self.module_scripts.append(values["src"])

    handle_startendtag = handle_starttag


def _validate_manifest(stage: Path) -> tuple[dict, set[str]]:
    manifest_path = stage / "manifest.webmanifest"
    manifest = _read_json(manifest_path)
    if not isinstance(manifest, dict):
        _fail("manifest must be a JSON object")
    for key in ("name", "short_name", "start_url", "scope", "display", "icons"):
        if key not in manifest:
            _fail(f"manifest is missing required field: {key}")
    for key in ("start_url", "scope"):
        resolved = _local_reference(manifest[key], manifest_path, stage, external_ok=False)
        if resolved is None:
            _fail(f"manifest {key} must reference the app shell")
        if key == "scope" and resolved[0].resolve() != (stage / "index.html").resolve():
            _fail("manifest scope must resolve to the app shell directory")
    if "id" in manifest:
        resolved_id = _local_reference(manifest["id"], manifest_path, stage, external_ok=False)
        if not resolved_id or resolved_id[0].resolve() != (stage / "index.html").resolve():
            _fail("manifest id must resolve to the local app shell")
    icons = manifest["icons"]
    if not isinstance(icons, list) or not icons:
        _fail("manifest icons must be a non-empty array")
    icon_paths: set[str] = set()
    declared: set[tuple[str, str]] = set()
    for icon in icons:
        if not isinstance(icon, dict) or not isinstance(icon.get("src"), str):
            _fail("manifest contains an invalid icon entry")
        if icon.get("type") != "image/png":
            _fail("manifest icons must be PNG files")
        resolved = _local_reference(icon["src"], manifest_path, stage, external_ok=False)
        if resolved is None:
            _fail("manifest icon reference must name a file")
        icon_path, normalized = resolved
        icon_paths.add(normalized)
        sizes = icon.get("sizes")
        if not isinstance(sizes, str) or not re.fullmatch(r"[1-9][0-9]*x[1-9][0-9]*", sizes):
            _fail("manifest icon has an invalid sizes field")
        purposes = set(str(icon.get("purpose", "any")).split())
        if not purposes or not purposes <= {"any", "maskable"}:
            _fail("manifest icon has an invalid purpose")
        try:
            with Image.open(icon_path) as image:
                if image.format != "PNG" or image.size != tuple(map(int, sizes.split("x"))):
                    _fail(f"manifest icon dimensions do not match: {_relative(icon_path, stage)}")
                if image.mode != "RGBA" or image.getchannel("A").getextrema() != (255, 255):
                    _fail(f"icon must be opaque RGBA: {_relative(icon_path, stage)}")
        except OSError as exc:
            raise PwaBuildError(f"unreadable manifest icon: {_relative(icon_path, stage)}") from exc
        if "maskable" in purposes:
            _validate_maskable_icon(icon_path, stage)
        for purpose in purposes:
            declared.add((sizes, purpose))
    for size in ("192x192", "512x512"):
        for purpose in ("any", "maskable"):
            if (size, purpose) not in declared:
                _fail(f"manifest must declare a {size} {purpose} icon")
    return manifest, icon_paths


def _validate_maskable_icon(path: Path, stage: Path) -> None:
    try:
        with Image.open(path) as image:
            background = image.getpixel((0, 0))
            border = max(1, min(image.size) // 50)
            pixels = [
                image.getpixel((x, y))
                for y in list(range(border)) + list(range(image.height - border, image.height))
                for x in range(image.width)
            ]
            pixels += [
                image.getpixel((x, y))
                for y in range(border, image.height - border)
                for x in list(range(border)) + list(range(image.width - border, image.width))
            ]
            if any(pixel != background for pixel in pixels):
                _fail(f"maskable icon artwork is not safely padded: {_relative(path, stage)}")
    except OSError as exc:
        raise PwaBuildError(f"unreadable maskable icon: {_relative(path, stage)}") from exc


def _validate_index(stage: Path) -> tuple[_HtmlReferences, set[str]]:
    index_path = stage / "index.html"
    if not index_path.is_file():
        _fail("frontend/dist/index.html is missing; run the Vite build first")
    try:
        html = index_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise PwaBuildError("frontend/dist/index.html is not valid UTF-8") from exc
    parser = _HtmlReferences()
    parser.feed(html)
    parser.close()
    icon_paths: set[str] = set()
    for description, reference in parser.references:
        resolved = _local_reference(reference, index_path, stage)
        if resolved and description.startswith("link[") and reference in parser.icon_links + parser.apple_links:
            icon_paths.add(resolved[1])
    if not parser.manifest_links:
        _fail("built index.html must link manifest.webmanifest")
    for reference in parser.manifest_links:
        resolved = _local_reference(reference, index_path, stage, external_ok=False)
        if not resolved or resolved[1] != "./manifest.webmanifest":
            _fail("built index.html must link the local manifest.webmanifest")
    if not parser.apple_links:
        _fail("built index.html must link apple-touch-icon.png")
    for reference in parser.apple_links:
        resolved = _local_reference(reference, index_path, stage, external_ok=False)
        if not resolved or resolved[1] != "./apple-touch-icon.png":
            _fail("built index.html has an invalid apple-touch-icon reference")
    module_assets: list[str] = []
    for reference in parser.module_scripts:
        resolved = _local_reference(reference, index_path, stage, external_ok=False)
        if not resolved or not resolved[1].startswith("./assets/") or not resolved[0].suffix == ".js":
            _fail("Vite module script must be a local file under assets/")
        module_assets.append(resolved[1])
    if not module_assets:
        _fail("frontend/dist does not contain a Vite hashed module entry")
    registers_worker = False
    for asset in module_assets:
        try:
            text = (stage / asset).read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            raise PwaBuildError("built Vite module asset is not valid UTF-8") from exc
        if re.search(r"serviceWorker\s*\.\s*register\(\s*[\"']\./sw\.js[\"']\s*\)", text):
            registers_worker = True
            break
    if not registers_worker:
        _fail("built frontend does not register ./sw.js in production")
    return parser, icon_paths


def _color(value: str) -> tuple[int, int, int, int]:
    if not re.fullmatch(r"#[0-9A-Fa-f]{6}", value):
        _fail("branding SVG currently supports #rrggbb colors only")
    return tuple(int(value[index:index + 2], 16) for index in (1, 3, 5)) + (255,)


def _number(value: str | None, default: float = 0.0) -> float:
    if value is None:
        return default
    try:
        return float(value)
    except ValueError as exc:
        raise PwaBuildError("branding SVG contains an invalid number") from exc


def _render_brand_icon(svg_path: Path, size: int, *, maskable: bool = False) -> Image.Image:
    """Render the small, deliberately constrained icon.svg vocabulary with Pillow.

    Supporting only the branding primitives already in this repository avoids
    a Cairo/Pango system dependency and keeps CI output deterministic.
    """
    try:
        root = ET.parse(svg_path).getroot()
    except (OSError, ET.ParseError) as exc:
        raise PwaBuildError("frontend/public/icon.svg is missing or invalid") from exc
    if root.tag.rsplit("}", 1)[-1] != "svg":
        _fail("branding SVG root must be <svg>")
    try:
        view_box = [float(value) for value in root.attrib["viewBox"].split()]
    except (KeyError, ValueError) as exc:
        raise PwaBuildError("branding SVG must have a numeric viewBox") from exc
    if len(view_box) != 4 or view_box[2] <= 0 or view_box[3] <= 0 or view_box[2] != view_box[3]:
        _fail("branding SVG has an invalid square viewBox")
    shapes = list(root)
    background = None
    for shape in shapes:
        tag = shape.tag.rsplit("}", 1)[-1]
        if tag == "rect" and shape.attrib.get("fill"):
            background = _color(shape.attrib["fill"])
            break
    if background is None:
        _fail("branding SVG must provide an opaque background rectangle")

    supersample = 4
    target = size * supersample
    scale = supersample * (0.60 if maskable else 1.0)
    offset_x = (target - view_box[2] * scale) / 2
    offset_y = (target - view_box[3] * scale) / 2

    def point(x: float, y: float) -> tuple[float, float]:
        return (offset_x + (x - view_box[0]) * scale,
                offset_y + (y - view_box[1]) * scale)

    def box(x: float, y: float, width: float, height: float):
        left, top = point(x, y)
        right, bottom = point(x + width, y + height)
        return left, top, right, bottom

    canvas = Image.new("RGBA", (target, target), background)
    draw = ImageDraw.Draw(canvas)
    for shape in shapes:
        tag = shape.tag.rsplit("}", 1)[-1]
        if "transform" in shape.attrib:
            _fail("branding SVG transforms are not supported")
        fill = _color(shape.attrib["fill"]) if shape.attrib.get("fill") not in (None, "none") else None
        stroke = _color(shape.attrib["stroke"]) if shape.attrib.get("stroke") not in (None, "none") else None
        stroke_width = max(1, round(_number(shape.attrib.get("stroke-width"), 1) * scale))
        if tag == "rect":
            x, y = _number(shape.attrib.get("x")), _number(shape.attrib.get("y"))
            width, height = _number(shape.attrib.get("width")), _number(shape.attrib.get("height"))
            radius = _number(shape.attrib.get("rx"), _number(shape.attrib.get("ry"))) * scale
            bounds = box(x, y, width, height)
            if radius > 0:
                draw.rounded_rectangle(bounds, radius=radius, fill=fill, outline=stroke, width=stroke_width)
            else:
                draw.rectangle(bounds, fill=fill, outline=stroke, width=stroke_width)
        elif tag == "circle":
            cx, cy = _number(shape.attrib.get("cx")), _number(shape.attrib.get("cy"))
            radius = _number(shape.attrib.get("r"))
            draw.ellipse(box(cx - radius, cy - radius, radius * 2, radius * 2),
                         fill=fill, outline=stroke, width=stroke_width)
        elif tag == "path":
            data = shape.attrib.get("d", "")
            tokens = re.findall(r"[A-Za-z]|-?(?:\d+(?:\.\d*)?|\.\d+)", data)
            if "".join(tokens) != re.sub(r"[\s,]", "", data):
                _fail("branding SVG path contains unsupported syntax")
            index = 0
            while index < len(tokens):
                if index + 2 >= len(tokens) or tokens[index] != "M":
                    _fail("branding SVG paths support only absolute M/V commands")
                start = point(float(tokens[index + 1]), float(tokens[index + 2]))
                index += 3
                while index < len(tokens) and tokens[index] == "V":
                    if index + 1 >= len(tokens):
                        _fail("branding SVG path is incomplete")
                    end = (start[0], point(float(tokens[index - 2]), float(tokens[index + 1]))[1])
                    if stroke is None:
                        _fail("branding SVG paths require a stroke")
                    draw.line([start, end], fill=stroke, width=stroke_width)
                    if shape.attrib.get("stroke-linecap") == "round":
                        radius = stroke_width / 2
                        for px, py in (start, end):
                            draw.ellipse((px - radius, py - radius, px + radius, py + radius), fill=stroke)
                    start = end
                    index += 2
                if index < len(tokens) and tokens[index] != "M":
                    _fail("branding SVG paths support only absolute M/V commands")
        else:
            _fail(f"unsupported branding SVG element: {tag}")
    return canvas.resize((size, size), Image.Resampling.LANCZOS)


def _save_png(image: Image.Image, path: Path) -> None:
    image.save(path, format="PNG", optimize=False, compress_level=9)


def _generate_icons(public: Path, stage: Path) -> None:
    svg_path = public / "icon.svg"
    if not svg_path.is_file():
        _fail("frontend/public/icon.svg is required to generate PWA icons")
    outputs = {
        "icon-192.png": (192, False),
        "icon-512.png": (512, False),
        "icon-maskable-192.png": (192, True),
        "icon-maskable-512.png": (512, True),
        "apple-touch-icon.png": (180, False),
    }
    for name, (size, maskable) in outputs.items():
        _save_png(_render_brand_icon(svg_path, size, maskable=maskable), stage / name)
    shutil.copyfile(svg_path, stage / "icon.svg")
    for name, (size, _) in outputs.items():
        try:
            with Image.open(stage / name) as image:
                if image.format != "PNG" or image.size != (size, size) or image.mode != "RGBA":
                    _fail(f"generated icon failed validation: {name}")
                if image.getchannel("A").getextrema() != (255, 255):
                    _fail(f"generated icon is not opaque: {name}")
        except OSError as exc:
            raise PwaBuildError(f"generated icon is unreadable: {name}") from exc


def _precache_paths(stage: Path, manifest: dict, html: _HtmlReferences, manifest_icons: set[str]) -> list[str]:
    paths = {"./index.html", "./manifest.webmanifest", *manifest_icons}
    index_path = stage / "index.html"
    for reference in [*html.icon_links, *html.apple_links]:
        resolved = _local_reference(reference, index_path, stage, external_ok=False)
        if resolved:
            paths.add(resolved[1])
    assets = stage / "assets"
    if not assets.is_dir():
        _fail("frontend/dist/assets is missing; run the Vite build first")
    for path in sorted(assets.rglob("*")):
        if path.is_file():
            paths.add("./" + _relative(path, stage))
        elif path.is_symlink():
            _fail("asset trees cannot contain symlinks")
    return sorted(paths)


def _cache_name(stage: Path, precache: list[str]) -> str:
    digest = hashlib.sha256()
    for public_path in precache:
        digest.update(public_path.encode("utf-8"))
        digest.update(b"\0")
        digest.update((stage / public_path).read_bytes())
        digest.update(b"\0")
    return CACHE_PREFIX + digest.hexdigest()[:20]


def _render_service_worker(public: Path, stage: Path, precache: list[str], cache_name: str) -> str:
    template_path = public / "sw.template.js"
    if not template_path.is_file():
        _fail("frontend/public/sw.template.js is missing")
    try:
        template = template_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise PwaBuildError("service worker template is not valid UTF-8") from exc
    assets = [path for path in precache if path.startswith("./assets/")]
    replacements = {
        "__PWA_CACHE__": json.dumps(cache_name),
        "__PWA_PRECACHE__": json.dumps(precache, indent=2),
        "__PWA_ASSET_PATHS__": json.dumps(assets, indent=2),
    }
    for marker, value in replacements.items():
        if template.count(marker) != 1:
            _fail(f"service worker template must contain exactly one {marker}")
        template = template.replace(marker, value)
    if re.search(r"__PWA_[A-Z_]+__", template):
        _fail("service worker template contains an unresolved marker")
    (stage / "sw.js").write_text(template, encoding="utf-8", newline="\n")
    (stage / "sw.template.js").unlink(missing_ok=True)
    return template


def scan_text_assets(root: Path) -> None:
    """Fail on likely credentials, reporting only relative path/rule/line."""
    _reject_symlinks(root)
    for current, _, files in os.walk(root, followlinks=False):
        for filename in sorted(files):
            path = Path(current) / filename
            relative = _relative(path, root)
            if filename in FORBIDDEN_PUBLIC_NAMES or filename.startswith(".env"):
                _fail(f"forbidden credential-like public filename: {relative}")
            if filename.endswith((".pem", ".key", ".p12", ".pfx")):
                _fail(f"forbidden credential-like public filename: {relative}")
            data = path.read_bytes()
            known_text = path.suffix.lower() in TEXT_SUFFIXES
            if not known_text and b"\0" in data:
                continue
            try:
                text = data.decode("utf-8-sig")
            except UnicodeDecodeError as exc:
                if known_text:
                    _fail(f"generated text asset is not valid UTF-8: {relative}")
                continue
            if "\0" in text:
                continue
            for rule_name, pattern in SECRET_RULES:
                match = pattern.search(text)
                if match:
                    line = text.count("\n", 0, match.start()) + 1
                    _fail(f"credential-like content in {relative} ({rule_name}, line {line})")


def _validate_output(stage: Path, public: Path) -> tuple[str, int]:
    _reject_symlinks(stage)
    manifest, manifest_icons = _validate_manifest(stage)
    html, _ = _validate_index(stage)
    precache = _precache_paths(stage, manifest, html, manifest_icons)
    for name in ICON_FILES:
        if not (stage / name).is_file():
            _fail(f"required generated icon is missing: {name}")
    for name in ("icon-maskable-192.png", "icon-maskable-512.png"):
        _validate_maskable_icon(stage / name, stage)
    cache_name = _cache_name(stage, precache)
    sw = _render_service_worker(public, stage, precache, cache_name)
    # These structural checks make accidental template weakening a build error.
    required_worker_fragments = (
        "req.method !== 'GET'",
        "url.origin !== self.location.origin",
        "BYPASS_PATHS.test('/' + localPath.replace(/^\\/+/, ''))",
        "req.mode === 'navigate'",
        "fetch(req, { cache: 'no-store' })",
        "key.startsWith('pulse-atlas-shell-') && key !== CACHE",
        "ASSET_PATHS.has(url.pathname)",
        "caches.match(request, { ignoreSearch: true })",
        "caches.match(INDEX_URL)",
    )
    if any(fragment not in sw for fragment in required_worker_fragments):
        _fail("service worker template does not implement the required cache policy")
    scan_text_assets(stage)
    return cache_name, sum(path.is_file() for path in stage.rglob("*"))


def _install_stage(stage: Path, output: Path, previous: Path) -> None:
    """Prefer an atomic directory swap, with a Windows open-directory fallback."""
    if not output.exists():
        stage.replace(output)
        return
    try:
        output.rename(previous)
        stage.replace(output)
        return
    except OSError:
        if previous.exists() and not output.exists():
            previous.rename(output)
        # Windows keeps a directory pinned when a shell/editor has it open.
        # Swapping its children avoids touching that root directory handle.
        if os.name != "nt" or not output.exists() or previous.exists():
            raise
    previous.mkdir()
    moved_old: list[Path] = []
    installed: list[Path] = []
    try:
        for child in sorted(output.iterdir()):
            child.rename(previous / child.name)
            moved_old.append(child)
        for child in sorted(stage.iterdir()):
            child.rename(output / child.name)
            installed.append(child)
    except OSError:
        for child in reversed(installed):
            if child.exists():
                child.rename(stage / child.name)
        for child in reversed(moved_old):
            if (previous / child.name).exists():
                (previous / child.name).rename(child)
        raise


def build_pwa(source: Path = DEFAULT_SOURCE, output: Path = DEFAULT_OUTPUT,
              public: Path = DEFAULT_PUBLIC) -> BuildResult:
    """Validate Vite dist and atomically replace the public output tree."""
    source, output, public = Path(source), Path(output), Path(public)
    if output.is_symlink():
        _fail("PWA output must not be a symlink")
    if output.exists() and not output.is_dir():
        _fail("PWA output exists and is not a directory")
    if not source.is_dir():
        _fail("frontend/dist is missing; run npm run build before build:pwa")
    if not public.is_dir():
        _fail("frontend/public is missing")
    source_resolved, output_resolved = source.resolve(), output.resolve()
    for parent, child in ((output_resolved, source_resolved), (source_resolved, output_resolved)):
        try:
            child.relative_to(parent)
        except ValueError:
            continue
        _fail("Vite source and PWA output directories must not overlap")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f".{output.name}-build-", dir=output.parent) as temporary:
        temporary_path = Path(temporary)
        stage = temporary_path / "stage"
        previous = temporary_path / "previous"
        _copy_dist(source, stage)
        # Public inputs are authoritative even if dist was produced by an
        # interrupted incremental build.
        shutil.copyfile(public / "manifest.webmanifest", stage / "manifest.webmanifest")
        _generate_icons(public, stage)
        cache_name, file_count = _validate_output(stage, public)
        asset_count = sum(1 for path in (stage / "assets").rglob("*") if path.is_file())
        _install_stage(stage, output, previous)
    return BuildResult(output, cache_name, file_count, asset_count)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Build the public PWA from frontend/dist")
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--public-dir", type=Path, default=DEFAULT_PUBLIC)
    args = parser.parse_args(argv)
    try:
        result = build_pwa(args.source, args.output, args.public_dir)
    except (PwaBuildError, OSError) as exc:
        raise SystemExit(f"PWA build failed: {exc}") from exc
    print(f"generated {result.output} ({result.file_count} files, {result.asset_count} assets)")
    print(f"shell cache {result.cache_name}; credential scan passed")


if __name__ == "__main__":
    main()
