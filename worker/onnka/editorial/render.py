"""Deterministic visual engine: HTML/CSS templates rendered by a headless browser (Playwright) into JPEG images.

Same input, same picture. No generated imagery: typography, the Onnka shapes (the slanted bar of the logo),
real figures and charts drawn from real counts. Several compositions per rubric to avoid repetition.
Images carry no metadata (no author, no software, no location): they are re-encoded from raw pixels.
"""
from __future__ import annotations

import html
import io
import logging
import os
import tempfile
from pathlib import Path

import httpx

from ..config import settings
from .common import RUBRIC_NAMES, SLOGAN, fr_date, now, parse_day, parse_dt, pick

log = logging.getLogger("onnka.editorial.render")
HERE = Path(__file__).resolve().parent
FONTS = HERE.parents[2] / "web" / "app" / "fonts"
ASSETS = HERE / "assets"
SIZES = {"square": (1080, 1080), "portrait": (1080, 1350), "story": (1080, 1920)}

FOREST, BRAND, SUN, CREAM, INK, MINT, MUTED = "#0D4A26", "#27B60B", "#FFC83D", "#F6F4EB", "#14201A", "#E3EEDD", "#4A514D"


def _svg(name: str) -> str:
    return (ASSETS / name).read_text()


def esc(s) -> str:
    return html.escape(str(s or ""))


