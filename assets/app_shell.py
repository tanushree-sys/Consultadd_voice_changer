"""Gradio adaptation of the Desktop sidebar, workspace and design tokens.

Reference: frontend/web/components/layout/{Sidebar,nav} and app/globals.css.
The engine's existing page builders remain mounted when navigating.
"""

import base64
from contextlib import contextmanager
from functools import partial
import html
import json
from pathlib import Path
from urllib.parse import quote

import gradio as gr


_ROOT = Path(__file__).resolve().parent / "ui"

# Consultant-facing navigation. The underlying engine remains available, but the
# product surface intentionally exposes only the two voice workflows and setup help.
SECTIONS = (
    (
        "Voice",
        (("inference", "Convert Voice"), ("realtime", "Realtime")),
    ),
    ("Help", (("instructions", "Setup Instructions"),)),
)

DESCRIPTIONS = {
    "inference": "Convert an audio recording into the selected trained voice.",
    "realtime": "Use a trained voice live with a microphone and meeting audio routing.",
    "instructions": "Follow the local setup, conversion and realtime meeting steps.",
}

# Exact SVG nodes from the app's lucide-react 1.47.0 package (ISC).
# Shared entries follow frontend/web/components/layout/nav.ts; Terminal is also
# used by TrainingConsole.tsx. See ui/LUCIDE-LICENSE.md for attribution.
_ICONS = json.loads((_ROOT / "icons.json").read_text(encoding="utf-8"))


def stylesheet():
    css = (_ROOT / "shell.css").read_text(encoding="utf-8")
    font = _ROOT / "Syne-Variable.ttf"
    if font.is_file():
        data = base64.b64encode(font.read_bytes()).decode("ascii")
        css += '\n@font-face{font-family:"Applio Syne";font-style:normal;font-weight:400 800;font-display:swap;src:url(data:font/ttf;base64,' + data + ') format("truetype");}'
    for key, svg in _ICONS.items():
        css += f'\n.applio-nav-{key}::before,.applio-link-{key}::before{{mask-image:url("data:image/svg+xml,{quote(svg)}");}}'
    return css


def create_theme():
    return gr.themes.Base(
        primary_hue="neutral",
        secondary_hue="neutral",
        neutral_hue="neutral",
        font=[gr.themes.Font(name) for name in ("Applio Syne", "Segoe UI", "sans-serif")],
        font_mono=[gr.themes.Font(name) for name in ("Consolas", "monospace")],
    )


def page_header(key, title, translate):
    gr.HTML(
        '<header class="applio-page-heading">'
        f'<div><h1>{html.escape(translate(title))}</h1>'
        f'<p>{html.escape(translate(DESCRIPTIONS[key]))}</p></div></header>',
        elem_classes="applio-page-header",
    )


def step_header(number, title, translate=lambda text: text, description=None):
    desc = (
        f'<p class="applio-card-desc">{html.escape(translate(description))}</p>'
        if description
        else ""
    )
    gr.HTML(
        '<div class="applio-card-head">'
        '<h2 class="applio-card-heading">'
        f'<span class="applio-step">{number}</span>{html.escape(translate(title))}</h2>'
        f"{desc}</div>",
        elem_classes="applio-step-header",
    )


@contextmanager
def step_card(number, title, translate=lambda text: text, description=None):
    with gr.Column(scale=0, min_width=0, elem_classes="applio-card"):
        step_header(number, title, translate, description)
        yield


def build_workspace(builders, translate=lambda text: text):
    """Build persistent Gradio workspaces with app-style sidebar navigation."""
    nav = {}
    terminal_controls = None
    entries = [item for _, items in SECTIONS for item in items]
    with gr.Row(elem_id="applio-shell", equal_height=False):
        with gr.Column(scale=0, min_width=220, elem_id="applio-sidebar"):
            gr.HTML(
                '<div class="applio-brand">'
                '<span>Consultadd Voice Changer</span></div>'
            )
            menu = gr.Button(translate("Menu"), size="sm", elem_id="applio-menu-toggle")
            menu.click(
                fn=None,
                js="""() => {
                    const sidebar = document.getElementById('applio-sidebar');
                    const open = sidebar.classList.toggle('mobile-open');
                    const button = document.getElementById('applio-menu-toggle');
                    button.setAttribute('aria-expanded', String(open));
                    button.setAttribute('aria-controls', 'applio-navigation');
                }""",
                queue=False,
            )
            with gr.Column(elem_id="applio-navigation"):
                for section, items in SECTIONS:
                    with gr.Column(scale=0, min_width=0, elem_classes="applio-nav-group"):
                        if section:
                            gr.HTML(
                                f'<h2>{html.escape(translate(section))}</h2>',
                                elem_classes="applio-nav-heading",
                            )
                        for key, label in items:
                            nav[key] = gr.Button(
                                translate(label),
                                variant="primary" if key == "inference" else "secondary",
                                elem_classes=["applio-nav-item", f"applio-nav-{key}"],
                            )

        with gr.Column(elem_id="applio-content", min_width=0):
            with gr.Tabs(selected="inference", elem_id="applio-pages") as pages:
                for key, title in entries:
                    with gr.Tab(title, id=key, elem_id=f"applio-page-{key}", elem_classes="applio-page"):
                        page_header(key, title, translate)
                        controls = builders[key]()
                        if key == "terminal":
                            terminal_controls = controls

    terminal_timer, terminal_live = terminal_controls or (None, None)

    def navigate(key, live_updates=True):
        updates = [gr.Tabs(selected=key)] + [
            gr.Button(variant="primary" if item == key else "secondary") for item in nav
        ]
        if terminal_timer is not None:
            updates.append(gr.Timer(active=key == "terminal" and live_updates))
        return updates

    def bind_navigation(button, key):
        event = button.click(
            partial(navigate, key),
            inputs=[terminal_live] if terminal_live is not None else None,
            outputs=[pages, *nav.values(), *([terminal_timer] if terminal_timer is not None else [])],
            queue=False, show_progress="hidden",
        )
        event.then(
            fn=None,
            js="""() => requestAnimationFrame(() => requestAnimationFrame(() => {
                window.dispatchEvent(new Event('resize'));
                const page = [...document.querySelectorAll('#applio-pages > [role="tabpanel"]')]
                    .find(node => node.getBoundingClientRect().width > 0);
                const heading = page?.querySelector('h1');
                if (heading) { heading.tabIndex = -1; heading.focus({preventScroll: true}); }
                document.getElementById('applio-sidebar')?.classList.remove('mobile-open');
                document.getElementById('applio-menu-toggle')?.setAttribute('aria-expanded', 'false');
                document.querySelectorAll('#applio-navigation button').forEach(button => {
                    if (button.classList.contains('primary')) button.setAttribute('aria-current', 'page');
                    else button.removeAttribute('aria-current');
                });
                window.scrollTo({top: 0, behavior: 'instant'});
            }))""",
            queue=False,
        )

    for key, button in nav.items():
        bind_navigation(button, key)
    return pages
