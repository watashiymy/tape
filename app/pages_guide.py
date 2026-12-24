from __future__ import annotations

import streamlit as st

import guide
import theme
import ui


def _render(page_key: str) -> None:
    page = guide.guide_page(page_key)
    ui.page_head(page.title, help_center=False)
    with st.container(horizontal=True, gap="small"):
        for p in guide.GUIDE_PAGES:
            st.page_link(ui.page_ref(p.key), label=p.title, icon=p.icon, help=p.lead,
                         disabled=(p.key == page_key))
    for sec in guide.page_sections(page_key):
        st.html(theme.section(sec.title))
        if sec.flow:
            st.html(theme.flow(sec.flow))
        if sec.emphasis:
            st.warning(sec.body)
        else:
            st.markdown(sec.body)


def page_guide() -> None:
    _render("guide")


def page_guide_metrics() -> None:
    _render("guide_metrics")


def page_guide_limits() -> None:
    _render("guide_limits")


RENDERERS = {
    "guide": page_guide,
    "guide_metrics": page_guide_metrics,
    "guide_limits": page_guide_limits,
}