CSS = f"""
@font-face {{ font-family: Poppins; font-weight: 500; src: url('file://{FONTS}/poppins-latin-500-normal.woff2'); }}
@font-face {{ font-family: Poppins; font-weight: 600; src: url('file://{FONTS}/poppins-latin-600-normal.woff2'); }}
@font-face {{ font-family: Poppins; font-weight: 800; src: url('file://{FONTS}/poppins-latin-800-normal.woff2'); }}
@font-face {{ font-family: Inter; font-weight: 400; src: url('file://{FONTS}/inter-latin-400-normal.woff2'); }}
@font-face {{ font-family: Inter; font-weight: 600; src: url('file://{FONTS}/inter-latin-600-normal.woff2'); }}
* {{ box-sizing: border-box; margin: 0; padding: 0; }}
html, body {{ background: transparent; }}
.frame {{ position: relative; overflow: hidden; display: flex; flex-direction: column; padding: 76px 80px 64px;
  font-family: Inter, sans-serif; -webkit-font-smoothing: antialiased; }}
.frame.square {{ width: 1080px; height: 1080px; }} .frame.portrait {{ width: 1080px; height: 1350px; }}
.frame.story {{ width: 1080px; height: 1920px; padding: 150px 88px 140px; }}
.cream {{ background: {CREAM}; color: {INK}; }} .forest {{ background: {FOREST}; color: #fff; }} .mint {{ background: {MINT}; color: {INK}; }}
.top {{ display: flex; justify-content: space-between; align-items: center; font-size: 26px; }}
.rubric {{ display: flex; align-items: center; gap: 16px; font-family: Poppins; font-weight: 600; font-size: 28px; letter-spacing: -0.2px; }}
.bar {{ display: inline-block; width: 30px; height: 22px; background: {BRAND}; transform: skewX(-32deg); border-radius: 3px; }}
.forest .bar {{ background: {SUN}; }}
.meta {{ font-size: 25px; opacity: .75; }}
.content {{ flex: 1; display: flex; flex-direction: column; justify-content: center; min-height: 0; padding: 40px 0 28px; }}
.fit {{ overflow: hidden; }}
h1 {{ font-family: Poppins; font-weight: 800; letter-spacing: -1.6px; line-height: 1.04; }}
.cream h1, .mint h1 {{ color: {FOREST}; }}
.dek {{ font-size: 34px; line-height: 1.38; color: {MUTED}; margin-top: 30px; }}
.forest .dek {{ color: rgba(255,255,255,.82); }}
.points {{ margin-top: 34px; display: flex; flex-direction: column; gap: 18px; font-size: 30px; line-height: 1.35; }}
.points li {{ list-style: none; display: flex; gap: 18px; }}
.points li::before {{ content: ""; flex: 0 0 auto; width: 16px; height: 16px; margin-top: 13px; background: {BRAND}; transform: skewX(-32deg); }}
.chips {{ display: flex; flex-wrap: wrap; gap: 14px; margin-top: 34px; }}
.chip {{ font-size: 26px; font-weight: 600; padding: 11px 22px; border-radius: 999px; background: rgba(13,74,38,.09); color: {FOREST}; }}
.forest .chip {{ background: rgba(255,255,255,.12); color: #fff; }}
.bottom {{ display: flex; justify-content: space-between; align-items: flex-end; gap: 40px; padding-top: 26px;
  border-top: 2px solid rgba(13,74,38,.14); }}
.forest .bottom {{ border-top-color: rgba(255,255,255,.18); }}
.src {{ font-size: 23px; line-height: 1.35; opacity: .72; max-width: 680px; }}
.logo svg {{ height: 50px; width: auto; display: block; }}
.figure {{ font-family: Poppins; font-weight: 800; letter-spacing: -6px; line-height: .95; color: {FOREST}; white-space: nowrap; overflow: hidden; }}
.numbox {{ display: inline-flex; align-self: flex-start; background: {BRAND}; transform: skewX(-18deg); border-radius: 22px; padding: 6px 70px 0; }}
.numbox span {{ display: block; transform: skewX(18deg); font-family: Poppins; font-weight: 800; color: #fff; letter-spacing: -8px; line-height: 1; }}
.underline {{ position: relative; display: inline-block; align-self: flex-start; }}
.underline::after {{ content: ""; position: absolute; left: -10px; right: -24px; bottom: 6px; height: 34%; background: {BRAND}; opacity: .28;
  transform: skewX(-24deg); border-radius: 8px; z-index: 0; }}
.underline > * {{ position: relative; z-index: 1; }}
.bigpager {{ font-family: Poppins; font-weight: 800; font-size: 150px; line-height: 1; color: {BRAND}; letter-spacing: -6px; }}
.forest .figure {{ color: {SUN}; }}
.slab {{ position: absolute; background: {BRAND}; transform: skewX(-32deg); border-radius: 14px; opacity: .95; }}
.deadline {{ display: inline-flex; flex-direction: column; gap: 6px; padding: 26px 34px; border-radius: 22px; background: {SUN}; color: {INK}; }}
.deadline b {{ font-family: Poppins; font-weight: 800; font-size: 46px; letter-spacing: -1px; }}
.deadline span {{ font-size: 24px; font-weight: 600; }}
.bars {{ display: flex; flex-direction: column; gap: 22px; margin-top: 40px; }}
.row {{ display: grid; grid-template-columns: 300px 1fr 90px; align-items: center; gap: 22px; font-size: 28px; }}
.row .track {{ height: 40px; background: rgba(13,74,38,.08); border-radius: 8px; overflow: hidden; }}
.row .fill {{ height: 100%; background: {FOREST}; border-radius: 8px; }}
.row:first-child .fill {{ background: {BRAND}; }}
.row .v {{ font-family: Poppins; font-weight: 600; text-align: right; }}
.row .k {{ white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
.note {{ font-size: 22px; line-height: 1.45; color: {MUTED}; margin-top: 30px; }}
.datebox {{ width: 210px; height: 230px; border-radius: 26px; background: {FOREST}; color: #fff; display: flex; flex-direction: column;
  align-items: center; justify-content: center; }}
.datebox b {{ font-family: Poppins; font-weight: 800; font-size: 110px; line-height: 1; letter-spacing: -4px; }}
.datebox span {{ font-size: 32px; font-weight: 600; color: {SUN}; margin-top: 6px; }}
.avatar {{ width: 150px; height: 150px; border-radius: 34px; background: {FOREST}; color: #fff; display: flex; align-items: center;
  justify-content: center; font-family: Poppins; font-weight: 800; font-size: 60px; overflow: hidden; }}
.avatar img {{ width: 100%; height: 100%; object-fit: contain; background: #fff; padding: 14px; }}
.jobs {{ display: flex; flex-direction: column; gap: 0; margin-top: 30px; }}
.job {{ padding: 34px 0; border-top: 2px solid rgba(13,74,38,.12); }}
.job:first-child {{ border-top: 0; }}
.job b {{ display: block; font-family: Poppins; font-weight: 600; font-size: 46px; line-height: 1.18; color: {FOREST}; letter-spacing: -.5px; }}
.job span {{ display: block; font-size: 30px; color: {MUTED}; margin-top: 8px; }}
.pager {{ font-family: Poppins; font-weight: 600; font-size: 26px; opacity: .7; }}
"""

