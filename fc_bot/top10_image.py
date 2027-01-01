from __future__ import annotations

import asyncio
import hashlib
import io
import logging
import os
from pathlib import Path
from typing import Sequence

from PIL import Image, ImageDraw, ImageFont

from fc_bot.fetchers.http_client import build_async_client
from fc_bot.fetchers.top10_fetcher import POSITION_LABELS, normalize_top10_position
from fc_bot.models import TopPlayerEntry

logger = logging.getLogger(__name__)

# FC Mobile Forum dark theme palette
BG_COLOR = (16, 16, 16)            # #101010
HEADER_GLOW = (13, 44, 34)         # subtle emerald tint
CARD_BG = (24, 24, 26)             # #18181A
CARD_INNER_BG = (19, 25, 23)       # subtle dark green tint behind card art
CARD_BORDER = (46, 46, 52)         # #2E2E34
CARD_BORDER_TOP = (0, 210, 148)    # #00D294 accent for #1
DIVIDER_COLOR = (44, 44, 50)
PRIMARY_GREEN = (0, 210, 148)      # #00D294
GOLD_SHARD = (230, 179, 37)        # #E6B325
TEXT_WHITE = (245, 245, 245)
TEXT_MUTED = (156, 163, 175)       # #9CA3AF
BADGE_TEXT = (18, 18, 18)

# Bounding box of the FC Mobile card graphic inside fcmobileforum.com/api/og/player/{cardId} (1200x630)
_OG_CARD_CROP_RATIO = (732 / 1200, 42 / 630, 1174 / 1200, 520 / 630)

_BOLD_FONT_CANDIDATES = (
    # Windows
    "C:/Windows/Fonts/segoeuib.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
    "C:/Windows/Fonts/calibrib.ttf",
    # Linux (Debian / Ubuntu / Alpine / Docker)
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
    "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
)

_REGULAR_FONT_CANDIDATES = (
    # Windows
    "C:/Windows/Fonts/segoeui.ttf",
    "C:/Windows/Fonts/arial.ttf",
    "C:/Windows/Fonts/calibri.ttf",
    # Linux
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
    "/usr/share/fonts/TTF/DejaVuSans.ttf",
)


def _find_font_path(candidates: tuple[str, ...]) -> str | None:
    for path in candidates:
        if os.path.isfile(path):
            return path
    return None


