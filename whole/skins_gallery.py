"""Skins gallery: every Whole component in every skin, one page (v0.7).

Generates a standalone HTML page (no external assets, zero deps)
showing all components rendered in each built-in skin. Each skin gets
an isolated ``<iframe srcdoc>`` document carrying that skin's exact
tree-shaken-to-everything CSS/JS bundle (the same marker-delimited
chunks a product build emits) plus live sample markup for every
component, so dropdowns, pickers, menus, tooltips, toasts and the
modal actually work in the gallery, in that skin, with the portal
flip/shift behaviour included.

CLI wiring (coordinator): add a ``skins-gallery`` command that calls
``write_gallery(args.out)`` or ``main(argv)``::

    whole skins-gallery --out skins.html
    python3 -m whole.skins_gallery --out skins.html [--skin warm]

``gallery_html()`` returns the page as a string for embedding/tests;
``write_gallery(path)`` writes it and returns a small report dict.
"""
import argparse
import html
import os

from . import components as comp


def _esc(value):
    return html.escape(str(value), quote=True)


def _samples(skin):
    """Live sample markup for every component, ids prefixed by skin."""
    p = skin
    fm = comp.field_markup
    parts = [
        "<h2>Select</h2>",
        fm(p, "fruit", "Fruit", kind="enum",
           options=[("", "Choose fruit…"), ("apple", "Apple"),
                    ("banana", "Banana"), ("mango", "Mango")],
           hidden_attrs='data-input="fruit"'),
        "<h2>Date and time</h2>",
        fm(p, "day", "Day", kind="date",
           hidden_attrs='data-input="day"'),
        fm(p, "slot", "Slot (15-minute steps)", kind="time",
           hidden_attrs='data-input="slot"', time_step=15),
        fm(p, "range", "Range", kind="timerange",
           hidden_attrs='data-input="range"'),
        "<h2>Input, toggle, slider</h2>",
        fm(p, "name", "Name", kind="input",
           hidden_attrs='data-input="name"'),
        fm(p, "confirmed", "Confirmed", kind="boolean",
           hidden_attrs='data-input="confirmed"'),
        fm(p, "discount_percent", "Discount percent", kind="slider",
           hidden_attrs='data-input="discount_percent"'),
        "<h2>Menu, tabs, tooltip</h2>",
        comp.menu_markup([("#data", "Data"), ("#audit", "Audit"),
                          ("#rules", "Rules")]),
        comp.tabs_markup([(f"{p}-panel-data", "Data"),
                          (f"{p}-panel-audit", "Audit")]),
        f'<section id="{p}-panel-data" role="tabpanel" '
        f'aria-labelledby="tab-{p}-panel-data">Data panel.</section>',
        f'<section id="{p}-panel-audit" role="tabpanel" '
        f'aria-labelledby="tab-{p}-panel-audit" hidden>'
        "Audit panel.</section>",
        '<p><button type="button" data-w-component="tooltip" '
        'data-w-tooltip="Whole tooltip: flips at viewport edges">'
        "Hover or focus for a tooltip</button></p>",
        "<h2>Modal and toast</h2>",
        '<p><button type="button" data-w-component="modal" '
        "onclick=\"WholeUI.confirmDialog({title:'Delete this "
        "booking?',body:'It will be removed.',confirmLabel:'Delete',"
        "cancelLabel:'Keep it'})\">Open the Whole modal</button> "
        '<button type="button" data-w-component="toast" '
        "onclick=\"WholeUI.toast('Booking saved.')\">"
        "Show a toast</button></p>",
        "<h2>Table</h2>",
        '<div class="w-table-wrap" data-w-component="table">'
        '<table class="w-table"><thead><tr><th>Customer</th>'
        "<th>Day</th><th>Status</th></tr></thead><tbody>"
        "<tr><td>Ada</td><td>2027-01-04</td><td>confirmed</td></tr>"
        "<tr><td>Bola</td><td>2027-01-05</td><td>requested</td></tr>"
        "</tbody></table></div>",
        "<h2>States, focus, scrollbar</h2>",
        '<div data-w-component="states">'
        '<p class="w-state w-empty">Empty: no bookings yet. '
        "Add one above.</p>"
        '<p class="msg error w-state">Error: that slot is taken; '
        "offer the nearest free slot.</p>"
        '<p class="w-state w-loading"><span class="w-spinner">'
        "</span>Loading bookings…</p></div>",
        '<p data-w-component="focus">'
        '<a class="w-skip" href="#main">Skip to content</a>'
        '<button type="button">Tab to me: Whole focus ring</button>'
        "</p>",
        '<div data-w-component="scrollbar" class="scroll" '
        'style="max-height:96px;overflow:auto" tabindex="0" '
        'aria-label="Scrollable sample">'
        + "".join(f"<p>Scrollable line {i}.</p>" for i in range(1, 9))
        + "</div>",
    ]
    return "\n".join(parts)