FIT_JS = """
for (const el of document.querySelectorAll('[data-fit]')) {
  const [max, min] = el.dataset.fit.split(',').map(Number);
  let size = max; el.style.fontSize = size + 'px';
  const box = el.closest('.fitbox') || el.parentElement;
  while (size > min && (box.scrollHeight > box.clientHeight + 1 || el.scrollWidth > el.clientWidth + 1)) {
    size -= 2; el.style.fontSize = size + 'px';
  }
}
"""


def _frame(fmt: str, theme: str, rubric: str, meta: str, content: str, source: str) -> str:
    logo = _svg("onnka-wordmark-white.svg" if theme == "forest" else "onnka-wordmark.svg")
    return (f'<div class="frame {fmt} {theme}"><header class="top"><span class="rubric"><i class="bar"></i>{esc(RUBRIC_NAMES[rubric])}</span>'
            f'<span class="meta">{esc(meta)}</span></header><main class="content fitbox">{content}</main>'
            f'<footer class="bottom"><span class="src">{esc(source)}</span><span class="logo">{logo}</span></footer></div>')


def _initials(name: str) -> str:
    words = [w for w in (name or "").replace("-", " ").split() if w[:1].isalpha()]
    return "".join(w[0] for w in words[:2]).upper() or "O"


def _meta(item: dict) -> str:
    country = item.get("country") or ""
    d = parse_dt(item.get("published_at")) or now()
    return f"{country}   {fr_date(d)}".strip() if country and len(country) < 26 else fr_date(d)


# ------------------------------------------------------------------ compositions