def _load_font(size: int, *, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = _BOLD_FONT_CANDIDATES if bold else _REGULAR_FONT_CANDIDATES
    path = _find_font_path(candidates)
    if path:
        try:
            return ImageFont.truetype(path, size=size)
        except OSError:
            pass
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _format_shard_compact(amount: int) -> str:
    if amount <= 0:
        return "N/A"
    return f"{amount:,}"


def _rounded_mask(size: tuple[int, int], radius: int) -> Image.Image:
    mask = Image.new("L", size, 0)
    draw = ImageDraw.Draw(mask)
    draw.rounded_rectangle((0, 0, size[0], size[1]), radius=radius, fill=255)
    return mask


def _prepare_card_artwork(
    raw_bytes: bytes | None,
    *,
    is_og_banner: bool,
    target_w: int,
    target_h: int,
) -> tuple[Image.Image | None, bool]:
    """Decode downloaded image bytes and fit them cleanly into the card artwork box.

    Returns (pil_rgba_image, used_og_card).
    """
    if not raw_bytes:
        return None, False
    try:
        img = Image.open(io.BytesIO(raw_bytes)).convert("RGBA")
    except Exception:
        return None, False

    w, h = img.size
    if w <= 0 or h <= 0:
        return None, False

    if is_og_banner and w >= 800 and h >= 400 and (w / h) > 1.5:
        left = int(w * _OG_CARD_CROP_RATIO[0])
        top = int(h * _OG_CARD_CROP_RATIO[1])
        right = int(w * _OG_CARD_CROP_RATIO[2])
        bottom = int(h * _OG_CARD_CROP_RATIO[3])
        cropped = img.crop((left, top, right, bottom))
        cw, ch = cropped.size
        # Cover-fit slightly into (target_w, target_h) with rounded corners
        scale = min(target_w / cw, target_h / ch)
        new_w = max(1, int(round(cw * scale)))
        new_h = max(1, int(round(ch * scale)))
        resized = cropped.resize((new_w, new_h), Image.Resampling.LANCZOS)
        # Apply rounded corners to the cropped card frame
        rounded = Image.new("RGBA", (new_w, new_h), (0, 0, 0, 0))
        rounded.paste(resized, (0, 0), _rounded_mask((new_w, new_h), radius=12))
        return rounded, True

    # Transparent player render fallback (square PNG cutout)
    scale = min((target_w - 12) / w, (target_h - 12) / h)
    new_w = max(1, int(round(w * scale)))
    new_h = max(1, int(round(h * scale)))
    resized = img.resize((new_w, new_h), Image.Resampling.LANCZOS)
    return resized, False


def render_top10_grid_image(
    position: str,
    entries: Sequence[TopPlayerEntry],
    card_assets: dict[int, tuple[bytes | None, bool]] | None = None,
) -> bytes:
    """Render an FC Mobile Forum-style dark 5x2 Top 10 Players grid PNG."""
    pos = normalize_top10_position(position)
    pos_title = POSITION_LABELS.get(pos, pos)
    items = list(entries[:10])
    assets = card_assets or {}

    cols = 5
    rows = 2 if len(items) > 5 else 1
    pad_x = 34
    header_h = 112
    pad_bottom = 30
    gap_x = 18
    gap_y = 18
    card_w = 272
    card_h = 408

    canvas_w = pad_x * 2 + cols * card_w + (cols - 1) * gap_x
    canvas_h = header_h + rows * card_h + (rows - 1) * gap_y + pad_bottom

    canvas = Image.new("RGBA", (canvas_w, canvas_h), (*BG_COLOR, 255))
    draw = ImageDraw.Draw(canvas)

    # Subtle top emerald gradient band (matching fcmobileforum.com header atmosphere)
    for y in range(min(180, canvas_h)):
        t = 1.0 - (y / 180.0)
        t = t * t
        r = int(BG_COLOR[0] + (HEADER_GLOW[0] - BG_COLOR[0]) * t)
        g = int(BG_COLOR[1] + (HEADER_GLOW[1] - BG_COLOR[1]) * t)
        b = int(BG_COLOR[2] + (HEADER_GLOW[2] - BG_COLOR[2]) * t)
        draw.line([(0, y), (canvas_w, y)], fill=(r, g, b, 255))

    # Fonts
    font_title = _load_font(38, bold=True)
    font_sub = _load_font(20, bold=False)
    font_pill = _load_font(20, bold=True)
    font_rank_badge = _load_font(20, bold=True)
    font_name = _load_font(19, bold=True)
    font_label = _load_font(16, bold=False)
    font_val = _load_font(17, bold=True)

    # Header: Title + Position Pill + Last Updated
    title_text = f"Top 10 {pos_title} in FC Mobile"
    draw.text((pad_x, 24), title_text, font=font_title, fill=TEXT_WHITE)

    # Position pill right of title
    title_bbox = draw.textbbox((pad_x, 24), title_text, font=font_title)
    pill_x = title_bbox[2] + 16
    pill_y = 30
    pill_w = 72 if len(pos) <= 2 else 86
    pill_h = 36
    draw.rounded_rectangle(
        (pill_x, pill_y, pill_x + pill_w, pill_y + pill_h),
        radius=10,
        fill=PRIMARY_GREEN,
    )
    pos_bbox = draw.textbbox((0, 0), pos, font=font_pill)
    draw.text(
        (pill_x + (pill_w - (pos_bbox[2] - pos_bbox[0])) / 2, pill_y + 5),
        pos,
        font=font_pill,
        fill=BADGE_TEXT,
    )

    updated = next((e.updated_date for e in items if e.updated_date), "")
    sub_text = f"FC Mobile Forum  •  Last Updated: {updated}" if updated else "FC Mobile Forum  •  Meta Rankings"
    draw.text((pad_x, 74), sub_text, font=font_sub, fill=TEXT_MUTED)

    # Right-aligned branding tag
    brand_text = "fcmobileforum.com"
    brand_bbox = draw.textbbox((0, 0), brand_text, font=font_sub)
    draw.text(
        (canvas_w - pad_x - (brand_bbox[2] - brand_bbox[0]), 74),
        brand_text,
        font=font_sub,
        fill=PRIMARY_GREEN,
    )

    # Render each player card tile
    for idx, entry in enumerate(items):
        col = idx % cols
        row = idx // cols
        x0 = pad_x + col * (card_w + gap_x)
        y0 = header_h + row * (card_h + gap_y)
        x1 = x0 + card_w
        y1 = y0 + card_h

        border_col = CARD_BORDER_TOP if entry.rank == 1 else CARD_BORDER
        border_w = 2 if entry.rank == 1 else 1
        draw.rounded_rectangle(
            (x0, y0, x1, y1),
            radius=16,
            fill=CARD_BG,
            outline=border_col,
            width=border_w,
        )

        # Artwork container
        art_pad = 12
        art_x0 = x0 + art_pad
        art_y0 = y0 + art_pad
        art_w = card_w - art_pad * 2
        art_h = 286
        draw.rounded_rectangle(
            (art_x0, art_y0, art_x0 + art_w, art_y0 + art_h),
            radius=12,
            fill=CARD_INNER_BG,
        )

        raw_bytes, is_og = assets.get(entry.rank, (None, False))
        art_img, used_og = _prepare_card_artwork(
            raw_bytes,
            is_og_banner=is_og,
            target_w=art_w - 6,
            target_h=art_h - 6,
        )
        if art_img is not None:
            px = art_x0 + (art_w - art_img.width) // 2
            py = art_y0 + (art_h - art_img.height) // 2 if used_og else (art_y0 + art_h - art_img.height - 6)
            canvas.alpha_composite(art_img, (px, py))
        else:
            # Clean placeholder initials if image couldn't be fetched
            ph = entry.name[:16]
            ph_box = draw.textbbox((0, 0), ph, font=font_name)
            draw.text(
                (art_x0 + (art_w - (ph_box[2] - ph_box[0])) / 2, art_y0 + art_h / 2 - 12),
                ph,
                font=font_name,
                fill=TEXT_WHITE,
            )

        # Top-right signature green rank badge (matching fcmobileforum.com)
        badge_size = 34
        bx1 = art_x0 + art_w - 6
        by0 = art_y0 + 6
        bx0 = bx1 - badge_size
        by1 = by0 + badge_size
        draw.rounded_rectangle(
            (bx0, by0, bx1, by1),
            radius=8,
            fill=PRIMARY_GREEN,
        )
        rank_str = str(entry.rank)
        rb = draw.textbbox((0, 0), rank_str, font=font_rank_badge)
        draw.text(
            (bx0 + (badge_size - (rb[2] - rb[0])) / 2, by0 + (badge_size - (rb[3] - rb[1])) / 2 - 2),
            rank_str,
            font=font_rank_badge,
            fill=BADGE_TEXT,
        )

        # Player Name row (clean single line below artwork)
        name_y = art_y0 + art_h + 10
        display_name = entry.name if len(entry.name) <= 18 else entry.name[:17].rstrip() + "…"
        draw.text((x0 + 14, name_y), display_name, font=font_name, fill=TEXT_WHITE)

        # SM / WF compact tag on right of name line (ASCII-safe across all system fonts)
        if entry.skill_moves or entry.weak_foot:
            stars_txt = f"SM {entry.skill_moves} / WF {entry.weak_foot}"
            sb = draw.textbbox((0, 0), stars_txt, font=font_label)
            draw.text(
                (x1 - 14 - (sb[2] - sb[0]), name_y + 2),
                stars_txt,
                font=font_label,
                fill=TEXT_MUTED,
            )

        # Divider 1
        div1_y = name_y + 28
        draw.line([(x0 + 14, div1_y), (x1 - 14, div1_y)], fill=DIVIDER_COLOR, width=1)

        # Row 1: Rank  |  #1 ST
        row1_y = div1_y + 8
        draw.text((x0 + 14, row1_y), "Rank", font=font_label, fill=TEXT_MUTED)
        rank_num_txt = f"#{entry.rank} "
        pos_txt = pos
        pb = draw.textbbox((0, 0), pos_txt, font=font_val)
        rnb = draw.textbbox((0, 0), rank_num_txt, font=font_val)
        pos_x = x1 - 14 - (pb[2] - pb[0])
        num_x = pos_x - (rnb[2] - rnb[0])
        draw.text((num_x, row1_y - 1), rank_num_txt, font=font_val, fill=TEXT_WHITE)
        draw.text((pos_x, row1_y - 1), pos_txt, font=font_val, fill=PRIMARY_GREEN)

        # Divider 2
        div2_y = row1_y + 25
        draw.line([(x0 + 14, div2_y), (x1 - 14, div2_y)], fill=DIVIDER_COLOR, width=1)

        # Row 2: Shard Value  |  150,000 (gold)
        row2_y = div2_y + 8
        draw.text((x0 + 14, row2_y), "Shard Value", font=font_label, fill=TEXT_MUTED)
        shard_txt = _format_shard_compact(entry.shard_value)
        shb = draw.textbbox((0, 0), shard_txt, font=font_val)
        draw.text(
            (x1 - 14 - (shb[2] - shb[0]), row2_y - 1),
            shard_txt,
            font=font_val,
            fill=GOLD_SHARD,
        )

    out = io.BytesIO()
    canvas.convert("RGB").save(out, format="JPEG", quality=92, optimize=True)
    return out.getvalue()


class Top10GridRenderer:
    """Downloads player card graphics from FC Mobile Forum and builds cached Top 10 grid images."""

    def __init__(self, cache_dir: str | Path | None = None) -> None:
        self.cache_dir = Path(cache_dir) if cache_dir is not None else None
        self._mem_cache: dict[str, bytes] = {}

    @staticmethod
    def _cache_key(position: str, entries: Sequence[TopPlayerEntry]) -> str:
        sig = "|".join(
            f"{e.rank}:{e.card_id}:{e.name}:{e.shard_value}:{e.updated_date}:{e.image_url}"
            for e in entries[:10]
        )
        digest = hashlib.sha256(f"{position.upper()}::{sig}".encode("utf-8")).hexdigest()[:16]
        return f"top10_{position.lower()}_{digest}"

    async def render(
        self,
        position: str,
        entries: Sequence[TopPlayerEntry],
        *,
        force_refresh: bool = False,
    ) -> bytes | None:
        items = list(entries[:10])
        if not items:
            return None

        key = self._cache_key(position, items)
        if not force_refresh:
            cached = self._mem_cache.get(key)
            if cached is not None:
                return cached
            if self.cache_dir is not None:
                disk_path = self.cache_dir / f"{key}.jpg"
                if disk_path.is_file():
                    try:
                        data = disk_path.read_bytes()
                        if data:
                            self._mem_cache[key] = data
                            return data
                    except OSError:
                        pass

        assets = await self._download_assets(items)
        rendered = await asyncio.to_thread(render_top10_grid_image, position, items, assets)

        self._mem_cache[key] = rendered
        if self.cache_dir is not None:
            try:
                self.cache_dir.mkdir(parents=True, exist_ok=True)
                # Clean old cached renders for this same position
                prefix = f"top10_{position.lower()}_"
                for old in self.cache_dir.glob(f"{prefix}*.jpg"):
                    if old.stem != key:
                        old.unlink(missing_ok=True)
                (self.cache_dir / f"{key}.jpg").write_bytes(rendered)
            except OSError as exc:
                logger.debug("Could not write Top 10 grid cache: %s", exc)
        return rendered

    async def _download_assets(
        self,
        entries: Sequence[TopPlayerEntry],
    ) -> dict[int, tuple[bytes | None, bool]]:
        sem = asyncio.Semaphore(5)

        async with build_async_client(timeout_seconds=12.0) as client:
            async def _fetch_entry(entry: TopPlayerEntry) -> tuple[int, tuple[bytes | None, bool]]:
                async with sem:
                    candidates: list[tuple[str, bool]] = []
                    if entry.image_url:
                        is_og = "/api/og/player/" in entry.image_url
                        candidates.append((entry.image_url, is_og))
                    if entry.render_url and entry.render_url != entry.image_url:
                        candidates.append((entry.render_url, False))

                    for url, is_og in candidates:
                        try:
                            resp = await client.get(url)
                            resp.raise_for_status()
                            ctype = (resp.headers.get("content-type") or "").lower()
                            if ctype and not ctype.startswith("image/"):
                                continue
                            if resp.content:
                                return entry.rank, (resp.content, is_og)
                        except Exception as exc:
                            logger.debug("Failed to fetch Top 10 artwork %s: %s", url, exc)
                    return entry.rank, (None, False)

            pairs = await asyncio.gather(*(_fetch_entry(e) for e in entries))

        return dict(pairs)