def _skin_document(skin):
    """One isolated gallery document for a skin (iframe srcdoc)."""
    spec = comp.SKINS[skin]
    tokens = spec["tokens"]
    on_accent = tokens["ink"] \
        if comp.contrast(tokens["ink"], tokens["accent"]) >= \
        comp.contrast("#FFFFFF", tokens["accent"]) else "#FFFFFF"
    plan = {"skin": skin, "used": set(comp.COMPONENTS),
            "native_override": True, "declared": [],
            "time_step": comp.DEFAULT_TIME_STEP}
    return (
        "<!DOCTYPE html>\n"
        f'<html lang="en" data-skin="{skin}"><head>'
        '<meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, '
        'initial-scale=1">'
        f"<title>Whole skin: {spec['label']}</title><style>\n"
        f":root{{--bg:{tokens['background']};--ink:{tokens['ink']};"
        f"--accent:{tokens['accent']};--on-accent:{on_accent}}}\n"
        "*{box-sizing:border-box}\n"
        f"body{{margin:0;padding:24px;font-family:{tokens['font']};"
        "background:var(--bg);color:var(--ink)}\n"
        "main{max-width:720px;margin:auto}\n"
        + comp.css(plan)
        + "\n</style></head><body><main id=\"main\">\n"
        f"<h1>{spec['label']}</h1>\n"
        f"<p>{html.escape(spec['shape'])}. "
        f"{html.escape(spec['type'])}. "
        f"{html.escape(spec['density'])}. "
        f"{html.escape(spec['motion'])}.</p>\n"
        + _samples(skin)
        + "\n</main><script>\n"
        + comp.js(plan)
        + "\n</script></body></html>\n")


def gallery_html(skins=None, title="Whole skins gallery"):
    """Standalone gallery page: every component in every skin.

    ``skins`` optionally restricts/orders the skins shown (canonical
    names or aliases); default is every built-in skin. No external
    assets are referenced: CSS/JS are inlined per skin document.
    """
    if skins:
        chosen = [comp.normalize_skin(s) for s in skins]
        unknown = [s for s, c in zip(skins, chosen) if c is None]
        if unknown:
            raise ValueError(
                f"unknown skin(s) {unknown}; built-in skins: "
                + ", ".join(sorted(comp.SKINS)))
    else:
        chosen = list(comp.SKINS)
    sections = []
    for skin in chosen:
        spec = comp.SKINS[skin]
        tokens = spec["tokens"]
        bundle = comp.bundle_bytes(skin=skin, used=comp.COMPONENTS)
        ratio = comp.contrast(tokens["ink"], tokens["background"])
        accent_ratio = comp.contrast(tokens["accent"],
                                     tokens["background"])
        sections.append(
            f'<section data-skin="{skin}">'
            f"<h2>{spec['label']} "
            f"<code>skin: {skin}</code></h2>"
            f"<p>{html.escape(spec['shape'])}; "
            f"{html.escape(spec['type'])}; "
            f"{html.escape(spec['density'])}; "
            f"{html.escape(spec['motion'])}. "
            f"Ink/background contrast {ratio:.2f}:1, "
            f"accent/background {accent_ratio:.2f}:1. "
            f"Full component bundle {bundle['total']} bytes "
            f"(skin {bundle['skin_bytes']}, core "
            f"{bundle['core_bytes']}).</p>"
            f'<iframe title="Whole {spec["label"]} skin: every '
            f'component" data-skin-frame="{skin}" loading="lazy" '
            f'style="width:100%;height:1400px;border:2px solid #111" '
            f'srcdoc="{_esc(_skin_document(skin))}"></iframe>'
            "</section>")
    return (
        "<!DOCTYPE html>\n<html lang=\"en\"><head>"
        '<meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, '
        'initial-scale=1">'
        f"<title>{html.escape(title)}</title><style>"
        "body{margin:0;padding:24px;font-family:Georgia,serif;"
        "background:#FBF6E9;color:#1C1917}"
        "main{max-width:960px;margin:auto}"
        "section{margin:0 0 48px}code{font-family:monospace}"
        "</style></head><body><main>"
        f"<h1>{html.escape(title)}</h1>"
        "<p>Every Whole component, rendered by Whole itself in each "
        "built-in skin. Open the dropdowns, pickers and menu; panels "
        "render in a portal layer and flip at viewport edges. "
        "No browser-native select, date/time input or dialog is "
        "used anywhere on this page.</p>"
        + "\n".join(sections)
        + _variant_sections()
        + "</main></body></html>\n")


def _variant_sections():
    try:
        from .visual_variants import gallery_variant_sections
        return ("<section><h2>Dark, density, RTL, motion, print</h2>"
                + gallery_variant_sections() + "</section>")
    except Exception:
        return ""


def write_gallery(path, skins=None):
    """Write the gallery to ``path``; return {path, bytes, skins,
    components}. This is the function a CLI command should call."""
    page = gallery_html(skins=skins)
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(page)
    return {
        "path": path,
        "bytes": len(page.encode()),
        "skins": [comp.normalize_skin(s) for s in skins]
                 if skins else list(comp.SKINS),
        "components": list(comp.COMPONENTS),
    }


def main(argv=None):
    """CLI entry: python3 -m whole.skins_gallery --out skins.html"""
    parser = argparse.ArgumentParser(
        prog="whole skins-gallery",
        description="Generate the Whole skins gallery page.")
    parser.add_argument("--out", default="skins-gallery.html",
                        help="output HTML path")
    parser.add_argument("--skin", action="append", dest="skins",
                        help="restrict to a skin (repeatable)")
    args = parser.parse_args(argv)
    report = write_gallery(args.out, skins=args.skins)
    print(f"wrote {report['path']} ({report['bytes']} bytes, "
          f"skins: {', '.join(report['skins'])})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