def slides(post: dict, item: dict, fmt: str) -> list[str]:
    """HTML of each image for this post (one, or several for a carousel)."""
    d, fam, rubric, seed = item["data"], post["family"], post["rubric"], post["seed"]
    src = post["source_line"] or "Source : Onnka"
    meta = _meta(item)
    h = esc(post["headline"])
    big = {"square": "96,46", "portrait": "104,50", "story": "118,56"}[fmt]
    if fam == "news":
        variant = pick(["cream", "forest", "figure"] if d.get("key_figure") else ["cream", "forest"], seed)
        if variant == "figure":
            content = (f'<div class="underline"><div class="figure" data-fit="230,110">{esc(d["key_figure"])}</div></div>'
                       f'<p class="dek" style="color:#14201A;font-size:34px">{esc(d.get("key_figure_sentence"))}</p>'
                       f'<h1 data-fit="44,30" style="margin-top:34px">{h}</h1>')
            return [_frame(fmt, "cream", rubric, meta, content, src)]
        theme = variant
        pts = "".join(f"<li>{esc(p)}</li>" for p in post["points"][:2]) if fmt != "square" and post["points"] else ""
        content = (f'<h1 data-fit="{big}">{h}</h1>' + (f'<p class="dek">{esc(post["body"][0])}</p>' if post["body"] else "") +
                   (f'<ul class="points">{pts}</ul>' if pts else ""))
        return [_frame(fmt, theme, rubric, meta, content, src)]
    if fam == "event":
        when = parse_dt(d.get("starts_at"))
        place = ", ".join(p for p in (d.get("city"), d.get("country")) if p)
        chips = "".join(f'<span class="chip">{esc(c)}</span>' for c in (d.get("format"), place, d.get("price")) if c)
        box = (f'<div class="datebox"><b>{when.day}</b><span>{esc(fr_date(when).split(" ")[1])}</span></div>' if when else "")
        content = (f'{box}<h1 data-fit="{big}" style="margin-top:44px">{esc(d["title"])}</h1>'
                   f'<p class="dek">{esc("Organisé par " + d["organizer"]) if d.get("organizer") else ""}</p><div class="chips">{chips}</div>')
        return [_frame(fmt, "cream", rubric, "Agenda", content, src)]
    if fam == "analysis":
        # the figure never stands alone: the sentence it comes from says what it counts
        cover = (f'<div class="figure" data-fit="190,100">{esc(d.get("key_figure") or "")}</div>'
                 f'<p class="dek" data-fit="30,22" style="margin-top:18px">{esc(d.get("key_figure_sentence") or "")}</p>'
                 f'<h1 data-fit="{"64,36" if fmt == "square" else "78,40"}" style="margin-top:34px">{h}</h1>')
        out = [_frame(fmt, "forest", rubric, meta, cover, src)]
        pts = post["points"]
        for i, p in enumerate(pts, 1):
            body = (f'<p class="bigpager">{i}<span style="font-size:48px;color:#4A514D;letter-spacing:0"> / {len(pts)}</span></p>'
                    f'<h1 data-fit="{"96,44" if fmt != "square" else "84,40"}" style="margin-top:40px">{esc(p)}</h1>'
                    f'<p class="dek" style="font-size:28px">{esc(post["headline"])}</p>')
            out.append(_frame(fmt, "cream", rubric, meta, body, src))
        out.append(_frame(fmt, "forest", rubric, meta, f'<h1 data-fit="64,36">L\'analyse complète et toutes les sources sont sur Onnka.</h1>'
                                                       f'<p class="dek">{esc(src)}</p>', SLOGAN))
        return out if fmt != "square" else out[:1]
    if fam == "job":
        chips = "".join(f'<span class="chip">{esc(c)}</span>' for c in (d.get("place"), d.get("contract"), d.get("mode")) if c)
        dl = parse_day(d.get("deadline"))
        deadline = (f'<div class="deadline" style="margin-top:44px"><span>Date limite</span><b>{esc(fr_date(dl))}</b></div>' if dl else
                    f'<p class="note">Publiée le {esc(fr_date(parse_dt(d.get("posted_at"))))}</p>')
        content = (f'<p class="dek" style="margin:0 0 18px;font-weight:600;color:#0D4A26">{esc(d.get("company") or "Offre d’emploi")}</p>'
                   f'<h1 data-fit="{big}">{esc(d["title"])}</h1><div class="chips">{chips}</div>{deadline}')
        return [_frame(fmt, "cream", rubric, "Offre d'emploi", content, f"Annonce : {d.get('source_name') or 'source d’origine'}. Postuler via Onnka.")]
    if fam == "opportunity":
        dl = parse_day(d.get("deadline"))
        days = (dl - now().date()).days if dl else None
        chips = "".join(f'<span class="chip">{esc(c)}</span>' for c in (d.get("type"), d.get("location")) if c)
        content = (f'<div class="chips" style="margin:0 0 30px">{chips}</div><h1 data-fit="{big}">{esc(d["title"])}</h1>'
                   f'<p class="dek">{esc(d.get("organizer"))}</p>' +
                   (f'<p class="dek" style="font-size:30px">{esc(d.get("value"))}</p>' if d.get("value") and len(d["value"]) < 90 else "") +
                   (f'<div class="deadline" style="margin-top:40px"><span>Clôture dans {days} jours</span><b>{esc(fr_date(dl))}</b></div>' if dl else ""))
        return [_frame(fmt, "forest", rubric, "Opportunité", content, src)]
    if fam == "jobs_weekly":
        cover = (f'<div class="numbox"><span style="font-size:{260 if fmt != "square" else 230}px">{d["count"]}</span></div>'
                 f'<h1 data-fit="76,40" style="margin-top:40px">offres data et IA publiées cette semaine</h1>'
                 f'<div class="chips">{"".join(f"<span class=chip>{esc(c)}</span>" for c, _ in d["countries"][:4])}</div>')
        p_from, p_to = parse_day(d["period_from"]), parse_day(d["period_to"])
        out = [_frame(fmt, "cream", rubric, f"{fr_date(p_from)} au {fr_date(p_to)}", cover, "Offres collectées par Onnka")]
        if fmt != "square":
            jobs = d["jobs"][:9]
            for i in range(0, len(jobs), 3):
                rows = "".join(f'<div class="job"><b>{esc(j["title"])}</b><span>{esc(", ".join(x for x in (j.get("company"), j.get("place")) if x))}'
                               + (f' (clôture le {esc(fr_date(parse_day(j["deadline"])))})' if j.get("deadline") else "") + "</span></div>" for j in jobs[i:i + 3])
                out.append(_frame(fmt, "cream", rubric, f"{i // 3 + 1} / {(len(jobs) + 2) // 3}", f'<div class="jobs">{rows}</div>', "Liens pour postuler sur Onnka, rubrique Offres"))
        return out
    if fam.startswith("obs_"):
        series = d["series"][:6 if fmt != "square" else 5]
        top = max(v for _, v in series) or 1
        rows = "".join(f'<div class="row"><span class="k">{esc(k)}</span><span class="track"><span class="fill" style="display:block;width:{round(100 * v / top)}%"></span></span>'
                       f'<span class="v">{v}</span></div>' for k, v in series)
        p_from, p_to = parse_day(d["period_from"]), parse_day(d["period_to"])
        content = (f'<h1 data-fit="{"70,40" if fmt == "square" else "80,44"}">{esc(d["title"])}</h1>'
                   f'<p class="dek" style="font-size:28px;margin-top:20px">Nombre d’offres data et IA, du {esc(fr_date(p_from))} au {esc(fr_date(p_to))} (n = {d["n"]})</p>'
                   f'<div class="bars">{rows}</div>'
                   f'<p class="note">Données propres à Onnka : elles reflètent les sources suivies par Onnka, pas l’ensemble du marché.</p>')
        return [_frame(fmt, "cream", rubric, "Données Onnka", content, "Source : offres collectées par Onnka")]
    if fam == "org":
        logo = d.get("logo_url")
        avatar = f'<div class="avatar">{f"<img src={esc(logo)!r} alt=>" if logo else esc(_initials(d["name"]))}</div>'
        place = ", ".join(p for p in (d.get("city"), d.get("country")) if p)
        chips = "".join(f'<span class="chip">{esc(t)}</span>' for t in [d.get("category"), place, *d.get("tags", [])[:2]] if t)
        content = (f'{avatar}<h1 data-fit="{big}" style="margin-top:40px">{esc(d["name"])}</h1>'
                   f'<p class="dek" data-fit="34,26">{esc(d.get("description"))}</p><div class="chips">{chips}</div>')
        return [_frame(fmt, "mint", rubric, "Portrait", content, "Source : Annuaire Onnka" + (f", {d['website']}" if d.get("website") else ""))]
    raise ValueError(f"no template for {fam}")


