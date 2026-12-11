#!/usr/bin/env python3
"""Render the WakeMe SVG artwork as 2x PNGs and verify typography and QtSvg cleanliness."""

import os
import sys
from pathlib import Path
from xml.etree import ElementTree

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QRectF, QtMsgType, qInstallMessageHandler
from PySide6.QtGui import QFont, QFontDatabase, QFontMetricsF, QGuiApplication, QImage, QPainter
from PySide6.QtSvg import QSvgRenderer


ASSETS = Path(__file__).resolve().parent
CANVASES = {
    "banner": (1280, 420),
    "banner_cn": (1280, 420),
    "architecture": (1280, 640),
    "architecture_cn": (1280, 640),
    "comparison": (1280, 500),
    "comparison_cn": (1280, 500),
}
SVG_NS = "{http://www.w3.org/2000/svg}"


def _walk_text_nodes(node, inherited):
    style = dict(inherited)
    for key in ("font-family", "font-size", "font-weight"):
        if key in node.attrib:
            style[key] = node.attrib[key]
    if node.tag == SVG_NS + "text":
        yield node, style
    for child in node:
        yield from _walk_text_nodes(child, style)


def validate_svg(source, width, height):
    root = ElementTree.fromstring(source.read_bytes())
    if root.tag != SVG_NS + "svg" or root.get("viewBox") != f"0 0 {width} {height}":
        raise ValueError(f"{source.name}: invalid SVG canvas")

    available_fonts = set(QFontDatabase.families())
    for node, style in _walk_text_nodes(root, {}):
        limits = node.get("data-max-width")
        if limits is None:
            continue
        raw_family = style.get("font-family", "DejaVu Sans")
        family = raw_family.split(",", 1)[0].strip().strip("'\"")
        if family not in available_fonts:
            raise ValueError(f"Required font is missing: {family}")
        size_val = float(style.get("font-size", "14").rstrip("px"))
        font = QFont(family)
        font.setPixelSize(round(size_val * 2))
        weight = str(style.get("font-weight", "")).lower()
        font.setBold(weight in ("bold", "600", "700", "800", "900"))
        metrics = QFontMetricsF(font)
        content = "".join(node.itertext())
        bounds = metrics.boundingRect(content)
        text_width = max(bounds.right(), metrics.horizontalAdvance(content)) - min(0, bounds.left())
        if text_width > float(limits) * 2:
            raise ValueError(
                f"{source.name}: {content!r} measures {text_width / 2:.1f}px "
                f"with {limits}px available"
            )


def render(source, width, height):
    validate_svg(source, width, height)
    renderer = QSvgRenderer(str(source))
    size = renderer.defaultSize()
    if not renderer.isValid() or (size.width(), size.height()) != (width, height):
        raise ValueError(f"{source.name}: QtSvg could not load the expected {width}x{height} canvas")

    image = QImage(width * 2, height * 2, QImage.Format.Format_RGBA8888)
    image.fill(0)
    painter = QPainter(image)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        renderer.render(painter, QRectF(0, 0, image.width(), image.height()))
    finally:
        painter.end()
    return image


def verify_png(path, expected_size):
    image = QImage(str(path)).convertToFormat(QImage.Format.Format_RGBA8888)
    if image.isNull() or (image.width(), image.height()) != expected_size:
        raise ValueError(f"{path.name}: expected a {expected_size[0]}x{expected_size[1]} PNG")

    pixels = bytes(image.constBits())
    opaque_pixels = pixels[3::4].count(255)
    unique_colors = len({pixels[index:index + 4] for index in range(0, len(pixels), 4)})
    total_pixels = image.width() * image.height()
    if opaque_pixels < total_pixels * 0.95 or unique_colors < 256:
        raise ValueError(f"{path.name}: unexpected opacity or color variation")
    print(
        f"{path.name}  {image.width()}x{image.height()}  "
        f"{opaque_pixels:,} opaque pixels  {unique_colors:,} distinct colors"
    )


def main():
    warnings = []

    def collect_warning(message_type, context, message):
        if message_type in (
            QtMsgType.QtWarningMsg,
            QtMsgType.QtCriticalMsg,
            QtMsgType.QtFatalMsg,
        ):
            warnings.append(message)

    previous_handler = qInstallMessageHandler(collect_warning)
    try:
        app = QGuiApplication(sys.argv)
        images = {
            name: render(ASSETS / f"{name}.svg", *size)
            for name, size in CANVASES.items()
        }
        if warnings:
            raise RuntimeError("QtSvg reported warnings:\n" + "\n".join(warnings))

        for name, image in images.items():
            destination = ASSETS / f"{name}.png"
            if not image.save(str(destination), "PNG"):
                raise OSError(f"Unable to save {destination}")
            verify_png(destination, image.size().toTuple())
        if warnings:
            raise RuntimeError("Qt reported warnings:\n" + "\n".join(warnings))

        print(f"All {len(CANVASES)} SVGs parsed and rendered with zero Qt warnings.")
        return 0
    finally:
        qInstallMessageHandler(previous_handler)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, RuntimeError, OSError, ElementTree.ParseError) as error:
        sys.exit(str(error))