# ------------------------------------------------------------------ rendering and storage

def to_jpeg(png: bytes) -> bytes:
    """Re-encodes raw pixels: the JPEG has no EXIF, no XMP, no software tag."""
    from PIL import Image

    im = Image.open(io.BytesIO(png)).convert("RGB")
    clean = Image.new("RGB", im.size)
    clean.paste(im)
    buf = io.BytesIO()
    clean.save(buf, "JPEG", quality=90, optimize=False, progressive=False)
    return buf.getvalue()


class Renderer:
    def __init__(self) -> None:
        from playwright.sync_api import sync_playwright

        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch()
        self._dir = Path(tempfile.mkdtemp(prefix="onnka-render-"))

    def close(self) -> None:
        self._browser.close()
        self._pw.stop()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def shot(self, frame_html: str, fmt: str) -> bytes:
        w, h = SIZES[fmt]
        page = self._browser.new_page(viewport={"width": w, "height": h}, device_scale_factor=1)
        f = self._dir / "frame.html"
        f.write_text(f"<!doctype html><html lang=fr><head><meta charset=utf-8><style>{CSS}</style></head><body>{frame_html}</body></html>", encoding="utf-8")
        page.goto(f.as_uri())
        page.evaluate("document.fonts.ready")
        page.wait_for_timeout(150)
        page.evaluate(FIT_JS)
        png = page.locator(".frame").screenshot(type="png")
        page.close()
        return to_jpeg(png)


def upload(path: str, data: bytes) -> str:
    """Stores the image in the public 'editorial' bucket and returns its public URL (local file in dry-run)."""
    if settings.dry_run or not settings.db_ready:
        out = HERE.parents[1] / "dry-run-output" / "editorial" / path
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(data)
        return out.as_uri()
    r = httpx.post(f"{settings.supabase_url}/storage/v1/object/editorial/{path}", content=data, timeout=60,
                   headers={"Authorization": f"Bearer {settings.supabase_key}", "apikey": settings.supabase_key,
                            "Content-Type": "image/jpeg", "x-upsert": "true", "Cache-Control": "max-age=31536000"})
    r.raise_for_status()
    return f"{settings.supabase_url}/storage/v1/object/public/editorial/{path}"


def render_post(renderer: Renderer, post_id: str, post: dict, item: dict, formats: list[str]) -> list[dict]:
    visuals = []
    stamp = now().strftime("%Y/%m")
    for fmt in formats:
        for n, frame in enumerate(slides(post, item, fmt), 1):
            data = renderer.shot(frame, fmt)
            url = upload(f"posts/{stamp}/{post_id}-{fmt}-{n}.jpg", data)
            w, h = SIZES[fmt]
            visuals.append({"format": fmt, "slide": n, "url": url, "width": w, "height": h,
                            "alt": post["headline"] if n == 1 else f"{post['headline']} ({n})"})
    return visuals
